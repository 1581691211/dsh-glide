"""Supersampled, straight-alpha desktop visuals, independent of the window system."""

import ctypes
import locale as _pylocale
import math
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont


SSAA = 3
ANNOTATION_MARGIN = 10
TONES = {
    "working": "#22d3ee",
    "confirm": "#fbbf24",
    "stopped": "#fb7185",
    "ready": "#34d399",
    "listening": "#a78bfa",
}

_PILL_ZH = {
    "working": "执行中",
    "ready": "就绪",
    "stopped": "已急停",
    "stopped · double-esc": "已急停 · 双击 Esc",
    "paused · takeover": "已暂停 · 用户接管",
    "awaiting confirmation": "等待确认",
    "listening...": "正在聆听…",
    "listening…": "正在聆听…",
    "transcribing...": "正在转写…",
    "transcribing…": "正在转写…",
    "ready · approved": "就绪 · 已允许",
    "cancelled by user": "用户已取消",
    "timeout by user": "确认已超时",
}

_MOUSE_BUTTON_ZH = {"left": "左键", "right": "右键", "middle": "中键"}
_SELECTION_ZH = {"copy": "复制", "cut": "剪切", "paste": "粘贴", "select_all": "全选"}


def env_locale():
    """Return explicit user override from GLIDE_LANG / GLIDE_LOCALE, or None."""
    for env_key in ("GLIDE_LANG", "GLIDE_LOCALE"):
        value = os.environ.get(env_key, "").strip().lower()
        if value:
            return "zh" if value.startswith("zh") else "en"
    return None


def _detect_system_locale():
    override = env_locale()
    if override is not None:
        return override
    if sys.platform == "win32":
        try:
            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            if (lang_id & 0x3FF) == 0x04:  # LANG_CHINESE
                return "zh"
        except Exception:
            pass
    try:
        loc = (_pylocale.getlocale()[0] or "").lower()
        if loc.startswith("zh") or "chinese" in loc:
            return "zh"
    except Exception:
        pass
    for env_key in ("LC_ALL", "LANG"):
        value = os.environ.get(env_key, "").strip().lower()
        if value.startswith("zh") or "chinese" in value:
            return "zh"
    return "en"


def resolve_locale(lang=None):
    """Return canonical UI locale ('zh' or 'en'), auto-detecting Windows UI language."""
    if isinstance(lang, str) and lang.strip():
        return "zh" if lang.strip().lower().startswith("zh") else "en"
    return _detect_system_locale()


def localize_pill_text(text, lang=None):
    """Translate canonical companion pill statuses for Chinese UI while keeping custom text."""
    raw = str(text)
    if resolve_locale(lang) != "zh":
        return raw
    stripped = raw.strip()
    mapped = _PILL_ZH.get(stripped.casefold())
    if mapped is not None:
        return mapped
    if stripped.casefold().startswith("working · "):
        return "执行中 · " + stripped[10:]
    return raw


def localize_action_summary(summary, lang=None):
    """Translate canonical Guardian action summaries into concise Chinese when locale is 'zh'."""
    raw = str(summary)
    if resolve_locale(lang) != "zh":
        return raw
    stripped = raw.strip()
    if stripped.casefold() == "allow action?":
        return "允许执行此操作？"

    m = re.match(r"^Move (\([^)]+\))$", stripped)
    if m:
        return f"移动光标 {m.group(1)}"
    m = re.match(r"^(Click|Double click|Press|Release) (left|right|middle) (\([^)]+\))$", stripped)
    if m:
        verbs = {"Click": "点击", "Double click": "双击", "Press": "按下", "Release": "松开"}
        return f"{verbs[m.group(1)]}{_MOUSE_BUTTON_ZH[m.group(2)]} {m.group(3)}"
    m = re.match(r"^Scroll (vertical|horizontal) (-?\d+) (\([^)]+\))$", stripped)
    if m:
        axis = "横向" if m.group(1) == "horizontal" else "纵向"
        return f"{axis}滚动 {m.group(2)} {m.group(3)}"
    m = re.match(r"^Hotkey (.+)$", stripped)
    if m:
        return f"快捷键 {m.group(1)}"
    m = re.match(r"^(Paste|Type) text \((\d+) chars\): (.*)$", stripped)
    if m:
        verb = "粘贴文本" if m.group(1) == "Paste" else "输入文本"
        return f"{verb}（{m.group(2)} 字）：{m.group(3)}"
    m = re.match(r"^Selection (\w+)$", stripped)
    if m:
        op = _SELECTION_ZH.get(m.group(1), m.group(1))
        return f"选区操作：{op}"
    m = re.match(r"^(Invoke|Focus|Set value) (.+) (\([^)]+\))$", stripped)
    if m:
        verbs = {"Invoke": "触发控件", "Focus": "聚焦控件", "Set value": "设置文本"}
        return f"{verbs[m.group(1)]} {m.group(2)} {m.group(3)}"
    return raw


