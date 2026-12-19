"""Desktop annotations, task controls and a two-phase confirmation guardian."""

import ctypes
from ctypes import wintypes
import queue
import re
import sys
import threading
import time

from .capture import desktop_bounds, enable_dpi_awareness, integer, number


TRANSPARENT = "#ff00fe"


def _window_handle(window):
    user32 = ctypes.WinDLL("user32")
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    window.update_idletasks()
    return user32.GetAncestor(window.winfo_id(), 2)


def _place_window(window, x, y, width, height, click_through=False):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = _window_handle(window)
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    user32.SetWindowLongW.restype = wintypes.LONG
    style = user32.GetWindowLongW(hwnd, -20) | 0x00000008 | 0x00000080
    if click_through:
        # LAYERED | TRANSPARENT | TOPMOST | TOOLWINDOW | NOACTIVATE
        style |= 0x00080000 | 0x00000020 | 0x08000000
    user32.SetWindowLongW(hwnd, -20, style)
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    if not user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), x, y, width, height, 0x0010 | 0x0020):
        raise ctypes.WinError(ctypes.get_last_error())


class TaskPill:
    """Topmost task status window with a real, clickable Stop button."""

    # A task pill reports work in progress and must not outlive it, so a
    # terminal status ("Stopped", "Ready") clears itself; a running status is
    # shown with auto_hide=False until the plugin closes the task.
    HIDE_AFTER_MS = 6000

    def __init__(self, root, on_stop):
        import tkinter as tk

        self.window = tk.Toplevel(root, bg="#202631")
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self._hide = None
        self.label = tk.Label(self.window, text="DSH Glide", bg="#202631", fg="white",
                              font=("Segoe UI", 11), padx=12)
        self.label.pack(side="left", fill="both", expand=True)
        tk.Button(self.window, text="Stop", command=on_stop, bg="#b52d3b", fg="white",
                  relief="flat", padx=14).pack(side="right", fill="y")

    def update(self, text, visible, auto_hide=True):
        self._cancel_hide()
        self.label.configure(text=text)
        if not visible:
            self.window.withdraw()
            return
        self.window.deiconify()
        width = max(240, min(600, self.window.winfo_reqwidth()))
        # Position on the primary monitor, including when monitors have negative origins.
        x = (self.window.winfo_screenwidth() - width) // 2
        _place_window(self.window, x, 18, width, 40)
        if auto_hide:
            self._hide = self.window.after(self.HIDE_AFTER_MS, self._auto_hide)

    def _auto_hide(self):
        self._hide = None
        self.window.withdraw()

    def _cancel_hide(self):
        if self._hide is not None:
            try:
                self.window.after_cancel(self._hide)
            except Exception:
                pass
            self._hide = None


