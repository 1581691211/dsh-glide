"""Win32 per-pixel-alpha windows, dispatched on the Tk owning thread."""

import ctypes
from ctypes import wintypes
import sys


WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SWP_NOACTIVATE = 0x0010
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
HWND_TOPMOST = ctypes.c_void_p(-1)


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG),
                ("height", wintypes.LONG), ("planes", wintypes.WORD),
                ("bits", wintypes.WORD), ("compression", wintypes.DWORD),
                ("image_size", wintypes.DWORD), ("x_pixels", wintypes.LONG),
                ("y_pixels", wintypes.LONG), ("colors", wintypes.DWORD),
                ("important_colors", wintypes.DWORD)]


class _BlendFunction(ctypes.Structure):
    _fields_ = [("operation", ctypes.c_ubyte), ("flags", ctypes.c_ubyte),
                ("constant_alpha", ctypes.c_ubyte), ("alpha_format", ctypes.c_ubyte)]


class _Size(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class _InputMessageSource(ctypes.Structure):
    _fields_ = [("device_type", ctypes.c_int), ("origin_id", ctypes.c_int)]


def _bind(dll, name, result, *args):
    function = getattr(dll, name)
    function.argtypes = args
    function.restype = result
    return function


def _checked(result):
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


def _premultiplied_bgra(image):
    # Win32 AC_SRC_ALPHA expects premultiplication, including zero RGB at alpha 0.
    return image.convert("RGBa").tobytes("raw", "BGRa")


class LayeredDesktop:
    """Own the registered window class and the Win32 drawing functions."""

    def __init__(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        hwnd, handle, uint = wintypes.HWND, wintypes.HANDLE, wintypes.UINT
        point = ctypes.POINTER(wintypes.POINT)
        self._windows = {}
        self._instance = _bind(kernel, "GetModuleHandleW", handle, wintypes.LPCWSTR)(None)
        self._class_name = f"DSHGlideLayered_{id(self):x}"
        self._default = _bind(user, "DefWindowProcW", ctypes.c_ssize_t, hwnd, uint,
                              wintypes.WPARAM, wintypes.LPARAM)
        wndproc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, hwnd, uint, wintypes.WPARAM, wintypes.LPARAM)
        self._wndproc = wndproc(self._dispatch)

        class WindowClass(ctypes.Structure):
            _fields_ = [("style", uint), ("procedure", wndproc), ("class_extra", ctypes.c_int),
                        ("window_extra", ctypes.c_int), ("instance", handle), ("icon", handle),
                        ("cursor", handle), ("background", handle), ("menu", wintypes.LPCWSTR),
                        ("name", wintypes.LPCWSTR)]

        self._load_cursor = _bind(user, "LoadCursorW", handle, handle, ctypes.c_void_p)
        self._arrow = self._load_cursor(None, 32512)
        self._hand = self._load_cursor(None, 32649)
        self._set_cursor = _bind(user, "SetCursor", handle, handle)
        window_class = WindowClass(0, self._wndproc, 0, 0, self._instance, None,
                                   self._arrow, None, None, self._class_name)
        _checked(_bind(user, "RegisterClassW", wintypes.ATOM,
                       ctypes.POINTER(WindowClass))(ctypes.byref(window_class)))
        self._unregister = _bind(user, "UnregisterClassW", wintypes.BOOL, wintypes.LPCWSTR, handle)
        self._create = _bind(user, "CreateWindowExW", hwnd, wintypes.DWORD, wintypes.LPCWSTR,
                             wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, hwnd, handle, handle, ctypes.c_void_p)
        self._destroy = _bind(user, "DestroyWindow", wintypes.BOOL, hwnd)
        self._show = _bind(user, "ShowWindow", wintypes.BOOL, hwnd, ctypes.c_int)
        self._position = _bind(user, "SetWindowPos", wintypes.BOOL, hwnd, hwnd,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, uint)
        self._get_cursor_pos = _bind(user, "GetCursorPos", wintypes.BOOL, point)
        self._get_input_source = _bind(user, "GetCurrentInputMessageSource", wintypes.BOOL,
                                       ctypes.POINTER(_InputMessageSource))
        self._get_foreground = _bind(user, "GetForegroundWindow", hwnd)
        self._set_foreground = _bind(user, "SetForegroundWindow", wintypes.BOOL, hwnd)
        self._capture = _bind(user, "SetCapture", hwnd, hwnd)
        self._release_capture = _bind(user, "ReleaseCapture", wintypes.BOOL)
        self._get_dc = _bind(user, "GetDC", handle, hwnd)
        self._release_dc = _bind(user, "ReleaseDC", ctypes.c_int, hwnd, handle)
        self._create_dc = _bind(gdi, "CreateCompatibleDC", handle, handle)
        self._delete_dc = _bind(gdi, "DeleteDC", wintypes.BOOL, handle)
        self._create_dib = _bind(gdi, "CreateDIBSection", handle, handle,
                                 ctypes.POINTER(_BitmapInfoHeader), uint,
                                 ctypes.POINTER(ctypes.c_void_p), handle, wintypes.DWORD)
        self._select = _bind(gdi, "SelectObject", handle, handle, handle)
        self._delete_object = _bind(gdi, "DeleteObject", wintypes.BOOL, handle)
        self._update = _bind(user, "UpdateLayeredWindow", wintypes.BOOL, hwnd, handle, point,
                             ctypes.POINTER(_Size), handle, point, wintypes.COLORREF,
                             ctypes.POINTER(_BlendFunction), wintypes.DWORD)
        try:
            self._set_display_affinity = _bind(user, "SetWindowDisplayAffinity", wintypes.BOOL, hwnd, wintypes.DWORD)
        except AttributeError:
            self._set_display_affinity = None

    def _dispatch(self, hwnd, message, wparam, lparam):
        window = self._windows.get(hwnd)
        if window is not None:
            try:
                result = window.message(message, wparam, lparam)
                if result is not None:
                    return result
            except Exception as exc:
                print(f"Overlay window error: {exc}", file=sys.stderr, flush=True)
        return self._default(hwnd, message, wparam, lparam)

    def cursor_position(self):
        point = wintypes.POINT()
        if self._get_cursor_pos(ctypes.byref(point)):
            return point.x, point.y
        return None

    def local_input(self):
        source = _InputMessageSource()
        # IMO_HARDWARE, with a known device. Reject normal SendInput and
        # window messages whose input source is unavailable.
        return (bool(self._get_input_source(ctypes.byref(source))) and
                source.origin_id == 1 and source.device_type != 0)

    def present(self, hwnd, image, x, y):
        """Upload a top-down, premultiplied BGRA DIB with per-pixel alpha."""
        width, height = image.size
        info = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32)
        bits = ctypes.c_void_p()
        screen = _checked(self._get_dc(None))
        memory = bitmap = previous = None
        try:
            memory = _checked(self._create_dc(screen))
            bitmap = _checked(self._create_dib(memory, ctypes.byref(info), 0, ctypes.byref(bits), None, 0))
            previous = _checked(self._select(memory, bitmap))
            pixels = _premultiplied_bgra(image)
            ctypes.memmove(bits, pixels, len(pixels))
            destination, source = wintypes.POINT(x, y), wintypes.POINT(0, 0)
            size, blend = _Size(width, height), _BlendFunction(0, 0, 255, 1)
            _checked(self._update(hwnd, screen, ctypes.byref(destination), ctypes.byref(size), memory,
                                  ctypes.byref(source), 0, ctypes.byref(blend), 2))
        finally:
            if previous:
                self._select(memory, previous)
            if bitmap:
                self._delete_object(bitmap)
            if memory:
                self._delete_dc(memory)
            self._release_dc(None, screen)

    def close(self):
        for window in list(self._windows.values()):
            window.destroy()
        _checked(self._unregister(self._class_name, self._instance))


