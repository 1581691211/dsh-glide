"""Win32 input injection, with tracked input ownership and a dry-run backend."""

import ctypes
from ctypes import wintypes
from collections import deque
from threading import Event, RLock
import time

from .capture import desktop_bounds, enable_dpi_awareness, integer
from .layered import _bind, _checked


GLIDE_EXTRA_INFO = 0x474C4944


def _cursor_pos():
    point = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
        return int(point.x), int(point.y)
    return None


def _clipboard_utf16(text):
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if "\0" in text:
        raise ValueError("clipboard text cannot contain NUL characters")
    return text.encode("utf-16-le") + b"\0\0"


def _write_clipboard_utf16(payload):
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    hwnd, handle = wintypes.HWND, wintypes.HANDLE
    create = _bind(user, "CreateWindowExW", hwnd, wintypes.DWORD, wintypes.LPCWSTR,
                   wintypes.LPCWSTR, wintypes.DWORD, *([ctypes.c_int] * 4),
                   hwnd, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
    destroy = _bind(user, "DestroyWindow", wintypes.BOOL, hwnd)
    open_clipboard = _bind(user, "OpenClipboard", wintypes.BOOL, hwnd)
    empty = _bind(user, "EmptyClipboard", wintypes.BOOL)
    set_data = _bind(user, "SetClipboardData", handle, wintypes.UINT, handle)
    close = _bind(user, "CloseClipboard", wintypes.BOOL)
    allocate = _bind(kernel, "GlobalAlloc", handle, wintypes.UINT, ctypes.c_size_t)
    lock = _bind(kernel, "GlobalLock", ctypes.c_void_p, handle)
    unlock = _bind(kernel, "GlobalUnlock", wintypes.BOOL, handle)
    free = _bind(kernel, "GlobalFree", handle, handle)

    # EmptyClipboard requires a non-NULL owner before SetClipboardData.
    # A message-only window supplies one without stealing focus.
    owner = _checked(create(0, "STATIC", None, 0, 0, 0, 0, 0, -3, None, None, None))
    memory = None
    try:
        memory = _checked(allocate(0x0002, len(payload)))  # GMEM_MOVEABLE
        pointer = _checked(lock(memory))
        try:
            ctypes.memmove(pointer, payload, len(payload))
        finally:
            ctypes.set_last_error(0)
            if not unlock(memory) and ctypes.get_last_error():
                raise ctypes.WinError(ctypes.get_last_error())

        # The clipboard may be held briefly by another application.
        for attempt in range(10):
            if open_clipboard(owner):
                break
            if attempt == 9:
                raise ctypes.WinError(ctypes.get_last_error())
            time.sleep(.02)
        try:
            _checked(empty())
            _checked(set_data(13, memory))  # CF_UNICODETEXT
            memory = None  # ownership transferred to Windows
        finally:
            _checked(close())
    finally:
        if memory:
            free(memory)
        destroy(owner)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("value",)
    _fields_ = [("type", wintypes.DWORD), ("value", INPUTUNION)]


BUTTONS = {"left": (0x0002, 0x0004, 0), "right": (0x0008, 0x0010, 0),
           "middle": (0x0020, 0x0040, 0), "x1": (0x0080, 0x0100, 1),
           "x2": (0x0080, 0x0100, 2)}
KEYS = {"backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
        "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12,
        "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
        "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23,
        "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27,
        "down": 0x28, "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E,
        "win": 0x5B, "windows": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
        "lshift": 0xA0, "rshift": 0xA1, "lctrl": 0xA2, "rctrl": 0xA3,
        "lalt": 0xA4, "ralt": 0xA5}
KEYS.update({chr(code).lower(): code for code in range(0x41, 0x5B)})
KEYS.update({str(i): 0x30 + i for i in range(10)})
KEYS.update({f"f{i}": 0x6F + i for i in range(1, 25)})
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
            0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5}


