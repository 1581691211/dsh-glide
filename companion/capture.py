"""Capture the Windows desktop using physical, virtual-desktop coordinates."""

import atexit
import base64
import ctypes
from ctypes import wintypes
import hashlib
import io
import math
import sys
import threading
import time

from PIL import Image, ImageChops, ImageDraw, ImageGrab

from .layered import _BitmapInfoHeader, _bind, _checked


class _FastScreenGrabber:
    """Reuse a top-down 32-bit DIB and memory DC across desktop grabs."""

    def __init__(self):
        self._lock = threading.Lock()
        self._memory = self._bitmap = self._previous = None
        self._bits = ctypes.c_void_p()
        self._size = None
        self._initialized = False

    def _initialize(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        handle, hwnd = wintypes.HANDLE, wintypes.HWND
        self._metrics = _bind(user, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
        self._get_dc = _bind(user, "GetDC", handle, hwnd)
        self._release_dc = _bind(user, "ReleaseDC", ctypes.c_int, hwnd, handle)
        self._create_dc = _bind(gdi, "CreateCompatibleDC", handle, handle)
        self._delete_dc = _bind(gdi, "DeleteDC", wintypes.BOOL, handle)
        self._create_dib = _bind(gdi, "CreateDIBSection", handle, handle,
                                 ctypes.POINTER(_BitmapInfoHeader), wintypes.UINT,
                                 ctypes.POINTER(ctypes.c_void_p), handle, wintypes.DWORD)
        self._select = _bind(gdi, "SelectObject", handle, handle, handle)
        self._delete_object = _bind(gdi, "DeleteObject", wintypes.BOOL, handle)
        self._blt = _bind(gdi, "BitBlt", wintypes.BOOL, handle, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int, handle, ctypes.c_int, ctypes.c_int,
                          wintypes.DWORD)
        self._flush = _bind(gdi, "GdiFlush", wintypes.BOOL)
        self._initialized = True

    def _free_bitmap(self):
        if self._previous:
            self._select(self._memory, self._previous)
        if self._bitmap:
            self._delete_object(self._bitmap)
        self._previous = self._bitmap = self._size = None
        self._bits = ctypes.c_void_p()

    def _close(self):
        self._free_bitmap()
        if self._memory:
            self._delete_dc(self._memory)
            self._memory = None

    def close(self):
        with self._lock:
            self._close()

    def grab(self, x, y, width, height):
        with self._lock:
            if not self._initialized:
                self._initialize()
            # The display topology may have changed since capture validated
            # the region. BitBlt only clips the destination rectangle.
            left, top, w, h = (self._metrics(i) for i in (76, 77, 78, 79))
            if x < left or y < top or x + width > left + w or y + height > top + h:
                raise OSError("desktop bounds changed during capture")
            screen = _checked(self._get_dc(None))
            try:
                if not self._memory:
                    self._memory = _checked(self._create_dc(screen))
                if self._size != (width, height):
                    self._free_bitmap()
                    info = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32)
                    self._bitmap = _checked(self._create_dib(
                        screen, ctypes.byref(info), 0, ctypes.byref(self._bits), None, 0))
                    self._previous = _checked(self._select(self._memory, self._bitmap))
                    self._size = (width, height)
                # Match ImageGrab's default SRCCOPY capture. Flush GDI before
                # accessing the DIB directly from CPU memory.
                _checked(self._blt(self._memory, 0, 0, width, height, screen, x, y, 0x00CC0020))
                _checked(self._flush())
                pixels = (ctypes.c_ubyte * (width * height * 4)).from_address(self._bits.value)
                # BGRX -> RGB copies the pixels, so future grabs cannot mutate this image.
                return Image.frombuffer("RGB", (width, height), pixels, "raw", "BGRX", 0, 1)
            except Exception:
                self._close()
                raise
            finally:
                self._release_dc(None, screen)


_fast_grabber = _FastScreenGrabber()
atexit.register(_fast_grabber.close)
# Keep the most recent raw frame so a caller's previous capture hash can
# identify a baseline even if the screen has already changed before waiting.
_last_frame = None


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


def _draw_grid(image, x, y, width, height, spacing, *, subtle=False):
    draw = ImageDraw.Draw(image, "RGBA" if subtle else None)
    line_color = (0, 183, 255, 85) if subtle else "#00b7ff"
    text_color = (255, 255, 255, 210) if subtle else "white"
    stroke_color = (0, 0, 0, 155) if subtle else "black"
    sx, sy = image.width / width, image.height / height
    for coordinate in range(math.ceil(x / spacing) * spacing, x + width, spacing):
        px = round((coordinate - x) * sx)
        draw.line((px, 0, px, image.height), fill=line_color)
        draw.text((px + 3, 3), str(coordinate), fill=text_color, stroke_width=1, stroke_fill=stroke_color)
    for coordinate in range(math.ceil(y / spacing) * spacing, y + height, spacing):
        py = round((coordinate - y) * sy)
        draw.line((0, py, image.width, py), fill=line_color)
        draw.text((3, py + 3), str(coordinate), fill=text_color, stroke_width=1, stroke_fill=stroke_color)


def _capture_settings(region, scale, grid, format, quality, max_dimension):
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
    effective_scale = scale
    longest = max(width, height)
    if max_dimension is not None and round(longest * effective_scale) > max_dimension:
        effective_scale = min(effective_scale, max_dimension / longest)
    target_w = max(1, round(width * effective_scale))
    target_h = max(1, round(height * effective_scale))
    if max_dimension is not None:
        target_w = min(target_w, max_dimension)
        target_h = min(target_h, max_dimension)
    return (x, y, width, height), region is None, (target_w, target_h), effective_scale, spacing, format, quality


def _grab_rgb(bounds, whole_desktop):
    x, y, width, height = bounds
    try:
        image = _fast_grabber.grab(x, y, width, height)
    except Exception:
        bbox = None if whole_desktop else (x, y, x + width, y + height)
        image = ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
    if image.size != (width, height):
        # Display topology can change between reading metrics and capturing.
        raise RuntimeError("desktop dimensions changed during capture")
    return image


def _encode_capture(image, settings, *, subtle_grid=False):
    bounds, _, size, effective_scale, spacing, format, quality = settings
    x, y, width, height = bounds
    if size != image.size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    if spacing is not None:
        image = image.copy()
        _draw_grid(image, x, y, width, height, spacing, subtle=subtle_grid)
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


def capture(region=None, scale=1.0, grid=False, format="png", quality=90, max_dimension=None):
    """Return a base64 image, desktop coordinates, dimensions and byte hash.

    A positive integer grid sets its spacing in desktop pixels. The effective
    scale includes any additional downsampling to max_dimension.
    """
    global _last_frame
    settings = _capture_settings(region, scale, grid, format, quality, max_dimension)
    frame = _grab_rgb(*settings[:2])
    result = _encode_capture(frame, settings)
    _last_frame = (result["sha256"], settings[0], frame)
    return result


def compute_changed_bbox(prev_rgb, curr_rgb, grid_step=16):
    """Return the changed pixel bounds, rounded out to grid cells, or None."""
    grid_step = integer(grid_step, "grid_step")
    if grid_step < 1:
        raise ValueError("grid_step must be positive")
    if prev_rgb.size != curr_rgb.size:
        return {"x": 0, "y": 0, "width": curr_rgb.width, "height": curr_rgb.height}
    bbox = ImageChops.difference(prev_rgb, curr_rgb).getbbox()
    if bbox is None:
        return None
    left, top, right, bottom = bbox
    x, y = left // grid_step * grid_step, top // grid_step * grid_step
    right = min(curr_rgb.width, math.ceil(right / grid_step) * grid_step)
    bottom = min(curr_rgb.height, math.ceil(bottom / grid_step) * grid_step)
    return {"x": x, "y": y, "width": right - x, "height": bottom - y}


def wait_for_frame(region=None, scale=1.0, grid=False, format="jpeg", quality=82,
                   max_dimension=1280, previous_sha256=None, timeout_ms=320,
                   poll_ms=25, settle_ms=60, *, _stop_event=None):
    """Wait for a changed capture hash to remain stable, up to the deadline.

    Without a previous hash, the first grab is the baseline. Changed bounds
    describe the unscaled desktop pixels when that baseline frame is available.
    """
    global _last_frame
    number(timeout_ms, "timeout_ms", 0, 300000)
    number(poll_ms, "poll_ms", 1, 300000)
    number(settle_ms, "settle_ms", 0, 300000)
    if previous_sha256 is not None and not isinstance(previous_sha256, str):
        raise ValueError("previous_sha256 must be a string")
    settings = _capture_settings(region, scale, grid, format, quality, max_dimension)
    started = time.monotonic()
    deadline = started + timeout_ms / 1000
    next_poll = started + poll_ms / 1000
    previous = _last_frame
    frame = _grab_rgb(*settings[:2])
    result = _encode_capture(frame, settings)
    baseline_hash = result["sha256"] if previous_sha256 is None else previous_sha256
    baseline = frame if result["sha256"] == baseline_hash else None
    if baseline is None and previous is not None and previous[:2] == (baseline_hash, settings[0]):
        baseline = previous[2]
    last_change = time.monotonic()

    while True:
        now = time.monotonic()
        changed = result["sha256"] != baseline_hash
        remaining = deadline - now
        if remaining <= 0 or (changed and now - last_change >= settle_ms / 1000):
            break
        delay = min(max(0, next_poll - now), remaining)
        if _stop_event is not None:
            if _stop_event.wait(delay):
                break
        else:
            time.sleep(delay)
        next_poll = time.monotonic() + poll_ms / 1000
        current = _grab_rgb(*settings[:2])
        if ImageChops.difference(frame, current).getbbox() is not None:
            frame = current
            updated = _encode_capture(frame, settings)
            if updated["sha256"] != result["sha256"]:
                last_change = time.monotonic()
            result = updated
            if result["sha256"] == baseline_hash and baseline is None:
                baseline = frame

    _last_frame = (result["sha256"], settings[0], frame)
    result["changed"] = result["sha256"] != baseline_hash
    if result["changed"] and baseline is not None:
        bbox = compute_changed_bbox(baseline, frame)
        if bbox is not None:
            bbox["x"] += settings[0][0]
            bbox["y"] += settings[0][1]
            result["changed_bbox"] = bbox
    return result