@lru_cache(maxsize=32)
def _font(size, bold=False, scale=SSAA):
    directory = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    names = ("msyhbd.ttc", "msyh.ttc", "segoeui.ttf") if bold else (
        "msyh.ttc", "msyhbd.ttc", "segoeui.ttf")
    for name in names:
        try:
            return ImageFont.truetype(str(directory / name), size * scale)
        except OSError:
            pass
    return ImageFont.load_default(size=size * scale)


def _rgba(color, alpha=255):
    return (*ImageColor.getrgb(color)[:3], alpha)


class _Surface:
    """Draw in logical pixels and downsample once, including soft alpha effects."""

    def __init__(self, width, height, scale=SSAA):
        self.scale = scale
        self.image = Image.new("RGBA", (width * scale, height * scale))
        self.size = (width, height)
        self.draw = ImageDraw.Draw(self.image)

    def coords(self, values):
        return tuple(round(value * self.scale) for value in values)

    def rounded(self, rect, radius, fill, outline=None, width=1):
        self.draw.rounded_rectangle(self.coords(rect), radius=round(radius * self.scale),
                                    fill=fill, outline=outline, width=round(width * self.scale))

    def polygon(self, points, fill):
        self.draw.polygon([self.coords(point) for point in points], fill=fill)

    def line(self, points, fill, width=1):
        self.draw.line([self.coords(point) for point in points], fill=fill,
                       width=round(width * self.scale), joint="curve")

    def ellipse(self, rect, fill=None, outline=None, width=1):
        self.draw.ellipse(self.coords(rect), fill=fill, outline=outline,
                          width=max(1, round(width * self.scale)))

    def text(self, xy, text, size, color, bold=False, anchor="lm"):
        self.draw.text(self.coords(xy), text, font=_font(size, bold, self.scale),
                       fill=color, anchor=anchor)

    def composite(self, other, blur=0):
        image = other.image
        if blur:
            # Blur the coverage, preserving the original color of the glow.
            image = image.convert("RGBa").filter(ImageFilter.GaussianBlur(blur * self.scale)).convert("RGBA")
        self.image.alpha_composite(image)

    def finish(self):
        return self.image.resize(self.size, Image.Resampling.LANCZOS)


def _glass(surface, rect, radius, accent):
    x0, y0, x1, y1 = rect
    shadow = _Surface(*surface.size, surface.scale)
    shadow.rounded((x0, y0 + 3, x1, y1 + 3), radius, (0, 0, 0, 130))
    surface.composite(shadow, blur=5)
    glow = _Surface(*surface.size, surface.scale)
    glow.rounded(rect, radius, None, _rgba(accent, 85), 1.5)
    surface.composite(glow, blur=3)
    panel = _Surface(*surface.size, surface.scale)
    panel.rounded(rect, radius, (11, 17, 29, 233), (116, 151, 175, 155), 1)
    surface.composite(panel)


def _fit_text(text, size, width, bold=False):
    text = " ".join(str(text).split())
    font = _font(size, bold)
    limit = width * SSAA
    if font.getlength(text) <= limit:
        return text
    # Binary search keeps very long status strings inexpensive to truncate.
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.getlength(text[:mid] + "…") <= limit:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + "…"