class InputGuard:
    """Track successfully pressed inputs in order and release them in reverse."""

    def __init__(self, send):
        self._send = send
        self._pressed = {}
        self._lock = RLock()

    @property
    def pressed(self):
        with self._lock:
            return tuple(self._pressed)

    def press(self, kind, value):
        with self._lock:
            key = (kind, value)
            if key in self._pressed:
                return False
            self._send(kind, value, True)
            self._pressed[key] = None
            return True

    def release(self, kind, value):
        with self._lock:
            key = (kind, value)
            if key in self._pressed:
                self._send(kind, value, False)
                del self._pressed[key]

    def release_all(self):
        with self._lock:
            first_error = None
            for kind, value in reversed(tuple(self._pressed)):
                try:
                    self.release(kind, value)
                except Exception as exc:
                    if first_error is None:
                        first_error = exc
            if first_error is not None:
                raise first_error


class InputStopped(RuntimeError):
    pass


class InputController:
    def __init__(self, dry_run=False):
        self.dry_run = dry_run
        self.events = deque(maxlen=4096)
        self._lock = RLock()
        self._stop = Event()
        self.guard = InputGuard(self._send_transition)
        self._send_input = None
        if not dry_run:
            enable_dpi_awareness()
            self._send_input = ctypes.WinDLL("user32", use_last_error=True).SendInput
            self._send_input.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
            self._send_input.restype = wintypes.UINT

    def _send(self, event):
        if self.dry_run:
            self.events.append(event)
            return
        if self._send_input(1, ctypes.byref(event), ctypes.sizeof(INPUT)) != 1:
            raise OSError(ctypes.get_last_error(), "SendInput failed (input may be blocked by UIPI)")

    def request_stop(self):
        self._stop.set()

    def reset_stop(self):
        self._stop.clear()

    def _check_stop(self):
        if self._stop.is_set():
            raise InputStopped("input stopped")

    def execute(self, method, arguments):
        with self._lock:
            self._check_stop()
            try:
                method(**arguments)
            except Exception:
                self.guard.release_all()
                raise

    def _mouse(self, flags, data=0, x=0, y=0):
        self._send(INPUT(type=0, mi=MOUSEINPUT(x, y, data, flags, 0, GLIDE_EXTRA_INFO)))

    def _send_transition(self, kind, value, down):
        if kind == "button":
            press, release, data = BUTTONS[value]
            self._mouse(press if down else release, data)
        else:
            flags = 0 if down else 0x0002
            if kind == "unicode":
                vk, scan, flags = 0, value, flags | 0x0004
            else:
                vk, scan = value, 0
                if value in EXTENDED:
                    flags |= 0x0001
            self._send(INPUT(type=1, ki=KEYBDINPUT(vk, scan, flags, 0, GLIDE_EXTRA_INFO)))

    @staticmethod
    def _button(button):
        if not isinstance(button, str) or button.lower() not in BUTTONS:
            raise ValueError("unknown mouse button")
        return button.lower()

    @staticmethod
    def _key(key):
        if not isinstance(key, str) or key.lower() not in KEYS:
            raise ValueError(f"unknown key: {key}")
        return KEYS[key.lower()]

    def move(self, x, y):
        x, y = integer(x, "x"), integer(y, "y")
        with self._lock:
            if self.dry_run:
                self.events.append(("move", x, y))
                return
            left, top, width, height = desktop_bounds()
            if not (left <= x < left + width and top <= y < top + height):
                raise ValueError("point is outside the virtual desktop")
            # Map the requested pixel to the middle of its normalized cell.
            dx = min(65535, ((2 * (x - left) + 1) * 65536) // (2 * width))
            dy = min(65535, ((2 * (y - top) + 1) * 65536) // (2 * height))
            self._mouse(0x0001 | 0x4000 | 0x8000, x=dx, y=dy)

    def _move_if_requested(self, x, y):
        if x is not None or y is not None:
            self.move(x, y)

    def down(self, button="left", x=None, y=None):
        button = self._button(button)
        with self._lock:
            self._move_if_requested(x, y)
            self.guard.press("button", button)

    def up(self, button="left", x=None, y=None):
        button = self._button(button)
        with self._lock:
            self._move_if_requested(x, y)
            self.guard.release("button", button)

    def _click_in_place(self, button):
        if self.guard.press("button", button):
            self.guard.release("button", button)

    def _restore_cursor(self, saved, target=None, settle_s=0.025):
        if saved is None or self.dry_run or self._stop.is_set():
            return
        if settle_s > 0 and self._stop.wait(settle_s):
            return
        if target is not None:
            current = _cursor_pos()
            if current is not None:
                dx, dy = current[0] - target[0], current[1] - target[1]
                # If the user physically moved their mouse during the settle window,
                # never yank their pointer back to the old saved position.
                if dx * dx + dy * dy > 16 * 16:
                    return
        try:
            self.move(*saved)
        except Exception:
            pass

    def click(self, button="left", x=None, y=None):
        button = self._button(button)
        with self._lock:
            saved = _cursor_pos() if (not self.dry_run and (x is not None or y is not None)) else None
            target = (int(x), int(y)) if (x is not None and y is not None) else None
            try:
                self._move_if_requested(x, y)
                self._click_in_place(button)
            finally:
                self._restore_cursor(saved, target=target)

    def double_click(self, button="left", x=None, y=None):
        button = self._button(button)
        with self._lock:
            saved = _cursor_pos() if (not self.dry_run and (x is not None or y is not None)) else None
            target = (int(x), int(y)) if (x is not None and y is not None) else None
            try:
                self._move_if_requested(x, y)
                self._click_in_place(button)
                self._click_in_place(button)
            finally:
                self._restore_cursor(saved, target=target)

    def scroll(self, amount, horizontal=False, x=None, y=None):
        amount = integer(amount, "amount")
        if type(horizontal) is not bool or not -(2**31) <= amount * 120 < 2**31:
            raise ValueError("invalid scroll parameters")
        with self._lock:
            saved = _cursor_pos() if (not self.dry_run and (x is not None or y is not None)) else None
            target = (int(x), int(y)) if (x is not None and y is not None) else None
            try:
                self._move_if_requested(x, y)
                self._mouse(0x1000 if horizontal else 0x0800, amount * 120 & 0xFFFFFFFF)
            finally:
                self._restore_cursor(saved, target=target, settle_s=0.015)

    def type_text(self, text):
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        units = text.encode("utf-16-le")
        with self._lock:
            for offset in range(0, len(units), 2):
                self._check_stop()
                code = int.from_bytes(units[offset:offset + 2], "little")
                if self.guard.press("unicode", code):
                    self.guard.release("unicode", code)

    def hotkey(self, keys):
        if not isinstance(keys, (list, tuple)) or not keys:
            raise ValueError("keys must be a nonempty list")
        codes = [self._key(key) for key in keys]
        with self._lock:
            pressed = []
            try:
                for code in codes:
                    self._check_stop()
                    if self.guard.press("key", code):
                        pressed.append(code)
            finally:
                for code in reversed(pressed):
                    self.guard.release("key", code)

    def paste_text(self, text):
        payload = _clipboard_utf16(text)
        with self._lock:
            self._check_stop()
            if self.dry_run:
                self.events.append(("paste_text", text))
                return
            _write_clipboard_utf16(payload)
            self.hotkey(["ctrl", "v"])

    def selection(self, operation):
        if not isinstance(operation, str) or operation not in ("copy", "cut", "paste"):
            raise ValueError("operation must be copy, cut or paste")
        self.hotkey(["ctrl", {"copy": "c", "cut": "x", "paste": "v"}[operation]])

    def release_all(self):
        with self._lock:
            self.guard.release_all()
