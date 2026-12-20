"""Desktop annotations, task controls and a two-phase confirmation guardian."""

import queue
import re
import sys
import threading
import time

from .capture import desktop_bounds, enable_dpi_awareness, integer, number
from .layered import LayeredDesktop, LayeredWindow
from .visuals import (ANNOTATION_MARGIN, env_locale, render_box_annotation,
                      render_caption, render_caption_choices, render_cursor,
                      render_guardian, render_pill, render_text_annotation,
                      render_window_border_edges, resolve_locale)


CURSOR_SPEEDS = {"instant": 0.0, "fast": 0.12, "normal": 0.18, "slow": 0.30}


def cursor_duration(speed):
    if speed is None:
        speed = "normal"
    if not isinstance(speed, str) or speed not in CURSOR_SPEEDS:
        raise ValueError("unknown cursor speed")
    return CURSOR_SPEEDS[speed]


class TaskPill:
    """Topmost glass task status window with a pulsing emblem and Stop control."""

    HIDE_AFTER_MS = 6000

    def __init__(self, root, on_stop, desktop=None, audio_level=None):
        self.root = root
        self._owns_desktop = desktop is None
        if desktop is None:
            desktop = LayeredDesktop()
        self.window = LayeredWindow(desktop, on_click=lambda _: on_stop(), on_key=lambda _: on_stop())
        self._hide = None
        self._frame = None
        self._text = "DSH Glide"
        self._locale = None
        self._confirming = False
        self._audio_level = audio_level

    def _tone(self):
        text = self._text.casefold()
        if any(tok in text for tok in ("stopped", "cancelled", "timeout", "paused", "急停", "停止", "取消", "超时", "暂停")):
            return "stopped"
        if any(tok in text for tok in ("ready", "approved", "就绪", "已允许")):
            return "ready"
        if any(tok in text for tok in ("listening", "聆听", "录音")):
            return "listening"
        if self._confirming or "confirm" in text or "确认" in text:
            return "confirm"
        return "working"

    def update(self, text, visible, auto_hide=True, locale=None):
        self._cancel_hide()
        self._cancel_frame()
        self._text = text
        if locale is not None:
            self._locale = locale
        if not visible:
            self.window.hide()
            return
        self._tick()
        if auto_hide:
            self._hide = self.root.after(self.HIDE_AFTER_MS, self._auto_hide)

    def _tick(self):
        self._frame = None
        phase = (time.monotonic() % 1.15) / 1.15
        tone = self._tone()
        level = self._audio_level() if tone == "listening" and self._audio_level is not None else None
        image, hits = render_pill(
            self._text, tone, phase, self.window.hover() == "stop",
            audio_level=level, locale=self._locale,
        )
        x = (self.root.winfo_screenwidth() - image.width) // 2
        self.window.present(image, x, 9, hits)
        self._frame = self.root.after(50, self._tick)

    def set_confirming(self, confirming):
        self._confirming = confirming

    def _auto_hide(self):
        self._hide = None
        self._cancel_frame()
        self.window.hide()

    def _cancel_frame(self):
        if self._frame is not None:
            self.root.after_cancel(self._frame)
            self._frame = None

    def _cancel_hide(self):
        if self._hide is not None:
            self.root.after_cancel(self._hide)
            self._hide = None

    def destroy(self):
        self._cancel_hide()
        self._cancel_frame()
        self.window.destroy()
        if self._owns_desktop:
            self.window.desktop.close()