def _rounded_polygon(points, radii, steps=10):
    """Build a smooth polygon by replacing sharp vertices with quadratic Beziers."""
    count = len(points)
    result = []
    for i in range(count):
        prev_pt = points[(i - 1) % count]
        curr_pt = points[i]
        next_pt = points[(i + 1) % count]
        radius = radii[i] if isinstance(radii, (list, tuple)) else radii
        v1 = (prev_pt[0] - curr_pt[0], prev_pt[1] - curr_pt[1])
        v2 = (next_pt[0] - curr_pt[0], next_pt[1] - curr_pt[1])
        len1 = math.hypot(*v1) or 1.0
        len2 = math.hypot(*v2) or 1.0
        r = min(radius, len1 * 0.42, len2 * 0.42)
        if r <= 0.05:
            result.append(curr_pt)
            continue
        p1 = (curr_pt[0] + v1[0] / len1 * r, curr_pt[1] + v1[1] / len1 * r)
        p2 = (curr_pt[0] + v2[0] / len2 * r, curr_pt[1] + v2[1] / len2 * r)
        for s in range(steps + 1):
            t = s / steps
            inv = 1.0 - t
            qx = inv * inv * p1[0] + 2 * inv * t * curr_pt[0] + t * t * p2[0]
            qy = inv * inv * p1[1] + 2 * inv * t * curr_pt[1] + t * t * p2[1]
            result.append((qx, qy))
    return result


@lru_cache(maxsize=8)
def _cursor_base(accent):
    """Minimal collaborative pointer: clean matte-ink arrow + subtle Glide tag."""
    width, height = 112, 96
    surface = _Surface(width, height)
    # Crisp, minimal modern pointer (clean geometry, no glow clutter); tip at (32, 32).
    outer_pts = _rounded_polygon(
        [(30.8, 30.5), (32.8, 53.6), (39.6, 47.4), (49.4, 45.8)],
        [0.9, 2.2, 2.0, 2.2],
        steps=10,
    )
    inner_pts = _rounded_polygon(
        [(32.5, 32.9), (34.1, 50.6), (39.3, 45.8), (46.6, 44.6)],
        [0.6, 1.5, 1.4, 1.5],
        steps=10,
    )
    pill_rect = (45, 50, 87, 67)

    # Soft, realistic drop shadow only — no neon halo.
    shadow = _Surface(width, height)
    shadow.polygon([(x + 1.0, y + 2.2) for x, y in outer_pts], (0, 0, 0, 115))
    shadow.rounded((pill_rect[0] + 0.8, pill_rect[1] + 2.0, pill_rect[2] + 0.8, pill_rect[3] + 2.0),
                   8.5, (0, 0, 0, 110))
    surface.composite(shadow, blur=2.6)

    # Matte charcoal fill with crisp uniform white hairline border (macOS / Linear aesthetic).
    surface.polygon(outer_pts, (255, 255, 255, 252))
    surface.polygon(inner_pts, (20, 24, 33, 255))

    # Minimal understated "Glide" micro-tag (no colored dot, no bright neon border).
    surface.rounded(pill_rect, 8.5, (20, 24, 33, 224), (255, 255, 255, 52), 0.9)
    surface.text(((pill_rect[0] + pill_rect[2]) / 2, (pill_rect[1] + pill_rect[3]) / 2),
                 "Glide", 9.5, "#f1f5f9", bold=True, anchor="mm")
    return surface.finish()


def render_cursor(pulse=0.0, accent="#22d3ee"):
    """Return the minimal pointer and its pixel-accurate tip hotspot.

    A pulse of 0 is idle; positive values through 1 expand/fade a subtle ring.
    """
    hotspot = (32, 32)
    base = _cursor_base(accent)
    if pulse > 0:
        pulse = min(1.0, pulse)
        radius = 6 + pulse * 17
        x, y = hotspot
        ring = _Surface(base.width, base.height)
        ring.ellipse((x - radius, y - radius, x + radius, y + radius),
                     outline=_rgba(accent, round(165 * (1 - pulse))), width=1.25)
        image = ring.finish()
        image.alpha_composite(base)
        return image, hotspot
    return base.copy(), hotspot


@lru_cache(maxsize=64)
def _pill_base(text, tone, hover_stop, lang):
    accent = TONES.get(tone, TONES["working"])
    display_text = localize_pill_text(text, lang)
    stop_label = "急停" if lang == "zh" else "Stop"
    display_text = _fit_text(display_text, 15, 416, bold=True)
    text_width = math.ceil(_font(15, True).getlength(display_text) / SSAA)
    stop_text_w = math.ceil(_font(11, True).getlength(stop_label) / SSAA)
    stop_width = max(59, stop_text_w + 32)
    width = max(232, 91 + stop_width + text_width)
    surface = _Surface(width, 66)
    _glass(surface, (10, 9, width - 10, 55), 23, accent)
    surface.text((57, 32), display_text, 15, "#f1f5f9", bold=True)
    stop = (width - 19 - stop_width, 18, width - 19, 46)
    surface.rounded(stop, 14, (127, 42, 59, 255) if hover_stop else (42, 49, 64, 255),
                    (251, 113, 133, 215) if hover_stop else (110, 123, 147, 145))
    surface.rounded((stop[0] + 9, 28, stop[0] + 17, 36), 1.5, "#fda4af")
    surface.text((stop[0] + 22, 32), stop_label, 11, "#f8dce2", bold=True)
    return surface.finish(), stop