class Overlay:
    """Thread-safe facade. Tk is created and run only on the owning thread."""

    def __init__(self, headless=False, on_stop=None):
        self.headless = headless
        self.on_stop = on_stop or (lambda: None)
        self.cursor = None
        self.annotations = []
        # Hidden until stop/resume reports something: simply spawning the
        # companion for a capture must not drop a bar on the user's screen.
        self.pill = {"text": "DSH Glide", "visible": False}
        self.pill_auto_hide = True
        self.confirmation = None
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
        self._left, self._top, width, height = desktop_bounds()
        self._window = tk.Toplevel(self.root, bg=TRANSPARENT)
        self._window.withdraw()
        self._window.overrideredirect(True)
        self._window.attributes("-topmost", True)
        self._window.attributes("-transparentcolor", TRANSPARENT)
        self._canvas = tk.Canvas(self._window, bg=TRANSPARENT, highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)
        self._window.deiconify()
        _place_window(self._window, self._left, self._top, width, height, click_through=True)
        self._task_pill = TaskPill(self.root, lambda: self.on_stop())
        self._task_pill.update(**self.pill)
        self._cursor_position = None
        self._animation = None
        self._prompt = None
        self._prompt_after = None
        self.root.after(10, self._drain)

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
                self.root.destroy()
                return
        if self._closed:
            self.root.destroy()
        else:
            self.root.after(10, self._drain)

    def run(self):
        if not self.headless:
            self.root.mainloop()

    def move(self, x, y):
        x, y = integer(x, "x"), integer(y, "y")
        with self._lock:
            self.cursor = (x, y)
            self._post(self._animate_cursor, x, y)

    def _animate_cursor(self, x, y):
        target = (x - self._left, y - self._top)
        if self._animation is not None:
            self.root.after_cancel(self._animation)
            self._animation = None
        start = self._cursor_position or target
        started = time.monotonic()

        def frame():
            progress = min(1.0, (time.monotonic() - started) / 0.15)
            eased = 1 - (1 - progress) ** 3
            px, py = (a + (b - a) * eased for a, b in zip(start, target))
            self._cursor_position = (px, py)
            self._canvas.delete("cursor")
            self._canvas.create_polygon(px, py, px + 4, py + 23, px + 10, py + 13,
                                        px + 20, py + 11, fill="#00c8ff", outline="white",
                                        width=1, tags="cursor")
            self._animation = self.root.after(16, frame) if progress < 1 else None

        frame()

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
        x = annotation["x"] - self._left
        y = annotation["y"] - self._top
        if annotation["kind"] == "box":
            self._canvas.create_rectangle(x, y, x + annotation["width"], y + annotation["height"],
                                          outline=annotation["color"], width=3, tags="annotation")
        else:
            self._canvas.create_text(x, y, text=annotation["text"], fill=annotation["color"],
                                     anchor="nw", font=("Segoe UI", 14, "bold"), tags="annotation")
        self._canvas.tag_raise("cursor")

    def clear(self):
        with self._lock:
            self.annotations.clear()
            self._post(self._clear_annotations)

    def _clear_annotations(self):
        self._canvas.delete("annotation")

    def set_pill(self, text=None, visible=None, auto_hide=None):
        if text is not None and not isinstance(text, str):
            raise ValueError("pill text must be a string")
        if visible is not None and type(visible) is not bool:
            raise ValueError("visible must be a boolean")
        if auto_hide is not None and type(auto_hide) is not bool:
            raise ValueError("auto_hide must be a boolean")
        with self._lock:
            if text is not None:
                self.pill["text"] = text
            if visible is not None:
                self.pill["visible"] = visible
            if auto_hide is not None:
                self.pill_auto_hide = auto_hide
            self._post(self._update_pill, self.pill.copy(), self.pill_auto_hide)

    def _update_pill(self, state, auto_hide):
        self._task_pill.update(auto_hide=auto_hide, **state)

    def show_confirmation(self, request_id, x, y, callback):
        with self._lock:
            self.confirmation = {"id": request_id, "x": x, "y": y}
            self._post(self._schedule_prompt, request_id, x, y, callback)

    def _schedule_prompt(self, request_id, x, y, callback):
        self._remove_prompt()
        self._prompt_after = self.root.after(160, self._show_prompt, request_id, x, y, callback)

    def _show_prompt(self, request_id, x, y, callback):
        self._prompt_after = None
        with self._lock:
            if self.confirmation is None or self.confirmation["id"] != request_id:
                return
        tk = self._tk
        prompt = self._prompt = tk.Toplevel(self.root, bg="#202631")
        prompt.overrideredirect(True)
        prompt.attributes("-topmost", True)
        tk.Label(prompt, text="Allow action?", bg="#202631", fg="white", padx=8).pack(side="left")
        tk.Button(prompt, text="Confirm", command=lambda: callback(request_id, True),
                  bg="#16794d", fg="white", relief="flat").pack(side="left", padx=4, pady=4)
        tk.Button(prompt, text="Cancel", command=lambda: callback(request_id, False)).pack(side="left", padx=4)
        left, top, screen_width, screen_height = desktop_bounds()
        width, height = prompt.winfo_reqwidth(), 42
        prompt.update_idletasks()
        width = max(240, prompt.winfo_reqwidth())
        px = min(max(x + 24, left), left + screen_width - width)
        py = min(max(y + 24, top), top + screen_height - height)
        _place_window(prompt, px, py, width, height)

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

    def begin(self, x, y):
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
                self.overlay.move(x, y)
                self.overlay.show_confirmation(request_id, x, y, self._decide)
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
                if not self._condition.wait_for(lambda: self._result is not None, timeout):
                    self._result = "timeout"
                return self._result
            finally:
                self.overlay.hide_confirmation(request_id)
                self._pending = None
                self._result = None

    def check(self, x, y, timeout=30):
        number(timeout, "timeout", 0, 300)
        return self.wait(self.begin(x, y), timeout)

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