class GhostCursor:
    """A click-through pointer with a cubic glide, click ripple, and auto-hide."""

    IDLE_HIDE_MS = 4500
    CLICK_PULSE_S = 0.34

    def __init__(self, root, desktop):
        self.root = root
        self.window = LayeredWindow(desktop, click_through=True)
        self.position = None
        self._target = None
        self._start = None
        self._started = 0.0
        self._duration = CURSOR_SPEEDS["normal"]
        self._frame = None
        self._hide_after = None
        self._confirming = False
        self._pulse_started = 0.0
        self._click_pulse_started = None
        self._click_pulse_duration = self.CLICK_PULSE_S
        self._needs_top = True
        self._idle_image, self._hotspot = render_cursor()
        self._last_image = None

    def _desktop_cursor(self):
        getter = getattr(self.window.desktop, "cursor_position", None)
        if getter is None:
            return None
        pos = getter()
        if (isinstance(pos, (tuple, list)) and len(pos) == 2
                and all(isinstance(v, (int, float)) for v in pos)):
            return (float(pos[0]), float(pos[1]))
        return None

    def _cancel_frame(self):
        if self._frame is not None:
            self.root.after_cancel(self._frame)
            self._frame = None

    def _cancel_hide(self):
        if self._hide_after is not None:
            self.root.after_cancel(self._hide_after)
            self._hide_after = None

    def _schedule_idle_hide(self):
        self._cancel_hide()
        self._hide_after = self.root.after(self.IDLE_HIDE_MS, self.hide)

    def move(self, x, y, duration=CURSOR_SPEEDS["normal"]):
        self._cancel_frame()
        self._cancel_hide()
        self._target = (x, y)
        if self.position is not None and getattr(self.window, "visible", True):
            self._start = self.position
        else:
            self._start = self._desktop_cursor() or self._target
        self._started = time.monotonic()
        self._duration = duration
        self._needs_top = True
        self._tick()

    def pulse(self, duration=CLICK_PULSE_S):
        if self._target is None:
            current = self.position or self._desktop_cursor()
            if current is None:
                return
            self._target = current
            self._start = current
            self._started = time.monotonic()
            self._duration = 0.0
        self._cancel_frame()
        self._cancel_hide()
        self._click_pulse_started = time.monotonic()
        self._click_pulse_duration = max(0.05, float(duration))
        self._needs_top = True
        self._tick()

    def reveal(self):
        current = self.position if (self.position is not None and getattr(self.window, "visible", False)) else self._desktop_cursor()
        if current is None:
            return
        self._cancel_hide()
        if self._target is None or not getattr(self.window, "visible", False):
            self._target = current
            self._start = current
            self._started = time.monotonic()
            self._duration = 0.0
            self._needs_top = True
            self._tick()
        else:
            self.window.raise_top()
        self._schedule_idle_hide()

    def hide(self):
        self._cancel_frame()
        self._cancel_hide()
        self._click_pulse_started = None
        self.position = None
        self._target = None
        self._start = None
        self._last_image = None
        self.window.hide()

    def set_confirming(self, confirming):
        if self._confirming != confirming:
            self._confirming = confirming
            self._pulse_started = time.monotonic()
            if self._target is not None:
                self._cancel_frame()
                self._cancel_hide()
                self._tick()

    def _tick(self):
        self._frame = None
        now = time.monotonic()
        progress = min(1.0, (now - self._started) / self._duration) if self._duration else 1.0
        eased = 1 - (1 - progress) ** 3
        self.position = tuple(a + (b - a) * eased for a, b in zip(self._start, self._target))
        image = self._idle_image
        click_pulsing = False
        pulse_ended = False
        if self._confirming:
            phase = ((now - self._pulse_started) % 1.2) / 1.2
            image, _ = render_cursor(phase)
        elif self._click_pulse_started is not None:
            elapsed = now - self._click_pulse_started
            if elapsed < self._click_pulse_duration:
                click_pulsing = True
                phase = max(0.02, min(1.0, elapsed / self._click_pulse_duration))
                image, _ = render_cursor(phase)
            else:
                self._click_pulse_started = None
                pulse_ended = True
        x, y = (round(value - offset) for value, offset in zip(self.position, self._hotspot))
        if image is self._last_image and getattr(self.window, "visible", True):
            self.window.move(x, y, topmost=self._needs_top)
            self._needs_top = False
        else:
            self.window.present(image, x, y)
            if self._needs_top:
                self.window.raise_top()
                self._needs_top = False
            self._last_image = image
        if progress < 1 or click_pulsing or self._confirming:
            self._frame = self.root.after(16 if (progress < 1 or click_pulsing) else 33, self._tick)
        elif self._duration > 0 or pulse_ended:
            self._schedule_idle_hide()

    def destroy(self):
        self._cancel_frame()
        self._cancel_hide()
        self.window.destroy()