def render_pill(text, tone="working", phase=0.0, hover_stop=False, audio_level=None, locale=None):
    """Render a glass task capsule with a four-bar animated emblem."""
    lang = resolve_locale(locale)
    base, stop = _pill_base(text, tone, hover_stop, lang)
    image = base.copy()
    accent = TONES.get(tone, TONES["working"])
    # Only the emblem is redrawn at animation speed; the glass and text are static.
    emblem = _Surface(42, 42)
    bars = _Surface(42, 42)
    if audio_level is not None:
        audio_level = max(0.0, min(1.0, audio_level))
    for i, base_height in enumerate((10, 19, 19, 10)):
        height = base_height + 5 * math.sin((phase * math.tau) + i * 1.05)
        if audio_level is not None:
            height = 4 + (height + 7) * audio_level
        x = 10 + 6 * i
        color = "#67e8f9" if tone == "listening" and i in (1, 2) else accent
        bars.rounded((x, 21 - height / 2, x + 3.5, 21 + height / 2), 2, _rgba(color))
    emblem.composite(bars, blur=3)
    emblem.composite(bars)
    image.alpha_composite(emblem.finish(), (14, 11))
    return image, {"stop": stop}


@lru_cache(maxsize=64)
def _guardian_base(summary, hover, lang):
    display_summary = localize_action_summary(summary, lang)
    display_summary = _fit_text(display_summary, 16, 408, bold=True)
    header_label = "Guardian 安全确认" if lang == "zh" else "Guardian"
    confirm_label = "确认" if lang == "zh" else "Confirm"
    cancel_label = "取消" if lang == "zh" else "Cancel"
    width = max(310, math.ceil(_font(16, True).getlength(display_summary) / SSAA) + 56)
    height = 146
    surface = _Surface(width, height)
    _glass(surface, (10, 8, width - 10, height - 11), 18, TONES["confirm"])
    surface.ellipse((26, 24, 32, 30), fill=TONES["confirm"])
    surface.text((40, 27), header_label, 12, "#fcd88a", bold=True)
    surface.text((26, 53), display_summary, 16, "#f1f5f9", bold=True)
    confirm = (26, 75, width - 124, 111)
    cancel = (width - 114, 75, width - 26, 111)
    surface.rounded(confirm, 18, "#34d399" if hover == "confirm" else "#1b9e79",
                    "#92f5ce" if hover == "confirm" else "#47cfa2")
    surface.rounded(cancel, 18, "#354152" if hover == "cancel" else "#1b2534", "#536176")
    surface.text(((confirm[0] + confirm[2]) / 2, 93), confirm_label, 13, "#052b22", True, "mm")
    surface.text(((cancel[0] + cancel[2]) / 2, 93), cancel_label, 13, "#dce5ee", True, "mm")
    surface.rounded((26, 120, width - 26, 123), 1.5, "#303b48")
    return surface.finish(), confirm, cancel


def render_guardian(summary, progress=1.0, hover=None, locale=None):
    """Render a confirmation card and its two button hit rectangles."""
    lang = resolve_locale(locale)
    base, confirm, cancel = _guardian_base(summary, hover, lang)
    image = base.copy()
    progress = min(1.0, max(0.0, progress))
    if progress:
        width = image.width - 52
        bar = _Surface(width + 2, 6)
        bar.rounded((1, 1, 1 + width * progress, 4), 1.5, TONES["confirm"])
        image.alpha_composite(bar.finish(), (25, 119))
    return image, {"confirm": confirm, "cancel": cancel}


