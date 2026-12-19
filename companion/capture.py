"""Capture the Windows desktop using physical, virtual-desktop coordinates."""

import base64
import ctypes
import hashlib
import io
import math
import sys

from PIL import Image, ImageDraw, ImageGrab


def enable_dpi_awareness():
    """Call before creating any windows or reading desktop coordinates."""
    if sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        set_context = user32.SetProcessDpiAwarenessContext
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = ctypes.c_int
        if set_context(ctypes.c_void_p(-4)):
            return
    except AttributeError:
        pass
    try:
        if ctypes.WinDLL("shcore").SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    user32.SetProcessDPIAware()


def desktop_bounds():
    """Return (left, top, width, height) including secondary monitors."""
    user32 = ctypes.WinDLL("user32")
    return tuple(user32.GetSystemMetrics(index) for index in (76, 77, 78, 79))


def integer(value, name):
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value


def number(value, name, minimum, maximum):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def parse_region(region):
    if isinstance(region, dict):
        try:
            x, y, width, height = (region[key] for key in ("x", "y", "width", "height"))
        except KeyError as exc:
            raise ValueError("region requires x, y, width and height") from exc
    elif isinstance(region, (list, tuple)) and len(region) == 4:
        x, y, width, height = region
    else:
        raise ValueError("region must contain x, y, width and height")
    x, y, width, height = (integer(value, "region coordinate") for value in (x, y, width, height))
    if width <= 0 or height <= 0:
        raise ValueError("region dimensions must be positive")
    return x, y, width, height


def _draw_grid(image, x, y, width, height, spacing):
    draw = ImageDraw.Draw(image)
    sx, sy = image.width / width, image.height / height
    for coordinate in range(math.ceil(x / spacing) * spacing, x + width, spacing):
        px = round((coordinate - x) * sx)
        draw.line((px, 0, px, image.height), fill="#00b7ff")
        draw.text((px + 3, 3), str(coordinate), fill="white", stroke_width=1, stroke_fill="black")
    for coordinate in range(math.ceil(y / spacing) * spacing, y + height, spacing):
        py = round((coordinate - y) * sy)
        draw.line((0, py, image.width, py), fill="#00b7ff")
        draw.text((3, py + 3), str(coordinate), fill="white", stroke_width=1, stroke_fill="black")


def capture(region=None, scale=1.0, grid=False, format="png", quality=90, max_dimension=None):
    """Return a base64 image in ``data``, with its dimensions and byte hash.

    Regions are (x, y, width, height) in desktop pixels. Grid labels use
    desktop coordinates; a positive integer grid sets its pixel spacing.
    When ``max_dimension`` is set, the image is downsampled further so its
    longest side does not exceed ``max_dimension`` and the effective ``scale``
    is reported in the result.
    """
    scale = number(scale, "scale", 0.25, 1.0)
    if max_dimension is not None:
        max_dimension = integer(max_dimension, "max_dimension")
        number(max_dimension, "max_dimension", 64, 8192)
    if not isinstance(format, str) or format.lower() not in ("png", "jpeg", "jpg"):
        raise ValueError("format must be png or jpeg")
    format = "jpeg" if format.lower() in ("jpeg", "jpg") else "png"
    quality = integer(quality, "quality")
    number(quality, "quality", 1, 100)
    if grid is True:
        spacing = 100
    elif grid is False:
        spacing = None
    else:
        spacing = integer(grid, "grid")
        if spacing < 1:
            raise ValueError("grid spacing must be positive")

    enable_dpi_awareness()
    desktop = desktop_bounds()
    x, y, width, height = desktop if region is None else parse_region(region)
    left, top, desktop_width, desktop_height = desktop
    if width <= 0 or height <= 0:
        raise RuntimeError("desktop is unavailable")
    if x < left or y < top or x + width > left + desktop_width or y + height > top + desktop_height:
        raise ValueError("region is outside the virtual desktop")
    bbox = None if region is None else (x, y, x + width, y + height)
    image = ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
    if image.size != (width, height):
        # Display topology can change between reading metrics and capturing.
        raise RuntimeError("desktop dimensions changed during capture")
    effective_scale = scale
    longest = max(width, height)
    if max_dimension is not None and round(longest * effective_scale) > max_dimension:
        effective_scale = min(effective_scale, max_dimension / longest)
    target_w = max(1, round(width * effective_scale))
    target_h = max(1, round(height * effective_scale))
    if max_dimension is not None:
        target_w = min(target_w, max_dimension)
        target_h = min(target_h, max_dimension)
    size = (target_w, target_h)
    if size != image.size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    if spacing is not None:
        _draw_grid(image, x, y, width, height, spacing)
    buffer = io.BytesIO()
    options = {"quality": quality} if format == "jpeg" else {}
    image.save(buffer, format=format.upper(), **options)
    encoded = buffer.getvalue()
    return {
        "data": base64.b64encode(encoded).decode("ascii"),
        "format": format,
        "width": image.width,
        "height": image.height,
        "source": {"width": width, "height": height},
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "origin": {"x": x, "y": y},
        "scale": round(effective_scale, 6),
    }
