"""Supersampled, straight-alpha desktop visuals, independent of the window system."""

import math
import os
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


@lru_cache(maxsize=32)
def _pill_base(text, tone, hover_stop):
    accent = TONES.get(tone, TONES["working"])
    text = _fit_text(text, 15, 416, bold=True)
    text_width = math.ceil(_font(15, True).getlength(text) / SSAA)
    width = max(232, 150 + text_width)
    surface = _Surface(width, 66)
    _glass(surface, (10, 9, width - 10, 55), 23, accent)
    surface.text((57, 32), text, 15, "#f1f5f9", bold=True)
    stop = (width - 78, 18, width - 19, 46)
    surface.rounded(stop, 14, (127, 42, 59, 255) if hover_stop else (42, 49, 64, 255),
                    (251, 113, 133, 215) if hover_stop else (110, 123, 147, 145))
    surface.rounded((stop[0] + 9, 28, stop[0] + 17, 36), 1.5, "#fda4af")
    surface.text((stop[0] + 22, 32), "Stop", 11, "#f8dce2", bold=True)
    return surface.finish(), stop


def render_pill(text, tone="working", phase=0.0, hover_stop=False, audio_level=None):
    """Render a glass task capsule with a four-bar animated emblem."""
    base, stop = _pill_base(text, tone, hover_stop)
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


@lru_cache(maxsize=32)
def _guardian_base(summary, hover):
    summary = _fit_text(summary, 16, 408, bold=True)
    width = max(310, math.ceil(_font(16, True).getlength(summary) / SSAA) + 56)
    height = 146
    surface = _Surface(width, height)
    _glass(surface, (10, 8, width - 10, height - 11), 18, TONES["confirm"])
    surface.ellipse((26, 24, 32, 30), fill=TONES["confirm"])
    surface.text((40, 27), "Guardian", 12, "#fcd88a", bold=True)
    surface.text((26, 53), summary, 16, "#f1f5f9", bold=True)
    confirm = (26, 75, width - 124, 111)
    cancel = (width - 114, 75, width - 26, 111)
    surface.rounded(confirm, 18, "#34d399" if hover == "confirm" else "#1b9e79",
                    "#92f5ce" if hover == "confirm" else "#47cfa2")
    surface.rounded(cancel, 18, "#354152" if hover == "cancel" else "#1b2534", "#536176")
    surface.text(((confirm[0] + confirm[2]) / 2, 93), "Confirm", 13, "#052b22", True, "mm")
    surface.text(((cancel[0] + cancel[2]) / 2, 93), "Cancel", 13, "#dce5ee", True, "mm")
    surface.rounded((26, 120, width - 26, 123), 1.5, "#303b48")
    return surface.finish(), confirm, cancel


def render_guardian(summary, progress=1.0, hover=None):
    """Render a confirmation card and its two button hit rectangles."""
    base, confirm, cancel = _guardian_base(summary, hover)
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
    """Export a QA sheet of every renderer over both dark and light backgrounds."""
    width, height = 1040, 770
    sheet = Image.new("RGBA", (width, height), "#101823")
    draw = ImageDraw.Draw(sheet)
    draw.text((28, 20), "DSH Glide  /  Visual engine", font=_font(24, True, 1), fill="#f1f5f9")
    draw.text((29, 58), "Per-pixel alpha · Figma/Skydive cursor · light and dark checks", font=_font(14, False, 1), fill="#9aacbf")
    for left, colors in ((24, ("#e8edf3", "#cfd9e3")), (532, ("#172231", "#202d3d"))):
        for y in range(92, 752, 20):
            for x in range(left, left + 484, 20):
                draw.rectangle((x, y, min(x + 19, left + 483), y + 19),
                               fill=colors[((x - left) // 20 + (y - 92) // 20) % 2])
        components = [
            (render_cursor()[0], (20, 4)),
            (render_cursor(.50, TONES["confirm"])[0], (164, 4)),
            (render_pill("Working · 正在观察", "working", .2)[0], (18, 96)),
            (render_pill("Listening… 正在聆听", "listening", .45, False, audio_level=0.75)[0], (18, 156)),
            (render_pill("Awaiting confirmation", "confirm", .6, True)[0], (18, 216)),
            (render_pill("Ready", "ready", .4)[0], (18, 276)),
            (render_pill("Stopped", "stopped", .8)[0], (18, 336)),
            (render_guardian("Click left (580, 292)", .68, "confirm")[0], (18, 400)),
            (render_box_annotation(270, 78, TONES["working"]), (18, 550)),
            (render_text_annotation("目标区域 · Target", TONES["ready"]), (36, 528)),
        ]
        for image, (x, y) in components:
            sheet.alpha_composite(image, (left + x, 92 + y))
    sheet.save(path)