def render_box_annotation(width, height, color, *, clip=None):
    """Include glow margins, optionally rendering only a visible subregion."""
    margin = ANNOTATION_MARGIN
    left, top, right, bottom = clip or (0, 0, width + 2 * margin, height + 2 * margin)
    surface = _Surface(right - left, bottom - top, scale=2)
    x0, y0, x1, y1 = margin - left, margin - top, margin - left + width, margin - top + height
    # Clamp distant edges well outside the blur radius. This avoids integer
    # overflow in Pillow when clients annotate huge or mostly offscreen boxes.
    rect = (max(-32, x0), max(-32, y0), min(surface.size[0] + 32, x1),
            min(surface.size[1] + 32, y1))
    radius = min(5, width / 2, height / 2)
    glow = _Surface(*surface.size, surface.scale)
    glow.rounded(rect, radius, None, _rgba(color, 145), 2)
    surface.composite(glow, blur=3)
    panel = _Surface(*surface.size, surface.scale)
    panel.rounded(rect, radius, _rgba(color, 23), _rgba(color, 130), 1)
    length = min(19, width / 2, height / 2)
    for x, dx in ((x0, 1), (x1, -1)):
        for y, dy in ((y0, 1), (y1, -1)):
            if -20 <= x <= surface.size[0] + 20 and -20 <= y <= surface.size[1] + 20:
                panel.line([(x, y + dy * length), (x, y), (x + dx * length, y)],
                           _rgba(color, 255), 2)
    surface.composite(panel)
    return surface.finish()


def render_text_annotation(text, color):
    """A frosted, north-west anchored annotation badge with an accent edge."""
    text = _fit_text(text, 14, 600, bold=True)
    width = math.ceil(_font(14, True).getlength(text) / SSAA) + 45
    surface = _Surface(width, 54)
    _glass(surface, (10, 10, width - 10, 42), 9, color)
    surface.rounded((16, 17, 19, 35), 1.5, color)
    surface.text((26, 26), text, 14, "#eff6ff", bold=True)
    return surface.finish()


def _wrap_caption_lines(text, size, max_width, max_lines=2, scale=2):
    """Wrap CJK/Latin caption text cleanly, keeping the newest tail lines when streaming."""
    cleaned = " ".join(str(text).split())
    if not cleaned:
        return []
    font = _font(size, False, scale)
    limit = max_width * scale
    lines = []
    current = ""
    for ch in cleaned:
        candidate = current + ch
        if font.getlength(candidate) <= limit or not current:
            current = candidate
        else:
            # Prefer breaking on a nearby space for Latin words.
            split_at = current.rfind(" ")
            if split_at > len(current) // 2 and ord(ch) < 128:
                lines.append(current[:split_at].rstrip())
                current = current[split_at + 1:] + ch
            else:
                lines.append(current.rstrip())
                current = ch.lstrip()
    if current.strip():
        lines.append(current.rstrip())
    if len(lines) <= max_lines:
        return lines
    tail = lines[-max_lines:]
    if not tail[0].startswith("…"):
        tail[0] = "…" + tail[0].lstrip()
    return tail


def render_caption(text, speaker="assistant", partial=False, locale=None, max_width=700):
    """Render a sleek click-through floating live subtitle bar (Skydive-style captions)."""
    lang = resolve_locale(locale)
    is_user = speaker == "user"
    accent = "#a78bfa" if is_user else "#22d3ee"
    badge = ("你" if lang == "zh" else "You") if is_user else ("AI 字幕" if lang == "zh" else "AI Live")
    scale = 2
    badge_font = _font(11, True, scale)
    badge_w = max(44, math.ceil(badge_font.getlength(badge) / scale) + 20)
    text_area_max = max(220, int(max_width) - badge_w - 56)
    lines = _wrap_caption_lines(text, 15, text_area_max, max_lines=2, scale=scale)
    if not lines:
        lines = ["…" if partial else " "]
    line_font = _font(15, False, scale)
    content_w = max(math.ceil(line_font.getlength(line) / scale) for line in lines)
    width = max(240, min(int(max_width) + 20, 48 + badge_w + content_w + 18))
    line_h = 24
    inner_h = 36 if len(lines) == 1 else 36 + line_h
    height = inner_h + 20
    surface = _Surface(width, height, scale=scale)
    _glass(surface, (10, 9, width - 10, height - 11), 16, accent)

    # Speaker badge pill on the left
    bx0, by0 = 20, 17
    bx1, by1 = bx0 + badge_w, by0 + 22
    badge_fill = (59, 44, 96, 235) if is_user else (18, 62, 78, 235)
    badge_border = (167, 139, 250, 185) if is_user else (34, 211, 238, 185)
    surface.rounded((bx0, by0, bx1, by1), 11, badge_fill, badge_border, 1)
    if partial:
        surface.ellipse((bx0 + 7, by0 + 8, bx0 + 13, by0 + 14), fill=accent)
        surface.text(((bx0 + 14 + bx1) / 2, (by0 + by1) / 2), badge, 11, "#f1f5f9", True, "mm")
    else:
        surface.text(((bx0 + bx1) / 2, (by0 + by1) / 2), badge, 11, "#f1f5f9", True, "mm")

    text_color = "#cbd5e1" if partial else "#f8fafc"
    tx = bx1 + 12
    if len(lines) == 1:
        surface.text((tx, height / 2 - 1), lines[0], 15, text_color, False, "lm")
    else:
        top_y = 26
        for idx, line in enumerate(lines):
            surface.text((tx, top_y + idx * line_h), line, 15, text_color, False, "lm")
    return surface.finish()


