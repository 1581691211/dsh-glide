"""Physical input classification and optional Win32 low-level input hooks."""

import ctypes
from ctypes import wintypes
import logging
from queue import SimpleQueue
import sys
from threading import Event, Lock, Thread, current_thread
from time import monotonic

from .executor import GLIDE_EXTRA_INFO
from .layered import _bind, _checked


LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
VK_ESCAPE = 0x1B
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_MOUSEMOVE = 0x0200
MOUSE_BUTTON_DOWN = frozenset({0x0201, 0x0204, 0x0207, 0x020B})
WM_QUIT = 0x0012


class PhysicalInputMonitor:
    """Classify input using monotonic seconds, independent of Windows APIs.

    Start/end execution delimit takeover detection. Double Esc is global.
    A takeover is emitted once per execution; the next start rearms it.
    """

    def __init__(self, on_takeover, on_stop, *, double_esc_ms=450,
                 grace_ms=250, displacement_px=48, takeover_enabled=True, clock=monotonic):
        self.on_takeover = on_takeover
        self.on_stop = on_stop
        self.double_esc_ms = double_esc_ms
        self.grace_ms = grace_ms
        self.displacement_px = displacement_px
        self.takeover_enabled = bool(takeover_enabled)
        self._clock = clock
        self._lock = Lock()
        self._started = None
        self._origin = None
        self._position = None
        self._esc_down = False
        self._last_esc = None

    def start_execution(self, position=None, *, now=None):
        with self._lock:
            self._started = self._clock() if now is None else now
            self._origin = self._position if position is None else position
            self._position = self._origin

    def end_execution(self):
        with self._lock:
            self._started = None

    def dispatch(self, reason):
        if reason == "double_esc":
            self.on_stop(reason)
        elif reason == "physical_takeover":
            self.on_takeover(reason)

    def keyboard_event(self, vk_code, down, *, flags=0, extra_info=0, now=None,
                       notify=True):
        if flags & LLKHF_INJECTED or extra_info == GLIDE_EXTRA_INFO:
            return None
        now = self._clock() if now is None else now
        reason = None
        with self._lock:
            if vk_code == VK_ESCAPE:
                if not down:
                    self._esc_down = False
                    return None
                if self._esc_down:
                    return None
                self._esc_down = True
                if self._last_esc is not None and 0 <= (now - self._last_esc) * 1000 <= self.double_esc_ms:
                    self._last_esc = None
                    self._started = None
                    reason = "double_esc"
                else:
                    self._last_esc = now
            if reason is None and self.takeover_enabled and down and self._started is not None:
                self._started = None
                reason = "physical_takeover"
        if notify:
            self.dispatch(reason)
        return reason

    def mouse_event(self, message, x, y, *, flags=0, extra_info=0, now=None,
                    notify=True):
        now = self._clock() if now is None else now
        position = (x, y)
        reason = None
        with self._lock:
            if flags & LLMHF_INJECTED or extra_info == GLIDE_EXTRA_INFO:
                # Synthetic movement can relocate the cursor. Shift the origin
                # by that relocation so only physical displacement contributes.
                if message == WM_MOUSEMOVE:
                    if self._origin is not None and self._position is not None:
                        self._origin = (self._origin[0] + x - self._position[0],
                                        self._origin[1] + y - self._position[1])
                    elif self._started is not None:
                        self._origin = position
                    self._position = position
                return None
            self._position = position
            if self.takeover_enabled and self._started is not None:
                if message in MOUSE_BUTTON_DOWN:
                    reason = "physical_takeover"
                elif message == WM_MOUSEMOVE:
                    if self._origin is None or (now - self._started) * 1000 < self.grace_ms:
                        self._origin = position
                    dx, dy = x - self._origin[0], y - self._origin[1]
                    if dx * dx + dy * dy >= self.displacement_px ** 2:
                        reason = "physical_takeover"
                if reason is not None:
                    self._started = None
        if notify:
            self.dispatch(reason)
        return reason


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class Win32InputHooks:
    """Listen without consuming input; dispatch takeover/stop off the hook thread.

    Call start/stop from the companion lifecycle thread. Notification handlers
    should revoke authority promptly and delegate any slow cleanup separately.
    """

    def __init__(self, monitor, *, enabled=True, headless=False):
        self.monitor = monitor
        self.enabled = enabled and not headless and sys.platform == "win32"
        self._lifecycle = Lock()
        self._thread = None
        self._worker = None
        self._ready = Event()
        self._error = None
        self._thread_id = None
        self._post = None

    @property
    def running(self):
        return (self._thread is not None and self._thread.is_alive() and
                self._thread_id is not None and self._ready.is_set() and self._error is None)

    def start(self):
        if not self.enabled:
            return False
        with self._lifecycle:
            if self.running:
                return True
            if self._thread is not None:
                self._thread.join()
                self._worker.join()
            self._ready.clear()
            self._error = None
            self._notifications = SimpleQueue()
            self._worker = Thread(target=self._dispatch, name="glide-input-notifications", daemon=True)
            self._thread = Thread(target=self._run, name="glide-input-hooks", daemon=True)
            self._worker.start()
            self._thread.start()
            self._ready.wait()
            if self._error is not None:
                self._thread.join()
                self._worker.join()
                raise self._error
            return True

    def stop(self):
        if not self.enabled:
            return
        with self._lifecycle:
            if self._thread is None:
                return
            thread_id = self._thread_id
            if thread_id is not None and self.running:
                if not self._post(thread_id, WM_QUIT, 0, 0) and self._thread_id is not None:
                    raise ctypes.WinError(ctypes.get_last_error())
            self._thread.join()
            if self._worker is not current_thread():
                self._worker.join()
            self._thread = self._worker = None

    def _dispatch(self):
        notifications = self._notifications
        while (reason := notifications.get()) is not None:
            if isinstance(reason, Exception):
                logging.error("Physical input classification failed", exc_info=reason)
                continue
            try:
                self.monitor.dispatch(reason)
            except Exception:
                logging.exception("Physical input notification failed")

    def _run(self):
        try:
            self._message_loop()
        except Exception as exc:
            self._error = exc
        finally:
            self._thread_id = None
            self._notifications.put(None)
            self._ready.set()

    def _message_loop(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, uint = wintypes.HANDLE, wintypes.UINT
        wparam, lparam = wintypes.WPARAM, wintypes.LPARAM
        hook_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wparam, lparam)
        set_hook = _bind(user, "SetWindowsHookExW", handle, ctypes.c_int, hook_proc, handle, wintypes.DWORD)
        unhook = _bind(user, "UnhookWindowsHookEx", wintypes.BOOL, handle)
        call_next = _bind(user, "CallNextHookEx", ctypes.c_ssize_t, handle, ctypes.c_int, wparam, lparam)
        peek = _bind(user, "PeekMessageW", wintypes.BOOL, ctypes.POINTER(wintypes.MSG),
                     wintypes.HWND, uint, uint, uint)
        get = _bind(user, "GetMessageW", ctypes.c_int, ctypes.POINTER(wintypes.MSG),
                    wintypes.HWND, uint, uint)
        self._post = _bind(user, "PostThreadMessageW", wintypes.BOOL, wintypes.DWORD, uint, wparam, lparam)
        module = _checked(_bind(kernel, "GetModuleHandleW", handle, wintypes.LPCWSTR)(None))

        @hook_proc
        def keyboard(code, message, data):
            try:
                if code == 0 and message in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                    event = ctypes.cast(data, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    reason = self.monitor.keyboard_event(event.vkCode, message in (WM_KEYDOWN, WM_SYSKEYDOWN),
                                                         flags=event.flags, extra_info=event.dwExtraInfo, notify=False)
                    if reason is not None:
                        self._notifications.put(reason)
            except Exception as exc:
                self._notifications.put(exc)
            return call_next(None, code, message, data)

        @hook_proc
        def mouse(code, message, data):
            try:
                if code == 0:
                    event = ctypes.cast(data, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    reason = self.monitor.mouse_event(message, event.pt.x, event.pt.y,
                                                      flags=event.flags, extra_info=event.dwExtraInfo, notify=False)
                    if reason is not None:
                        self._notifications.put(reason)
            except Exception as exc:
                self._notifications.put(exc)
            return call_next(None, code, message, data)

        message = wintypes.MSG()
        # Force creation of the thread message queue before advertising readiness.
        peek(ctypes.byref(message), None, 0, 0, 0)
        self._thread_id = _bind(kernel, "GetCurrentThreadId", wintypes.DWORD)()
        hooks = []
        try:
            hooks.append(_checked(set_hook(WH_KEYBOARD_LL, keyboard, module, 0)))
            hooks.append(_checked(set_hook(WH_MOUSE_LL, mouse, module, 0)))
            self._ready.set()
            while True:
                result = get(ctypes.byref(message), None, 0, 0)
                if result == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                if result == 0:
                    break
        finally:
            unhook_error = None
            for hook in reversed(hooks):
                if not unhook(hook):
                    unhook_error = ctypes.WinError(ctypes.get_last_error())
            if unhook_error is not None:
                raise unhook_error
