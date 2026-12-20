"""Physical desktop coordinates, bounded frame history and immutable scenes."""

import base64
from collections import OrderedDict
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
import math
import ntpath
import sys
import threading
import time
from itertools import islice

from PIL import Image

from . import capture
from .layered import _bind


@contextmanager
def _physical_coordinates():
    """Use per-monitor awareness even if the host already set its process DPI."""
    capture.enable_dpi_awareness()
    setter = getattr(ctypes.WinDLL("user32"), "SetThreadDpiAwarenessContext", None)
    previous = None
    if setter is not None:
        setter.argtypes = [ctypes.c_void_p]
        setter.restype = ctypes.c_void_p
        previous = setter(ctypes.c_void_p(-4))
    try:
        yield
    finally:
        if previous:
            setter(previous)


@dataclass(frozen=True)
class WindowIdentity:
    hwnd: int
    pid: int
    process: str
    title: str
    bounds_px: tuple[int, int, int, int]
    process_create_time: int  # Windows FILETIME, in 100 ns ticks

    def __post_init__(self):
        object.__setattr__(self, "bounds_px", tuple(self.bounds_px))

    @property
    def key(self):
        return self.hwnd, self.pid, self.process_create_time

    def to_dict(self):
        result = asdict(self)
        result["hwnd"] = hex(self.hwnd)
        result["bounds_px"] = list(self.bounds_px)
        return result


def is_glide_overlay(hwnd):
    if sys.platform != "win32" or not hwnd:
        return False
    user = ctypes.WinDLL("user32")
    get_class = _bind(user, "GetClassNameW", ctypes.c_int, wintypes.HWND,
                      wintypes.LPWSTR, ctypes.c_int)
    name = ctypes.create_unicode_buffer(256)
    get_class(hwnd, name, len(name))
    return name.value.startswith("DSHGlideLayered_")