class LayeredWindow:
    """A small native popup. Only its owner may present or destroy it."""

    def __init__(self, desktop, click_through=False, on_click=None, on_key=None,
                 require_local_input=False, exclude_from_capture=False):
        self.desktop = desktop
        self.on_click, self.on_key = on_click, on_key
        self.require_local_input = require_local_input
        self.hit_rects = {}
        self.x = self.y = 0
        self.visible = False
        self._pressed = None
        self._previous_foreground = None
        style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
        if click_through:
            style |= WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
        self.hwnd = _checked(desktop._create(style, desktop._class_name, "DSH Glide", 0x80000000,
                                             0, 0, 1, 1, None, None, desktop._instance, None))
        desktop._windows[self.hwnd] = self
        if exclude_from_capture and getattr(desktop, "_set_display_affinity", None) is not None:
            try:
                # WDA_EXCLUDEFROMCAPTURE (0x11) keeps the border visible to the user
                # while keeping BitBlt / WGC screenshots clean on Windows 10 2004+.
                desktop._set_display_affinity(self.hwnd, 0x00000011)
            except Exception:
                pass

    def present(self, image, x, y, hit_rects=None):
        self.x, self.y = x, y
        self.hit_rects = hit_rects or {}
        self.desktop.present(self.hwnd, image, x, y)
        if not self.visible:
            self.visible = True
            self.desktop._show(self.hwnd, 4)  # SW_SHOWNOACTIVATE
            self.raise_top()

    def move(self, x, y, topmost=False):
        self.x, self.y = x, y
        if topmost:
            _checked(self.desktop._position(self.hwnd, HWND_TOPMOST, x, y, 0, 0,
                                            SWP_NOSIZE | SWP_NOACTIVATE))
        else:
            _checked(self.desktop._position(self.hwnd, None, x, y, 0, 0,
                                            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE))

    def raise_top(self):
        _checked(self.desktop._position(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                        SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE))

    def hit(self, x, y):
        for name, (x0, y0, x1, y1) in self.hit_rects.items():
            if x0 <= x < x1 and y0 <= y < y1:
                return name
        return None

    def hover(self):
        position = self.desktop.cursor_position()
        if self.visible and position:
            return self.hit(position[0] - self.x, position[1] - self.y)
        return None

    def restore_focus(self):
        previous, self._previous_foreground = self._previous_foreground, None
        if previous and self.desktop._get_foreground() == self.hwnd:
            self.desktop._set_foreground(previous)

    def hide(self):
        self.restore_focus()
        if self.visible:
            self.visible = False
            self._pressed = None
            self.desktop._show(self.hwnd, 0)

    def destroy(self):
        self.hide()
        _checked(self.desktop._destroy(self.hwnd))
        self.desktop._windows.pop(self.hwnd, None)

    def message(self, message, wparam, lparam):
        if not self.on_click:
            return None
        if message == 0x0021:  # WM_MOUSEACTIVATE
            # Buttons act without focusing the overlay. Clicking the card body
            # gives it keyboard focus for Enter/Escape; remember the prior app.
            if self.hover():
                return 3  # MA_NOACTIVATE
            previous = self.desktop._get_foreground()
            if previous != self.hwnd:
                self._previous_foreground = previous
            return 1  # MA_ACTIVATE
        if message == 0x0020:  # WM_SETCURSOR
            self.desktop._set_cursor(self.desktop._hand if self.hover() else self.desktop._arrow)
            return 1
        if message in (0x0201, 0x0202):  # WM_LBUTTONDOWN / WM_LBUTTONUP
            if self.require_local_input and not self.desktop.local_input():
                if self._pressed is not None:
                    self._pressed = None
                    self.desktop._release_capture()
                return 0
            x, y = ctypes.c_short(lparam & 0xffff).value, ctypes.c_short((lparam >> 16) & 0xffff).value
            hit = self.hit(x, y)
            if message == 0x0201 and hit:
                self._pressed = hit
                self.desktop._capture(self.hwnd)
            elif message == 0x0202:
                pressed, self._pressed = self._pressed, None
                if pressed:
                    self.desktop._release_capture()
                    if pressed == hit:
                        self.restore_focus()
                        self.on_click(hit)
            return 0
        if message == 0x0215:  # WM_CAPTURECHANGED
            self._pressed = None
        if message == 0x0101 and wparam in (0x0D, 0x1B) and self.on_key:  # WM_KEYUP
            if self.require_local_input and not self.desktop.local_input():
                return 0
            self.restore_focus()
            self.on_key("enter" if wparam == 0x0D else "escape")
            return 0
        return None