def render_caption_choices(question, options, progress=1.0, hover=None, locale=None, max_width=700):
    """Render an interactive bottom-center subtitle card with clickable clarification options."""
    lang = resolve_locale(locale)
    accent = "#22d3ee"
    header = "AI 追问 · 请选择" if lang == "zh" else "AI Question · Pick an option"
    cancel_label = "取消" if lang == "zh" else "Cancel"
    scale = 2
    q_lines = _wrap_caption_lines(question, 15, max(260, int(max_width) - 56), max_lines=2, scale=scale)
    if not q_lines:
        q_lines = ["?"]
    clean_opts = [_fit_text(opt, 13, 180, bold=True) for opt in list(options)[:4]]

    btn_font = _font(13, True, scale)
    btn_widths = [max(86, math.ceil(btn_font.getlength(f"{i + 1}. {opt}") / scale) + 28)
                  for i, opt in enumerate(clean_opts)]
    cancel_w = max(64, math.ceil(btn_font.getlength(cancel_label) / scale) + 24)
    row_w = sum(btn_widths) + max(0, len(btn_widths) - 1) * 8 + 8 + cancel_w
    q_font = _font(15, False, scale)
    q_w = max(math.ceil(q_font.getlength(line) / scale) for line in q_lines)
    width = max(360, min(int(max_width) + 28, max(q_w, row_w) + 56))
    line_h = 24
    q_height = len(q_lines) * line_h
    btn_y0 = 42 + q_height + 10
    btn_h = 34
    height = btn_y0 + btn_h + 26
    surface = _Surface(width, height, scale=scale)
    _glass(surface, (10, 9, width - 10, height - 11), 16, accent)

    surface.ellipse((24, 21, 30, 27), fill=accent)
    surface.text((38, 24), header, 12, "#7dd3fc", bold=True)
    for idx, line in enumerate(q_lines):
        surface.text((24, 44 + idx * line_h), line, 15, "#f8fafc", False, "lm")

    hits = {}
    x = 24
    for idx, (opt, bw) in enumerate(zip(clean_opts, btn_widths)):
        key = f"opt:{idx}"
        # Keep buttons inside card if combined width exceeds max_width.
        if x + bw > width - 24 - cancel_w - 8:
            bw = max(68, width - 24 - cancel_w - 8 - x)
        rect = (x, btn_y0, x + bw, btn_y0 + btn_h)
        is_hover = hover == key
        surface.rounded(rect, 17,
                        (27, 158, 121, 255) if is_hover else (23, 39, 58, 245),
                        (103, 232, 249, 235) if is_hover else (56, 189, 248, 165), 1.2)
        surface.text(((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2),
                     f"{idx + 1}. {opt}", 13, "#042f2e" if is_hover else "#e2e8f0", True, "mm")
        hits[key] = rect
        x += bw + 8

    cancel_rect = (width - 24 - cancel_w, btn_y0, width - 24, btn_y0 + btn_h)
    is_cancel = hover == "cancel"
    surface.rounded(cancel_rect, 17,
                    (53, 65, 82, 255) if is_cancel else (27, 37, 52, 240),
                    (110, 123, 147, 210), 1)
    surface.text(((cancel_rect[0] + cancel_rect[2]) / 2, (cancel_rect[1] + cancel_rect[3]) / 2),
                 cancel_label, 12, "#dce5ee", True, "mm")
    hits["cancel"] = cancel_rect

    bar_y = btn_y0 + btn_h + 9
    surface.rounded((24, bar_y, width - 24, bar_y + 3), 1.5, "#303b48")
    image = surface.finish()
    progress = min(1.0, max(0.0, progress))
    if progress:
        bar_w = image.width - 48
        bar = _Surface(bar_w + 2, 6, scale=scale)
        bar.rounded((1, 1, 1 + bar_w * progress, 4), 1.5, accent)
        image.alpha_composite(bar.finish(), (23, bar_y - 1))
    return image, hits


def render_window_border_edges(width, height, color="#facc15", thickness=10):
    """Render 4 lightweight, inward-glowing border strips for a target window.

    Using four edge strips instead of a full-window RGBA bitmap keeps memory
    under ~200 KB even on 4K maximized windows and avoids transparent-center blits.
    """
    width = max(8, int(width))
    height = max(8, int(height))
    t = max(4, min(int(thickness), width // 2, height // 2))
    r, g, b = ImageColor.getrgb(color)[:3]
    core = min(3, t)
    alphas = [
        245 if i < core else round(105 * (1.0 - (i - core + 1) / max(1, t - core + 1)) ** 2)
        for i in range(t)
    ]

    # Top & bottom horizontal strips (full width x t)
    v_col = Image.new("RGBA", (1, t))
    v_col.putdata([(r, g, b, a) for a in alphas])
    top_img = v_col.resize((width, t), Image.Resampling.NEAREST)
    top_draw = ImageDraw.Draw(top_img)
    # Cap left/right corners cleanly so vertical edges meet without double-alpha seams.
    top_draw.rectangle((0, 0, core - 1, t - 1), fill=(r, g, b, 245))
    top_draw.rectangle((width - core, 0, width - 1, t - 1), fill=(r, g, b, 245))
    bottom_img = top_img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

    # Left & right vertical strips (t x inner_h)
    inner_h = max(0, height - 2 * t)
    if inner_h > 0:
        h_row = Image.new("RGBA", (t, 1))
        h_row.putdata([(r, g, b, a) for a in alphas])
        left_img = h_row.resize((t, inner_h), Image.Resampling.NEAREST)
        right_img = left_img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    else:
        left_img = right_img = None

    return {
        "thickness": t,
        "top": top_img,
        "bottom": bottom_img,
        "left": left_img,
        "right": right_img,
    }


def render_preview_sheet(path):
    """Export a QA sheet of every renderer over light (zh) and dark (en) backgrounds."""
    width, height = 1040, 770
    sheet = Image.new("RGBA", (width, height), "#101823")
    draw = ImageDraw.Draw(sheet)
    draw.text((28, 20), "DSH-Glide  /  逐像素 Alpha 视觉引擎 (中英双语自动适配)", font=_font(22, True, 1), fill="#f1f5f9")
    draw.text((29, 56), "极简协作光标 · 悬浮状态胶囊 · Guardian 确认卡 · 浅色中文 / 深色英文实测", font=_font(13, False, 1), fill="#9aacbf")
    for left, colors, loc in (
        (24, ("#e8edf3", "#cfd9e3"), "zh"),
        (532, ("#172231", "#202d3d"), "en"),
    ):
        for y in range(92, 752, 20):
            for x in range(left, left + 484, 20):
                draw.rectangle((x, y, min(x + 19, left + 483), y + 19),
                               fill=colors[((x - left) // 20 + (y - 92) // 20) % 2])
        working_label = "Working · 正在观察" if loc == "zh" else "Working · Observing"
        label_text = "目标区域 · 像素级精准框注" if loc == "zh" else "Target Area · Pixel-Exact Box"
        components = [
            (render_cursor()[0], (20, 4)),
            (render_cursor(.50, TONES["confirm"])[0], (164, 4)),
            (render_pill(working_label, "working", .2, locale=loc)[0], (18, 96)),
            (render_pill("Listening...", "listening", .45, False, audio_level=0.75, locale=loc)[0], (18, 156)),
            (render_pill("Awaiting confirmation", "confirm", .6, True, locale=loc)[0], (18, 216)),
            (render_pill("Ready", "ready", .4, locale=loc)[0], (18, 276)),
            (render_pill("Stopped · Double-Esc", "stopped", .8, locale=loc)[0], (18, 336)),
            (render_guardian("Click left (580, 292)", .68, "confirm", locale=loc)[0], (18, 400)),
            (render_box_annotation(270, 78, TONES["working"]), (18, 550)),
            (render_text_annotation(label_text, TONES["ready"]), (36, 528)),
        ]
        for image, (x, y) in components:
            sheet.alpha_composite(image, (left + x, 92 + y))
    sheet.save(path)