class GuardianPrompt:
    """Interactive confirmation card with a deadline-driven countdown."""

    def __init__(self, root, desktop, x, y, summary, progress, on_decide, locale=None):
        self.root = root
        self.summary = summary
        self._locale = locale
        self._progress = progress
        self._on_decide = on_decide
        self._target = (x, y)
        self._frame = None
        self._bounds = desktop_bounds()
        self.window = LayeredWindow(desktop, on_click=lambda hit: self._decide(hit == "confirm"),
                                    on_key=lambda key: self._decide(key == "enter"),
                                    require_local_input=True)
        try:
            self._tick()
        except Exception:
            self.window.destroy()
            raise

    def _tick(self):
        self._frame = None
        image, hits = render_guardian(
            self.summary, self._progress(), self.window.hover(), locale=self._locale,
        )
        left, top, width, height = self._bounds
        x, y = self._target
        px = max(left, min(x + 24, left + width - image.width))
        py = max(top, min(y + 24, top + height - image.height))
        self.window.present(image, px, py, hits)
        self._frame = self.root.after(50, self._tick)

    def _decide(self, approved):
        # Hide and restore foreground before approval can release real input.
        self._cancel_frame()
        self.window.hide()
        self._on_decide(approved)

    def _cancel_frame(self):
        if self._frame is not None:
            self.root.after_cancel(self._frame)
            self._frame = None

    def destroy(self):
        self._cancel_frame()
        self.window.destroy()


class WindowBorder:
    """Click-through glowing border framing the active target window."""

    IDLE_HIDE_MS = 3500

    def __init__(self, root, desktop, bounds):
        self.root = root
        self._bounds = bounds
        self._edges = {
            side: LayeredWindow(desktop, click_through=True, exclude_from_capture=True)
            for side in ("top", "bottom", "left", "right")
        }
        self._hide_after = None
        self._last_spec = None

    def _cancel_hide(self):
        if self._hide_after is not None:
            self.root.after_cancel(self._hide_after)
            self._hide_after = None

    def show(self, x, y, width, height, color="#facc15", auto_hide=True):
        self._cancel_hide()
        d_left, d_top, d_width, d_height = self._bounds
        x0 = max(d_left, int(x))
        y0 = max(d_top, int(y))
        x1 = min(d_left + d_width, int(x) + int(width))
        y1 = min(d_top + d_height, int(y) + int(height))
        w, h = x1 - x0, y1 - y0
        if w < 8 or h < 8:
            self.hide()
            return
        spec = (x0, y0, w, h, color)
        if spec != self._last_spec or not self._edges["top"].visible:
            rendered = render_window_border_edges(w, h, color=color)
            t = rendered["thickness"]
            self._edges["top"].present(rendered["top"], x0, y0)
            self._edges["bottom"].present(rendered["bottom"], x0, y0 + h - t)
            if rendered["left"] is not None:
                self._edges["left"].present(rendered["left"], x0, y0 + t)
                self._edges["right"].present(rendered["right"], x0 + w - t, y0 + t)
            else:
                self._edges["left"].hide()
                self._edges["right"].hide()
            self._last_spec = spec
        else:
            for side, win in self._edges.items():
                if win.visible:
                    win.raise_top()
        if auto_hide:
            self._hide_after = self.root.after(self.IDLE_HIDE_MS, self.hide)

    def hide(self):
        self._cancel_hide()
        self._last_spec = None
        for win in self._edges.values():
            win.hide()

    def destroy(self):
        self._cancel_hide()
        self._last_spec = None
        for win in self._edges.values():
            win.destroy()