def _visible_window_rect(hwnd, get_rect, is_iconic=None):
    """Return the visible window bounds, excluding Win10/11 DWM invisible resize borders."""
    iconic = bool(is_iconic(hwnd)) if is_iconic is not None else False
    if not iconic:
        rect = wintypes.RECT()
        try:
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            dwm_get = _bind(dwmapi, "DwmGetWindowAttribute", ctypes.c_long,
                            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
            # DWMWA_EXTENDED_FRAME_BOUNDS (9) strips the ~7-8px invisible DWM shadow/resize margin.
            if dwm_get(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
                if rect.right > rect.left and rect.bottom > rect.top:
                    return rect
        except OSError:
            pass
    rect = wintypes.RECT()
    if not get_rect(hwnd, ctypes.byref(rect)):
        return None
    return rect


def get_window_identity(hwnd):
    """Return None if a window has vanished or its process cannot be identified."""
    if sys.platform != "win32" or not hwnd or is_glide_overlay(hwnd):
        return None
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_pid = _bind(user, "GetWindowThreadProcessId", wintypes.DWORD,
                    wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    get_rect = _bind(user, "GetWindowRect", wintypes.BOOL, wintypes.HWND,
                     ctypes.POINTER(wintypes.RECT))
    is_iconic = _bind(user, "IsIconic", wintypes.BOOL, wintypes.HWND)
    get_title = _bind(user, "GetWindowTextW", ctypes.c_int, wintypes.HWND,
                      wintypes.LPWSTR, ctypes.c_int)
    title_length = _bind(user, "GetWindowTextLengthW", ctypes.c_int, wintypes.HWND)
    open_process = _bind(kernel, "OpenProcess", wintypes.HANDLE, wintypes.DWORD,
                         wintypes.BOOL, wintypes.DWORD)
    close = _bind(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    query_image = _bind(kernel, "QueryFullProcessImageNameW", wintypes.BOOL,
                        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                        ctypes.POINTER(wintypes.DWORD))
    times = _bind(kernel, "GetProcessTimes", wintypes.BOOL, wintypes.HANDLE,
                  *([ctypes.POINTER(wintypes.FILETIME)] * 4))
    pid = wintypes.DWORD()
    if not get_pid(hwnd, ctypes.byref(pid)):
        return None
    handle = open_process(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        path = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(path))
        stamps = [wintypes.FILETIME() for _ in range(4)]
        if not query_image(handle, 0, path, ctypes.byref(length)) or not times(
                handle, *(ctypes.byref(stamp) for stamp in stamps)):
            return None
        created = (stamps[0].dwHighDateTime << 32) | stamps[0].dwLowDateTime
        with _physical_coordinates():
            rect = _visible_window_rect(hwnd, get_rect, is_iconic)
            if rect is None:
                return None
            title = ctypes.create_unicode_buffer(title_length(hwnd) + 1)
            get_title(hwnd, title, len(title))
        check_pid = wintypes.DWORD()
        if not get_pid(hwnd, ctypes.byref(check_pid)) or check_pid.value != pid.value:
            return None
        return WindowIdentity(int(hwnd), pid.value, ntpath.basename(path.value), title.value,
                              (rect.left, rect.top, rect.right - rect.left,
                               rect.bottom - rect.top), created)
    finally:
        close(handle)


def get_foreground_window():
    if sys.platform != "win32":
        return None
    foreground = _bind(ctypes.WinDLL("user32"), "GetForegroundWindow", wintypes.HWND)
    hwnd = foreground()
    identity = get_window_identity(hwnd)
    return identity if foreground() == hwnd else None


def _visible_windows():
    if sys.platform != "win32":
        return
    user = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    enumerate_windows = _bind(user, "EnumWindows", wintypes.BOOL, callback_type, wintypes.LPARAM)
    visible = _bind(user, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)
    minimized = _bind(user, "IsIconic", wintypes.BOOL, wintypes.HWND)
    handles = []

    @callback_type
    def collect(hwnd, lparam):
        handles.append(hwnd)
        return True

    if not enumerate_windows(collect, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    for hwnd in handles:
        if not visible(hwnd):
            continue
        window = get_window_identity(hwnd)  # also excludes Glide overlays
        if window and window.title.strip() and min(window.bounds_px[2:]) > 0:
            yield window, bool(minimized(hwnd))


def list_windows(limit=30):
    """Return visible, titled top-level windows in desktop z-order."""
    limit = capture.integer(limit, "limit")
    if limit < 0:
        raise ValueError("limit must be nonnegative")
    windows = []
    for window, minimized in islice(_visible_windows(), limit):
        windows.append({"hwnd": hex(window.hwnd), "pid": window.pid, "process": window.process,
                        "title": window.title, "bounds_px": list(window.bounds_px),
                        "minimized": minimized})
    return windows


def _window_selector(title=None, process=None, hwnd=None):
    for value, name in ((title, "title"), (process, "process")):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{name} must be a nonempty string")
    if isinstance(hwnd, str):
        try:
            hwnd = int(hwnd, 16 if hwnd.lower().startswith("0x") else 10)
        except ValueError as exc:
            raise ValueError("hwnd must be a positive window handle") from exc
    if hwnd is not None and (type(hwnd) is not int or hwnd <= 0):
        raise ValueError("hwnd must be a positive window handle")
    if title is None and process is None and hwnd is None:
        raise ValueError("provide title, process or hwnd")
    return title.casefold() if title else None, process.casefold() if process else None, hwnd


def _bring_to_foreground(window, minimized):
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    hwnd = window.hwnd
    foreground = _bind(user, "GetForegroundWindow", wintypes.HWND)
    is_iconic = _bind(user, "IsIconic", wintypes.BOOL, wintypes.HWND)
    restore = _bind(user, "ShowWindow", wintypes.BOOL, wintypes.HWND, ctypes.c_int)
    bring_top = _bind(user, "BringWindowToTop", wintypes.BOOL, wintypes.HWND)
    set_pos = _bind(user, "SetWindowPos", wintypes.BOOL, wintypes.HWND, wintypes.HWND,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)
    get_long = _bind(user, "GetWindowLongW", ctypes.c_long, wintypes.HWND, ctypes.c_int)
    activate = _bind(user, "SetForegroundWindow", wintypes.BOOL, wintypes.HWND)
    thread_id = _bind(user, "GetWindowThreadProcessId", wintypes.DWORD, wintypes.HWND,
                      ctypes.POINTER(wintypes.DWORD))
    current_thread = _bind(kernel, "GetCurrentThreadId", wintypes.DWORD)
    attach = _bind(user, "AttachThreadInput", wintypes.BOOL, wintypes.DWORD,
                   wintypes.DWORD, wintypes.BOOL)
    hwnd_topmost = ctypes.c_void_p(-1)
    hwnd_notopmost = ctypes.c_void_p(-2)
    swp_show_only = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW

    def wait_for_foreground(attempts=12):
        for _ in range(attempts):
            if foreground() == hwnd and not is_iconic(hwnd):
                return True
            time.sleep(.02)
        return foreground() == hwnd and not is_iconic(hwnd)

    def wait_restored():
        for _ in range(15):
            if not is_iconic(hwnd):
                break
            time.sleep(.02)

    was_minimized = bool(minimized or is_iconic(hwnd))
    if was_minimized:
        restore(hwnd, 9)  # SW_RESTORE
        wait_restored()
    if foreground() == hwnd or (activate(hwnd) and wait_for_foreground(8)):
        if was_minimized:
            time.sleep(.06)
        return

    caller = current_thread()
    other_threads = dict.fromkeys((thread_id(foreground(), None), thread_id(hwnd, None)))
    attached = []
    try:
        for other in other_threads:
            if other and other != caller and attach(caller, other, True):
                attached.append(other)
        if is_iconic(hwnd):
            restore(hwnd, 9)  # SW_RESTORE
            wait_restored()
        if foreground() != hwnd:
            # Brief topmost toggle lifts the window reliably above background Electron/Chromium hosts
            # without stripping WS_EX_TOPMOST from windows that were already topmost.
            ex_style = get_long(hwnd, -20)
            was_topmost = isinstance(ex_style, int) and bool(ex_style & 0x00000008)
            set_pos(hwnd, hwnd_topmost, 0, 0, 0, 0, swp_show_only)
            if not was_topmost:
                set_pos(hwnd, hwnd_notopmost, 0, 0, 0, 0, swp_show_only)
            bring_top(hwnd)
            activate(hwnd)
    finally:
        for other in reversed(attached):
            attach(caller, other, False)
    if not wait_for_foreground(15):
        raise OSError("could not activate window")
    if was_minimized:
        time.sleep(.06)


def activate_window(title=None, process=None, hwnd=None):
    """Restore and activate the first visible window matching the supplied selector."""
    title, process, hwnd = _window_selector(title, process, hwnd)
    for window, minimized in _visible_windows():
        if (hwnd is None or hwnd == window.hwnd) and (
                title is None or title in window.title.casefold()) and (
                process is None or process in window.process.casefold()):
            # Verify that the selected handle still belongs to the same process instance.
            current = get_window_identity(window.hwnd)
            if current is None or current.key != window.key:
                continue
            _bring_to_foreground(current, minimized)
            refreshed = get_window_identity(window.hwnd)
            if refreshed is None or refreshed.key != window.key:
                raise ValueError("window no longer exists")
            return refreshed
    raise ValueError("window not found")


def _desktop_bounds():
    with _physical_coordinates():
        return capture.desktop_bounds()


def _grab_region(region):
    with _physical_coordinates():
        return capture._grab_rgb(region, False)


@dataclass(frozen=True)
class CoordinateTransform:
    origin: tuple[float, float]
    scale_x: float
    scale_y: float

    def __post_init__(self):
        object.__setattr__(self, "origin", tuple(self.origin))
        if len(self.origin) != 2 or not all(math.isfinite(v) for v in self.origin):
            raise ValueError("origin must contain two finite coordinates")
        if not all(math.isfinite(v) and v > 0 for v in (self.scale_x, self.scale_y)):
            raise ValueError("scales must be finite and positive")

    @classmethod
    def from_sizes(cls, region, size):
        x, y, width, height = capture.parse_region(region)
        return cls((x, y), size[0] / width, size[1] / height)

    def physical_to_frame(self, x, y):
        return (x - self.origin[0]) * self.scale_x, (y - self.origin[1]) * self.scale_y

    def frame_to_physical(self, x, y):
        return x / self.scale_x + self.origin[0], y / self.scale_y + self.origin[1]

    def rect_to_frame(self, rect):
        x, y, w, h = rect
        return (*self.physical_to_frame(x, y), w * self.scale_x, h * self.scale_y)

    def rect_to_physical(self, rect):
        x, y, w, h = rect
        return (*self.frame_to_physical(x, y), w / self.scale_x, h / self.scale_y)


@dataclass(frozen=True)
class RawFrame:
    frame_id: int
    scene_revision: int
    key: tuple
    region: tuple[int, int, int, int]
    rgb: bytes

    def image(self):
        return Image.frombytes("RGB", self.region[2:], self.rgb)


@dataclass(frozen=True)
class EncodedFrame:
    frame_id: int
    scene_revision: int
    data: bytes
    format: str
    sha256: str
    width: int
    height: int
    region: tuple[int, int, int, int]
    scale: float

    @property
    def transform(self):
        return CoordinateTransform.from_sizes(self.region, (self.width, self.height))

    def to_dict(self):
        x, y, w, h = self.region
        return {"frame_id": self.frame_id, "scene_revision": self.scene_revision,
                "data": base64.b64encode(self.data).decode("ascii"), "format": self.format,
                "sha256": self.sha256, "width": self.width, "height": self.height,
                "source": {"width": w, "height": h}, "origin": {"x": x, "y": y},
                "scale": self.scale, "scale_x": self.transform.scale_x,
                "scale_y": self.transform.scale_y}


def _encoding_options(scale=1.0, format="png", quality=90, max_dimension=None, grid=False):
    scale = capture.number(scale, "scale", .25, 1.0)
    if not isinstance(format, str) or format.lower() not in ("png", "jpeg", "jpg"):
        raise ValueError("format must be png or jpeg")
    format = "jpeg" if format.lower() in ("jpeg", "jpg") else "png"
    capture.number(capture.integer(quality, "quality"), "quality", 1, 100)
    if max_dimension is not None:
        capture.number(capture.integer(max_dimension, "max_dimension"), "max_dimension", 64, 8192)
    spacing = 100 if grid is True else None if grid is False else capture.integer(grid, "grid")
    if spacing is not None and spacing < 1:
        raise ValueError("grid spacing must be positive")
    return scale, format, spacing


class FrameStore:
    """FIFO ring across scopes, bounded by raw and cached encoded byte sizes."""

    def __init__(self, max_frames=8, max_bytes=64 * 1024 * 1024):
        if max_frames < 1 or max_bytes < 1:
            raise ValueError("frame store limits must be positive")
        self.max_frames, self.max_bytes = max_frames, max_bytes
        self._lock = threading.RLock()
        self._frames = OrderedDict()
        self._encoded = {}
        self._bytes = self._frame_id = self._scene_revision = 0

    @property
    def bytes_used(self):
        with self._lock:
            return self._bytes

    def __len__(self):
        with self._lock:
            return len(self._frames)

    def next_scene_revision(self):
        with self._lock:
            self._scene_revision += 1
            return self._scene_revision

    @staticmethod
    def key(scope, window, region, topology=None):
        return scope, window.key if window else None, tuple(region), topology

    def add(self, image, *, scope="desktop", window=None, region=None, topology=None,
            scene_revision=None):
        region = capture.parse_region(region if region is not None else (0, 0, *image.size))
        if image.size != region[2:]:
            raise ValueError("raw frame dimensions must match its physical region")
        rgb = image.convert("RGB").tobytes()
        with self._lock:
            self._frame_id += 1
            if scene_revision is None:
                scene_revision = self.next_scene_revision()
            frame = RawFrame(self._frame_id, scene_revision,
                             self.key(scope, window, region, topology), region, rgb)
            # An oversized capture can still be returned to its caller without retaining it.
            if len(rgb) <= self.max_bytes:
                while self._frames and (len(self._frames) >= self.max_frames or
                                        self._bytes + len(rgb) > self.max_bytes):
                    self._evict()
                self._frames[frame.frame_id] = frame
                self._encoded[frame.frame_id] = {}
                self._bytes += len(rgb)
            return frame

    def _evict(self):
        frame_id, frame = self._frames.popitem(last=False)
        self._bytes -= len(frame.rgb) + sum(len(item.data) for item in self._encoded.pop(frame_id).values())

    def get(self, frame_id):
        with self._lock:
            return self._frames.get(frame_id)

    def latest(self, scope, window, region, topology=None):
        key = self.key(scope, window, region, topology)
        with self._lock:
            return next((frame for frame in reversed(self._frames.values()) if frame.key == key), None)

    def encode(self, frame, *, scale=1.0, format="png", quality=90, max_dimension=None,
               grid=False, subtle_grid=False):
        scale, format, spacing = _encoding_options(scale, format, quality, max_dimension, grid)
        if max_dimension is not None:
            scale = min(scale, max_dimension / max(frame.region[2:]))
        size = tuple(max(1, round(n * scale)) for n in frame.region[2:])
        key = size, scale, format, quality if format == "jpeg" else None, spacing, subtle_grid
        with self._lock:
            cache = self._encoded.get(frame.frame_id) if self.get(frame.frame_id) is frame else None
            if cache is not None and key in cache:
                return cache[key]
            result = capture._encode_capture(frame.image(), (frame.region, False, size, scale,
                                                              spacing, format, quality),
                                             subtle_grid=subtle_grid)
            encoded = EncodedFrame(frame.frame_id, frame.scene_revision, base64.b64decode(result["data"]),
                                   format, result["sha256"], *size, frame.region, result["scale"])
            if cache is not None and self._bytes + len(encoded.data) <= self.max_bytes:
                cache[key] = encoded
                self._bytes += len(encoded.data)
            return encoded


@dataclass(frozen=True)
class Observation:
    observation_id: str
    scene_revision: int
    generation: int
    window: WindowIdentity | None
    frame: EncodedFrame
    uia_status: str
    elements: tuple
    auto_grid: bool = False

    def to_dict(self):
        return {"observation_id": self.observation_id, "scene_revision": self.scene_revision,
                "generation": self.generation, "window": self.window.to_dict() if self.window else None,
                "frame": self.frame.to_dict(), "uia_status": self.uia_status,
                "elements": [element.to_dict() for element in self.elements],
                "auto_grid": self.auto_grid}


def _intersection(a, b):
    x, y = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    return x, y, max(0, right - x), max(0, bottom - y)


class ObservationService:
    """Capture pixels concurrently with UIA, publishing elements only on a stable scene."""

    def __init__(self, frame_store=None, uia_worker=None, *, foreground=get_foreground_window,
                 identity=get_window_identity, grab=None, desktop=_desktop_bounds):
        from .uia import UIAWorker
        self.frame_store = frame_store if frame_store is not None else FrameStore()
        self.uia = uia_worker if uia_worker is not None else UIAWorker(identity=identity, foreground=foreground)
        self._owns_worker = uia_worker is None
        self._foreground, self._identity, self._desktop = foreground, identity, desktop
        self._grab = grab or _grab_region
        self._lock = threading.Lock()

    def close(self):
        if self._owns_worker:
            self.uia.close()

    def observe(self, *, generation=0, hwnd=None, scope="active_window", region=None,
                element_limit=80, uia=True, grid=False, **encoding):
        if type(uia) is not bool:
            raise ValueError("uia must be a boolean")
        capture.number(capture.integer(element_limit, "element_limit"), "element_limit", 1, 2147483647)
        automatic = grid == "auto"
        _encoding_options(grid=False if automatic else grid, **encoding)
        if scope not in ("desktop", "active_window"):
            raise ValueError("unsupported capture scope")
        with self._lock:
            revision = self.frame_store.next_scene_revision()
            observation_id = f"obs{revision}"
            foreground = self._foreground()
            window = foreground if hwnd is None else self._identity(hwnd)
            desktop = tuple(self._desktop())
            if region is None:
                region = window.bounds_px if window and scope == "active_window" else desktop
            region = _intersection(capture.parse_region(region), desktop)
            if min(region[2:]) <= 0:
                raise ValueError("capture region is outside the virtual desktop")

            def stable():
                return (self._foreground() == foreground and tuple(self._desktop()) == desktop and
                        (window is None or self._identity(window.hwnd) == window))

            ticket = self.uia.begin_observe(window, element_limit=element_limit,
                                            observation_id=observation_id, region=region) if uia and window else None
            try:
                image = self._grab(region)
                capture_stable = stable()
            finally:
                result = self.uia.finish(ticket) if ticket is not None else None
            # Check again after the provider returns, including after an encoding delay.
            capture_stable = capture_stable and stable()
            raw = self.frame_store.add(image, scope=scope, window=window if capture_stable else None,
                                       region=region, topology=desktop, scene_revision=revision)
            elements = result.elements if result and capture_stable else ()
            auto_grid = automatic and len(elements) <= 6
            frame = self.frame_store.encode(raw, grid=auto_grid if automatic else grid,
                                            subtle_grid=auto_grid, **encoding)
            if not capture_stable or not stable():
                if uia:
                    self.uia.invalidate(observation_id)
                if automatic and not auto_grid:
                    auto_grid = True
                    frame = self.frame_store.encode(raw, grid=True, subtle_grid=True, **encoding)
                return Observation(observation_id, revision, generation, None, frame,
                                   "stale_target" if uia else "disabled", (), auto_grid)
            return Observation(observation_id, revision, generation, window, frame,
                               result.status if result else "unavailable" if uia else "disabled",
                               elements, auto_grid)