class CaptionBar:
    """Click-through bottom-center floating live subtitle bar (excluded from capture)."""

    DEFAULT_HIDE_MS = 5500

    def __init__(self, root, desktop):
        self.root = root
        self.window = LayeredWindow(desktop, click_through=True, exclude_from_capture=True)
        self._hide_after = None
        self._locale = None

    def _cancel_hide(self):
        if self._hide_after is not None:
            self.root.after_cancel(self._hide_after)
            self._hide_after = None

    def update(self, text="", speaker="assistant", visible=True, partial=False,
               auto_hide_ms=DEFAULT_HIDE_MS, locale=None):
        self._cancel_hide()
        if locale is not None:
            self._locale = locale
        if not visible or not str(text or "").strip():
            self.window.hide()
            return
        image = render_caption(str(text), speaker=speaker, partial=partial, locale=self._locale)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        x = max(8, (screen_w - image.width) // 2)
        y = max(8, screen_h - image.height - 76)
        self.window.present(image, x, y)
        self.window.raise_top()
        if not partial and auto_hide_ms and auto_hide_ms > 0:
            self._hide_after = self.root.after(int(auto_hide_ms), self.hide)

    def hide(self):
        self._cancel_hide()
        self.window.hide()

    def destroy(self):
        self._cancel_hide()
        self.window.destroy()


class ChoicePrompt:
    """Interactive bottom-center clarification card with clickable option pills."""

    def __init__(self, root, desktop, question, options, progress, on_select, locale=None):
        self.root = root
        self.question = question
        self.options = list(options)
        self._progress = progress
        self._on_select = on_select
        self._locale = locale
        self._frame = None
        self.window = LayeredWindow(
            desktop,
            on_click=self._handle_click,
            on_key=self._handle_key,
            require_local_input=True,
            exclude_from_capture=True,
        )
        try:
            self._tick()
        except Exception:
            self.window.destroy()
            raise

    def _handle_click(self, hit):
        if isinstance(hit, str) and hit.startswith("opt:"):
            try:
                idx = int(hit.split(":", 1)[1])
                if 0 <= idx < len(self.options):
                    self._finish(idx)
                    return
            except ValueError:
                pass
        if hit == "cancel":
            self._finish(None)

    def _handle_key(self, key):
        if key == "escape":
            self._finish(None)
        elif key == "enter" and self.options:
            self._finish(0)

    def _tick(self):
        self._frame = None
        image, hits = render_caption_choices(
            self.question, self.options, self._progress(), self.window.hover(), locale=self._locale
        )
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        x = max(8, (screen_w - image.width) // 2)
        y = max(8, screen_h - image.height - 76)
        self.window.present(image, x, y, hits)
        self.window.raise_top()
        self._frame = self.root.after(60, self._tick)

    def _finish(self, index):
        self._cancel_frame()
        self.window.hide()
        self._on_select(index)

    def _cancel_frame(self):
        if self._frame is not None:
            self.root.after_cancel(self._frame)
            self._frame = None

    def destroy(self):
        self._cancel_frame()
        self.window.destroy()


class Overlay:
    """Thread-safe facade. Tk is created and run only on the owning thread."""

    def __init__(self, headless=False, on_stop=None, audio_level=None):
        self.headless = headless
        self.on_stop = on_stop or (lambda: None)
        self._audio_level = audio_level
        self.cursor = None
        self.annotations = []
        self.target_window = None
        # Hidden until stop/resume reports something: simply spawning the
        # companion for a capture must not drop a bar on the user's screen.
        self.pill = {"text": "DSH Glide", "visible": False}
        self.pill_auto_hide = True
        self.caption = {"text": "", "speaker": "assistant", "visible": False, "partial": False}
        self.choice = None
        self._choice_started = 0.0
        self._choice_timeout = 45
        self.locale = None
        self.confirmation = None
        self._confirmation_started = 0.0
        self._confirmation_timeout = 30
        self._lock = threading.RLock()
        self._queue = queue.Queue()
        self._closed = False
        if not headless:
            self._initialize_gui()

    def _initialize_gui(self):
        import tkinter as tk

        enable_dpi_awareness()
        self._tk = tk
        self.root = tk.Tk()
        self.root.withdraw()
        self._left, self._top, self._width, self._height = desktop_bounds()
        self._desktop = LayeredDesktop()
        self._window_border = WindowBorder(
            self.root, self._desktop, (self._left, self._top, self._width, self._height))
        self._annotation_windows = []
        self._ghost_cursor = GhostCursor(self.root, self._desktop)
        self._task_pill = TaskPill(self.root, lambda: self.on_stop(), self._desktop,
                                   audio_level=self._audio_level)
        self._task_pill.update(**self.pill)
        self._caption_bar = CaptionBar(self.root, self._desktop)
        self._choice_prompt = None
        self._prompt = None
        self._prompt_after = None
        self._gui_destroyed = False
        self.root.after(8, self._drain)

    def _post(self, callback, *args):
        if not self.headless and not self._closed:
            self._queue.put((callback, args))

    def _drain(self):
        for _ in range(100):
            try:
                callback, args = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback(*args)
            except Exception as exc:
                print(f"Overlay error: {exc}", file=sys.stderr, flush=True)
            if self._closed:
                self._shutdown_gui()
                return
        if self._closed:
            self._shutdown_gui()
        else:
            self.root.after(8, self._drain)

    def run(self):
        if not self.headless:
            try:
                self.root.mainloop()
            finally:
                self._shutdown_gui()

    def _shutdown_gui(self):
        if self._gui_destroyed:
            return
        self._gui_destroyed = True
        self._remove_prompt()
        self._remove_choice_prompt()
        self._caption_bar.destroy()
        self._task_pill.destroy()
        self._ghost_cursor.destroy()
        self._window_border.destroy()
        self._clear_annotations()
        self._desktop.close()
        self.root.destroy()

    def move(self, x, y, speed=None):
        x, y = integer(x, "x"), integer(y, "y")
        duration = cursor_duration(speed)
        with self._lock:
            self.cursor = (x, y)
            self._post(self._animate_cursor, x, y, duration)

    def _animate_cursor(self, x, y, duration):
        self._ghost_cursor.move(x, y, duration)

    def pulse_cursor(self):
        with self._lock:
            self._post(self._pulse_cursor)

    def _pulse_cursor(self):
        self._ghost_cursor.pulse()

    def reveal_cursor(self):
        with self._lock:
            self._post(self._reveal_cursor)

    def _reveal_cursor(self):
        self._ghost_cursor.reveal()

    def hide_cursor(self):
        with self._lock:
            self.cursor = None
            self._post(self._hide_cursor)

    def _hide_cursor(self):
        self._ghost_cursor.hide()

    def set_target_window(self, bounds, color="#facc15", auto_hide=True):
        if bounds is None:
            self.clear_target_window()
            return
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
            raise ValueError("bounds must be [x, y, width, height]")
        x, y, width, height = (integer(v, name) for v, name in zip(bounds, ("x", "y", "width", "height")))
        if width <= 0 or height <= 0:
            raise ValueError("target window dimensions must be positive")
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("color must be a six-digit hex color")
        with self._lock:
            self.target_window = {"x": x, "y": y, "width": width, "height": height, "color": color}
            self._post(self._show_target_window, x, y, width, height, color, bool(auto_hide))

    def _show_target_window(self, x, y, width, height, color, auto_hide):
        self._window_border.show(x, y, width, height, color=color, auto_hide=auto_hide)
        for window in self._annotation_windows:
            window.raise_top()
        self._ghost_cursor.window.raise_top()
        self._task_pill.window.raise_top()
        if self._prompt is not None:
            self._prompt.window.raise_top()

    def clear_target_window(self):
        with self._lock:
            self.target_window = None
            self._post(self._hide_target_window)

    def _hide_target_window(self):
        self._window_border.hide()

    def annotate(self, kind, x, y, width=None, height=None, text=None, color="#00c8ff"):
        x, y = integer(x, "x"), integer(y, "y")
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("color must be a six-digit hex color")
        if kind == "box":
            if integer(width, "width") <= 0 or integer(height, "height") <= 0:
                raise ValueError("box dimensions must be positive")
        elif kind == "text":
            if not isinstance(text, str) or not text:
                raise ValueError("text annotation requires text")
        else:
            raise ValueError("annotation kind must be box or text")
        annotation = dict(kind=kind, x=x, y=y, width=width, height=height, text=text, color=color)
        with self._lock:
            self.annotations.append(annotation)
            self._post(self._draw_annotation, annotation)

    def _draw_annotation(self, annotation):
        x, y = annotation["x"] - ANNOTATION_MARGIN, annotation["y"] - ANNOTATION_MARGIN
        if annotation["kind"] == "box":
            width, height = annotation["width"], annotation["height"]
            # Only allocate the pixels within the virtual desktop, as the old
            # full-screen canvas implicitly clipped anything beyond its bounds.
            clip = (max(0, self._left - x), max(0, self._top - y),
                    min(width + 2 * ANNOTATION_MARGIN, self._left + self._width - x),
                    min(height + 2 * ANNOTATION_MARGIN, self._top + self._height - y))
            if clip[0] >= clip[2] or clip[1] >= clip[3]:
                return
            image = render_box_annotation(width, height, annotation["color"], clip=clip)
            x, y = x + clip[0], y + clip[1]
        else:
            image = render_text_annotation(annotation["text"], annotation["color"])
            if (x + image.width <= self._left or y + image.height <= self._top
                    or x >= self._left + self._width or y >= self._top + self._height):
                return
        window = LayeredWindow(self._desktop, click_through=True)
        try:
            window.present(image, x, y)
        except Exception:
            window.destroy()
            raise
        self._annotation_windows.append(window)
        # New annotations belong beneath the pointer and interactive surfaces.
        self._ghost_cursor.window.raise_top()
        self._task_pill.window.raise_top()
        if self._prompt is not None:
            self._prompt.window.raise_top()

    def clear(self):
        with self._lock:
            self.annotations.clear()
            self._post(self._clear_annotations)

    def _clear_annotations(self):
        for window in self._annotation_windows:
            window.destroy()
        self._annotation_windows.clear()

    def set_pill(self, text=None, visible=None, auto_hide=None, locale=None):
        if text is not None and not isinstance(text, str):
            raise ValueError("pill text must be a string")
        if visible is not None and type(visible) is not bool:
            raise ValueError("visible must be a boolean")
        if auto_hide is not None and type(auto_hide) is not bool:
            raise ValueError("auto_hide must be a boolean")
        if locale is not None and not isinstance(locale, str):
            raise ValueError("locale must be a string")
        with self._lock:
            if text is not None:
                self.pill["text"] = text
            if visible is not None:
                self.pill["visible"] = visible
            if auto_hide is not None:
                self.pill_auto_hide = auto_hide
            if locale is not None:
                # Explicit GLIDE_LANG / GLIDE_LOCALE env var always takes precedence
                # over automatic DSH client locale sync.
                self.locale = env_locale() or resolve_locale(locale)
            elif self.locale is not None and env_locale() is not None:
                self.locale = env_locale()
            self._post(self._update_pill, self.pill.copy(), self.pill_auto_hide, self.locale)

    def _update_pill(self, state, auto_hide, locale):
        self._task_pill.update(auto_hide=auto_hide, locale=locale, **state)

    def set_caption(self, text=None, speaker="assistant", visible=None, partial=False,
                    auto_hide_ms=5500, locale=None):
        if text is not None and not isinstance(text, str):
            raise ValueError("caption text must be a string")
        if speaker not in ("user", "assistant"):
            raise ValueError("speaker must be user or assistant")
        if visible is not None and type(visible) is not bool:
            raise ValueError("visible must be a boolean")
        if type(partial) is not bool:
            raise ValueError("partial must be a boolean")
        if auto_hide_ms is not None:
            integer(auto_hide_ms, "auto_hide_ms")
            if auto_hide_ms < 0 or auto_hide_ms > 60000:
                raise ValueError("auto_hide_ms must be between 0 and 60000")
        if locale is not None and not isinstance(locale, str):
            raise ValueError("locale must be a string")
        with self._lock:
            if text is not None:
                self.caption["text"] = text
            self.caption["speaker"] = speaker
            self.caption["partial"] = partial
            if visible is not None:
                self.caption["visible"] = visible
            elif text is not None:
                self.caption["visible"] = bool(text.strip())
            if locale is not None:
                self.locale = env_locale() or resolve_locale(locale)
            elif self.locale is not None and env_locale() is not None:
                self.locale = env_locale()
            state = self.caption.copy()
            self._post(self._update_caption, state, auto_hide_ms, self.locale)

    def clear_caption(self):
        with self._lock:
            self.caption = {"text": "", "speaker": "assistant", "visible": False, "partial": False}
            self._post(self._hide_caption)

    def _update_caption(self, state, auto_hide_ms, locale):
        self._caption_bar.update(
            text=state["text"],
            speaker=state["speaker"],
            visible=state["visible"],
            partial=state["partial"],
            auto_hide_ms=auto_hide_ms,
            locale=locale,
        )

    def _hide_caption(self):
        self._caption_bar.hide()

    def show_choices(self, request_id, question, options, callback, timeout=45):
        with self._lock:
            self.choice = {"id": request_id, "question": question, "options": list(options)}
            self._choice_started = time.monotonic()
            self._choice_timeout = timeout
            locale = self.locale
            self._post(self._show_choice_prompt, request_id, question, list(options), callback, locale)

    def _choice_progress(self, request_id):
        with self._lock:
            if self.choice is None or self.choice["id"] != request_id or not self._choice_timeout:
                return 0.0
            elapsed = time.monotonic() - self._choice_started
            return max(0.0, 1 - elapsed / self._choice_timeout)

    def _show_choice_prompt(self, request_id, question, options, callback, locale):
        self._remove_choice_prompt()
        self._caption_bar.hide()
        with self._lock:
            if self.choice is None or self.choice["id"] != request_id:
                return
        self._choice_prompt = ChoicePrompt(
            self.root, self._desktop, question, options,
            lambda: self._choice_progress(request_id),
            lambda idx: callback(request_id, idx),
            locale=locale,
        )

    def hide_choices(self, request_id):
        with self._lock:
            if self.choice is not None and self.choice["id"] == request_id:
                self.choice = None
                self._post(self._remove_choice_prompt)

    def _remove_choice_prompt(self):
        if getattr(self, "_choice_prompt", None) is not None:
            self._choice_prompt.destroy()
            self._choice_prompt = None

    def show_confirmation(self, request_id, x, y, callback, summary="Allow action?"):
        with self._lock:
            self.confirmation = {"id": request_id, "x": x, "y": y, "summary": summary}
            self._confirmation_started = time.monotonic()
            self._confirmation_timeout = 30
            self._post(self._schedule_prompt, request_id, x, y, callback, summary)

    def set_confirmation_timeout(self, request_id, timeout):
        with self._lock:
            if self.confirmation is not None and self.confirmation["id"] == request_id:
                self._confirmation_started = time.monotonic()
                self._confirmation_timeout = timeout

    def _confirmation_progress(self, request_id):
        with self._lock:
            if (self.confirmation is None or self.confirmation["id"] != request_id
                    or not self._confirmation_timeout):
                return 0.0
            elapsed = time.monotonic() - self._confirmation_started
            return max(0.0, 1 - elapsed / self._confirmation_timeout)

    def _schedule_prompt(self, request_id, x, y, callback, summary):
        self._remove_prompt()
        with self._lock:
            if self.confirmation is None or self.confirmation["id"] != request_id:
                return
        self._ghost_cursor.set_confirming(True)
        self._task_pill.set_confirming(True)
        self._prompt_after = self.root.after(160, self._show_prompt, request_id, x, y, callback, summary)

    def _show_prompt(self, request_id, x, y, callback, summary):
        self._prompt_after = None
        with self._lock:
            if self.confirmation is None or self.confirmation["id"] != request_id:
                return
            locale = self.locale
        self._prompt = GuardianPrompt(self.root, self._desktop, x, y, summary,
                                      lambda: self._confirmation_progress(request_id),
                                      lambda approved: callback(request_id, approved),
                                      locale=locale)

    def hide_confirmation(self, request_id):
        with self._lock:
            if self.confirmation is not None and self.confirmation["id"] == request_id:
                self.confirmation = None
                self._post(self._remove_prompt)

    def _remove_prompt(self):
        if self._prompt_after is not None:
            self.root.after_cancel(self._prompt_after)
            self._prompt_after = None
        if self._prompt is not None:
            self._prompt.destroy()
            self._prompt = None
        self._ghost_cursor.set_confirming(False)
        self._task_pill.set_confirming(False)

    def close(self):
        with self._lock:
            self._closed = True


class GuardianBusy(RuntimeError):
    pass


class Guardian:
    """Move the virtual cursor, then wait for one decision on that request."""

    def __init__(self, overlay=None, headless=False):
        self.overlay = overlay if overlay is not None else Overlay(headless=headless)
        self._condition = threading.Condition()
        self._next_id = 0
        self._pending = None
        self._result = None
        self._stopped = False

    @property
    def pending(self):
        with self._condition:
            return self._pending is not None

    def begin(self, x, y, summary="Allow action?", speed=None):
        integer(x, "x")
        integer(y, "y")
        with self._condition:
            if self._pending is not None:
                raise GuardianBusy("a confirmation is already pending")
            self._next_id += 1
            request_id = self._pending = self._next_id
            self._result = None
            if self._stopped:
                self._result = "stopped"
                return request_id
            try:
                self.overlay.move(x, y, speed=speed)
                self.overlay.show_confirmation(request_id, x, y, self._decide, summary=summary)
            except Exception:
                self._pending = None
                raise
            return request_id

    def wait(self, request_id, timeout=30):
        number(timeout, "timeout", 0, 300)
        with self._condition:
            if self._pending != request_id:
                raise ValueError("confirmation request is not pending")
            try:
                set_timeout = getattr(self.overlay, "set_confirmation_timeout", None)
                if set_timeout is not None:
                    set_timeout(request_id, timeout)
                if not self._condition.wait_for(lambda: self._result is not None, timeout):
                    self._result = "timeout"
                return self._result
            finally:
                self.overlay.hide_confirmation(request_id)
                self._pending = None
                self._result = None

    def check(self, x, y, timeout=30, summary="Allow action?", speed=None):
        number(timeout, "timeout", 0, 300)
        return self.wait(self.begin(x, y, summary=summary, speed=speed), timeout)

    def _resolve(self, result, request_id=None):
        with self._condition:
            if self._pending is None or self._result is not None:
                return False
            if request_id is not None and self._pending != request_id:
                return False
            self._result = result
            self._condition.notify_all()
            return True

    def _decide(self, request_id, approved):
        return self._resolve("approved" if approved else "cancelled", request_id)

    def approve(self):
        return self._resolve("approved")

    def cancel(self):
        return self._resolve("cancelled")

    def stop(self):
        with self._condition:
            self._stopped = True
            return self._resolve("stopped")

    def reset_stop(self):
        with self._condition:
            self._stopped = False


class ChoiceManager:
    """Coordinate one interactive desktop subtitle clarification prompt at a time."""

    def __init__(self, overlay):
        self.overlay = overlay
        self._condition = threading.Condition()
        self._next_id = 0
        self._pending = None
        self._options = []
        self._result = None
        self._stopped = False

    @property
    def pending(self):
        with self._condition:
            return self._pending is not None

    def ask(self, question, options, timeout=45):
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question must be a nonempty string")
        if not isinstance(options, list) or not (1 <= len(options) <= 4) or not all(
                isinstance(opt, str) and opt.strip() for opt in options):
            raise ValueError("options must be a list of 1 to 4 nonempty strings")
        number(timeout, "timeout", 1, 180)
        cleaned_options = [opt.strip() for opt in options]
        with self._condition:
            if self._pending is not None:
                raise GuardianBusy("a clarification prompt is already pending")
            if self._stopped:
                return {"ok": False, "decision": "stopped"}
            self._next_id += 1
            request_id = self._pending = self._next_id
            self._options = cleaned_options
            self._result = None
            try:
                self.overlay.show_choices(request_id, question.strip(), cleaned_options, self._select, timeout=timeout)
                if not self._condition.wait_for(lambda: self._result is not None, timeout):
                    self._result = {"ok": False, "decision": "timeout"}
                return dict(self._result)
            finally:
                self.overlay.hide_choices(request_id)
                self._pending = None
                self._options = []
                self._result = None

    def _select(self, request_id, index):
        with self._condition:
            if self._pending != request_id or self._result is not None:
                return False
            if index is None:
                self._result = {"ok": False, "decision": "cancelled"}
            elif isinstance(index, int) and 0 <= index < len(self._options):
                self._result = {"ok": True, "decision": "selected", "index": index, "choice": self._options[index]}
            else:
                return False
            self._condition.notify_all()
            return True

    def respond(self, index=None):
        with self._condition:
            if self._pending is None:
                return False
            return self._select(self._pending, index)

    def stop(self):
        with self._condition:
            self._stopped = True
            if self._pending is not None and self._result is None:
                self._result = {"ok": False, "decision": "stopped"}
                self._condition.notify_all()

    def reset_stop(self):
        with self._condition:
            self._stopped = False
