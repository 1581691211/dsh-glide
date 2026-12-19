"""Bounded, window-scoped Windows UI Automation on a dedicated MTA thread."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace
import queue
import sys
import threading
import time
import uuid

from .observation import (get_foreground_window, get_window_identity, is_glide_overlay,
                          _intersection, _physical_coordinates)


@dataclass(frozen=True)
class ElementSnapshot:
    role: str
    name: str
    rect_px: tuple[int, int, int, int]
    enabled: bool
    patterns: tuple[str, ...]
    automation_id: str
    runtime_id: tuple[int, ...]
    is_password: bool
    id: str = ""

    def to_dict(self):
        return {"id": self.id, "role": self.role, "name": self.name,
                "rect_px": list(self.rect_px), "enabled": self.enabled,
                "patterns": list(self.patterns), "automation_id": self.automation_id,
                "runtime_id": list(self.runtime_id), "is_password": self.is_password}


@dataclass(frozen=True)
class UIAResult:
    status: str
    elements: tuple[ElementSnapshot, ...] = ()
    fallback_point: tuple[int, int] | None = None


class _Request:
    def __init__(self, operation, timeout):
        self.operation = operation
        self.deadline = time.monotonic() + timeout
        self.done = threading.Event()
        self.result = None


class _StaleTarget(Exception):
    pass


class _Expired(Exception):
    pass


class _Cancelled(Exception):
    pass


_SELECTOR_FIELDS = {"id", "role", "name", "automation_id", "runtime_id"}
_INTERACTIVE_ROLES = {"button", "checkbox", "combobox", "edit", "hyperlink", "listitem",
                      "menuitem", "radiobutton", "slider", "spinner", "tabitem", "treeitem",
                      "splitbutton", "scrollbar", "thumb", "dataitem"}


class UIAWorker:
    """Single-flight COM worker. A timed-out provider disables this instance.

    An injected backend implements open/close, iter_elements(window), snapshot(handle),
    refresh(handle), and perform(handle, action, pattern, value, guard). Handles never
    leave the worker thread. The guard must run immediately before an action's side effect.
    """

    def __init__(self, backend=None, *, timeout=1.5, element_limit=80,
                 identity=get_window_identity, foreground=get_foreground_window):
        if timeout <= 0 or element_limit < 1:
            raise ValueError("timeout and element limit must be positive")
        self.timeout, self.element_limit = timeout, element_limit
        self._backend = backend if backend is not None else _WindowsBackend()
        self._identity, self._foreground = identity, foreground
        self._lock = threading.Lock()
        self._requests = queue.Queue(maxsize=1)
        self._state = "starting"
        self._pending = None
        self._registry = None
        self._sequence = 0
        self._thread = threading.Thread(target=self._run, name="Glide UIA MTA", daemon=True)
        self._thread.start()

    @property
    def status(self):
        with self._lock:
            return self._state

    def _run(self):
        try:
            try:
                self._backend.open()
            except Exception:
                with self._lock:
                    if self._state == "starting":
                        self._state = "unavailable"
                    if self._pending:
                        self._pending.result = UIAResult(self._state)
                        self._pending.done.set()
                        self._pending = None
                return
            with self._lock:
                if self._state == "starting":
                    self._state = "ok"
                else:
                    return
            while True:
                request = self._requests.get()
                if request is None:
                    return
                try:
                    self._guard(request)
                    result = request.operation(request)
                except _StaleTarget:
                    result = UIAResult("stale_target")
                except _Expired:
                    result = UIAResult("degraded")
                except _Cancelled:
                    result = UIAResult("stopped")
                except Exception:
                    # A provider failure may have happened after a side effect. Do not retry.
                    result = UIAResult("degraded")
                with self._lock:
                    if self._state != "ok" or time.monotonic() >= request.deadline:
                        if self._state == "ok":
                            self._state = "degraded"
                        self._registry = None
                        result = UIAResult(self._state)
                    request.result = result
                    request.done.set()
                    self._pending = None
                    if self._state != "ok":
                        return
        finally:
            try:
                self._backend.close()
            except Exception:
                pass

    def _submit(self, operation):
        request = _Request(operation, self.timeout)
        with self._lock:
            if self._state not in ("starting", "ok") or self._pending is not None:
                request.result = UIAResult("busy" if self._state in ("starting", "ok") else self._state)
                request.done.set()
            else:
                self._pending = request
                self._requests.put_nowait(request)
        return request

    def finish(self, request):
        request.done.wait(max(0, request.deadline - time.monotonic()))
        with self._lock:
            if request.done.is_set():
                return request.result
            if self._state in ("starting", "ok"):
                self._state = "degraded"
            self._registry = None
            return UIAResult(self._state)

    def close(self):
        with self._lock:
            if self._state == "closed":
                return
            self._state = "closed"
            self._registry = None
            if self._pending is not None:
                self._pending.result = UIAResult("closed")
                self._pending.done.set()
            elif self._thread.is_alive():
                self._requests.put_nowait(None)
        # An unresponsive provider must never make shutdown unbounded.
        self._thread.join(timeout=min(self.timeout, .1))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _guard(self, request, window=None, foreground=None):
        with self._lock:
            if self._state != "ok" or time.monotonic() >= request.deadline:
                raise _Expired
        if window is not None and (self._identity(window.hwnd) != window or
                                   self._foreground() != foreground):
            raise _StaleTarget
        if time.monotonic() >= request.deadline:
            raise _Expired

    @staticmethod
    def _snapshot(fields, region):
        rect = tuple(fields["rect_px"])
        if fields.get("offscreen") or min(rect[2:]) <= 0 or min(_intersection(rect, region)[2:]) <= 0:
            return None
        if is_glide_overlay(fields.get("hwnd")):
            return None
        patterns = tuple(fields.get("patterns", ()))
        role = fields["role"]
        if not (patterns or fields.get("focusable") or role in _INTERACTIVE_ROLES):
            return None
        password = bool(fields.get("is_password", False))
        # Allowlist metadata. Value/Text are never requested, cached or exported.
        return ElementSnapshot(role, "" if password else fields.get("name", ""), rect,
                               bool(fields["enabled"]), patterns, fields.get("automation_id", ""),
                               tuple(fields.get("runtime_id", ())), password)

    def _scan(self, request, window, foreground, region):
        iterator = iter(self._backend.iter_elements(window))
        try:
            for index, handle in enumerate(iterator):
                self._guard(request, window, foreground)
                if index >= 512:
                    raise _Expired  # Refuse incomplete selector resolution.
                fields = self._backend.snapshot(handle)
                element = self._snapshot(fields, region)
                if element is not None:
                    yield handle, element
        finally:
            close = getattr(iterator, "close", None)
            if close:
                close()

    def begin_observe(self, window, *, element_limit=None, observation_id=None, region=None):
        limit = self.element_limit if element_limit is None else min(element_limit, self.element_limit)
        if limit < 1:
            raise ValueError("element_limit must be positive")
        with self._lock:
            self._sequence += 1
            observation_id = observation_id or f"uia{self._sequence}"

        def collect(request):
            with self._lock:
                self._registry = None
            if window is None or is_glide_overlay(window.hwnd):
                return UIAResult("unavailable")
            foreground = self._foreground()
            self._guard(request, window, foreground)
            elements = []
            scan = self._scan(request, window, foreground, region or window.bounds_px)
            try:
                for _, element in scan:
                    elements.append(replace(element, id=f"{observation_id}:e{len(elements):02d}"))
                    if len(elements) == limit:
                        break
            finally:
                scan.close()
            self._guard(request, window, foreground)
            with self._lock:
                if self._state == "ok" and time.monotonic() < request.deadline:
                    self._registry = (observation_id, window, foreground, tuple(elements))
            return UIAResult("ok", tuple(elements))

        return self._submit(collect)

    def observe(self, window, **options):
        return self.finish(self.begin_observe(window, **options))

    def invalidate(self, observation_id):
        with self._lock:
            if self._registry is not None and self._registry[0] == observation_id:
                self._registry = None

    @staticmethod
    def _matches(element, selector):
        return all(getattr(element, field) == value for field, value in selector.items())

    def window_is_current(self, window, point=None):
        if self._identity(window.hwnd) != window or self._foreground() != window:
            return False
        if point is None or not isinstance(self._backend, _WindowsBackend):
            return True
        # A provider's clickable point can be covered by another top-level window.
        # Check the actual Win32 hit target before falling back to physical input.
        from .layered import _bind
        user = ctypes.WinDLL("user32")
        hit_test = _bind(user, "WindowFromPoint", wintypes.HWND, wintypes.POINT)
        get_root = _bind(user, "GetAncestor", wintypes.HWND, wintypes.HWND, wintypes.UINT)
        with _physical_coordinates():
            hwnd = hit_test(wintypes.POINT(*point))
            return bool(hwnd and get_root(hwnd, 2) == window.hwnd)  # GA_ROOT

    def _action(self, action, window, selector, value=None, *, expected_observation=None,
                expected_element=None, cancel=None, simulate=False):
        if isinstance(selector, str):
            selector = {"id": selector}
        elif isinstance(selector, ElementSnapshot):
            selector = {"id": selector.id}
        else:
            selector = dict(selector)
        if not selector or not selector.keys() <= _SELECTOR_FIELDS:
            raise ValueError("selector requires supported identity fields")
        if "runtime_id" in selector:
            selector["runtime_id"] = tuple(selector["runtime_id"])

        def perform(request):
            with self._lock:
                registry = self._registry
            if (registry is None or registry[1] != window or
                    expected_observation is not None and registry[0] != expected_observation):
                raise _StaleTarget
            _, _, foreground, elements = registry

            def guard():
                if cancel is not None and cancel.is_set():
                    raise _Cancelled
                self._guard(request, window, foreground)
                if cancel is not None and cancel.is_set():
                    raise _Cancelled

            guard()
            previous = [element for element in elements if self._matches(element, selector)]
            if len(previous) > 1:
                return UIAResult("ambiguous_target")
            if not previous:
                raise _StaleTarget
            expected = previous[0]
            if expected_element is not None and expected != expected_element:
                raise _StaleTarget
            # IDs are observation-local. Resolve against fresh runtime IDs, and check
            # semantic selectors against the whole bounded window to detect duplicates.
            current_selector = {key: val for key, val in selector.items() if key != "id"}
            if "id" in selector:
                if not expected.runtime_id:
                    raise _StaleTarget
                current_selector["runtime_id"] = expected.runtime_id
            matches = []
            for handle, item in self._scan(request, window, foreground, window.bounds_px):
                if self._matches(item, current_selector):
                    matches.append((handle, item))
                    if len(matches) > 1:
                        return UIAResult("ambiguous_target")
            if not matches:
                raise _StaleTarget
            handle, _ = matches[0]
            current = self._snapshot(self._backend.refresh(handle), window.bounds_px)
            if (current is None or not current.enabled or not expected.runtime_id or
                    replace(current, id=expected.id) != expected):
                raise _StaleTarget
            guard()
            if action == "resolve":
                return UIAResult("ok", (expected,))
            pattern = None
            if action == "invoke":
                pattern = next((p for p in ("invoke", "toggle", "selection_item", "expand_collapse")
                                if p in current.patterns), None)
            elif action == "set_value":
                if "value" not in current.patterns:
                    return UIAResult("unsupported_pattern")
                pattern = "value"
            if simulate:
                return UIAResult("ok")
            # Native backend checks the guard again after acquiring a pattern/clickable point.
            return self._backend.perform(handle, action, pattern, value, guard)

        return self.finish(self._submit(perform))

    def resolve(self, window, selector, **options):
        return self._action("resolve", window, selector, **options)

    def focus(self, window, selector, **options):
        return self._action("focus", window, selector, **options)

    def invoke(self, window, selector, **options):
        return self._action("invoke", window, selector, **options)

    def set_value(self, window, selector, value, **options):
        if not isinstance(value, str):
            raise ValueError("value must be a string")
        return self._action("set_value", window, selector, value, **options)


# COM ABI from UIAutomationCore.dll's embedded type library. Only the explicit
# IUnknown interfaces used here are bound, so no generated bindings are required.
_PTR = ctypes.c_void_p
_INT = ctypes.c_int
_BOOL = wintypes.BOOL


class _GUID(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    def __init__(self, value):
        super().__init__((ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le))


class _VariantData(ctypes.Union):
    _fields_ = [("boolean", ctypes.c_short), ("array", _PTR), ("record", _PTR * 2)]


class _Variant(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("data", _VariantData)]


class _ComPtr:
    def __init__(self, pointer):
        self.pointer = pointer

    def _method(self, slot, result, types):
        table = ctypes.cast(self.pointer, ctypes.POINTER(ctypes.POINTER(_PTR))).contents
        return ctypes.WINFUNCTYPE(result, _PTR, *types)(table[slot])

    def call(self, slot, types=(), *args):
        hr = self._method(slot, ctypes.c_long, types)(self.pointer, *args)
        if hr < 0:
            raise OSError(f"UIA HRESULT 0x{hr & 0xffffffff:08x}")

    def out(self, slot, result_type, types=(), *args):
        result = result_type()
        self.call(slot, (*types, ctypes.POINTER(result_type)), *args, ctypes.byref(result))
        return result

    def interface(self, slot, types=(), *args):
        pointer = self.out(slot, _PTR, types, *args)
        return _ComPtr(pointer) if pointer.value else None

    def close(self):
        if self.pointer.value:
            self._method(2, ctypes.c_ulong, ())(self.pointer)
            self.pointer = _PTR()

    def __del__(self):
        self.close()


_PATTERNS = {
    "invoke": (10000, 30031, "FB377FBE-8EA6-46D5-9C73-6499642D3059"),
    "value": (10002, 30043, "A94CD8B1-0844-4CD6-9D2D-640537AB39E9"),
    "expand_collapse": (10005, 30028, "619BE086-1F4E-4EE4-BAFA-210128738730"),
    "selection_item": (10010, 30036, "A8EFA66A-0FDA-421A-9194-38021F3578EA"),
    "toggle": (10015, 30041, "94CF8058-9B8D-4AB9-8BFD-4CD0A33C8C70"),
}
_ROLES = dict(enumerate(("button", "calendar", "checkbox", "combobox", "edit", "hyperlink",
                        "image", "listitem", "list", "menu", "menubar", "menuitem", "progressbar",
                        "radiobutton", "scrollbar", "slider", "spinner", "statusbar", "tab", "tabitem",
                        "text", "toolbar", "tooltip", "tree", "treeitem", "custom", "group", "thumb",
                        "datagrid", "dataitem", "document", "splitbutton", "window", "pane", "header",
                        "headeritem", "table", "titlebar", "separator"), 50000))


class _WindowsBackend:
    def __init__(self):
        self.initialized = False
        self.automation = self.cache = self.walker = None

    def open(self):
        if sys.platform != "win32":
            raise OSError("UI Automation requires Windows")
        from .layered import _bind
        self.ole = ctypes.WinDLL("ole32")
        hr = _bind(self.ole, "CoInitializeEx", ctypes.c_long, _PTR, wintypes.DWORD)(None, 0)
        if hr < 0:
            raise OSError("CoInitializeEx failed")
        self.initialized = True
        self.oleaut = ctypes.WinDLL("oleaut32")
        self.free_string = _bind(self.oleaut, "SysFreeString", None, _PTR)
        self.alloc_string = _bind(self.oleaut, "SysAllocStringLen", _PTR, wintypes.LPCWSTR, wintypes.UINT)
        self.string_len = _bind(self.oleaut, "SysStringLen", wintypes.UINT, _PTR)
        self.clear_variant = _bind(self.oleaut, "VariantClear", ctypes.c_long, ctypes.POINTER(_Variant))
        self.array_bound = [_bind(self.oleaut, name, ctypes.c_long, _PTR, wintypes.UINT,
                                  ctypes.POINTER(ctypes.c_long)) for name in ("SafeArrayGetLBound", "SafeArrayGetUBound")]
        self.array_item = _bind(self.oleaut, "SafeArrayGetElement", ctypes.c_long, _PTR,
                                ctypes.POINTER(ctypes.c_long), _PTR)
        create = _bind(self.ole, "CoCreateInstance", ctypes.c_long, ctypes.POINTER(_GUID), _PTR,
                       wintypes.DWORD, ctypes.POINTER(_GUID), ctypes.POINTER(_PTR))
        pointer = _PTR()
        hr = create(ctypes.byref(_GUID("FF48DBA4-60EF-4201-AA87-54103EEF594E")), None, 1,
                    ctypes.byref(_GUID("30CBE57D-D9D0-452A-AB13-7AC5AC4825EE")), ctypes.byref(pointer))
        if hr < 0 or not pointer.value:
            raise OSError("CUIAutomation unavailable")
        self.automation = _ComPtr(pointer)
        self.cache = self.automation.interface(20)  # CreateCacheRequest
        self.walker = self.automation.interface(14)  # ControlViewWalker
        self.cache.call(7, (_INT,), 1)  # TreeScope_Element
        # RuntimeId, bounds, role, name, focusable, enabled, AutomationId, password,
        # native HWND, offscreen, pattern availability. No Value or Text properties.
        for property_id in (30000, 30001, 30003, 30005, 30009, 30010, 30011, 30019, 30020, 30022,
                            *(info[1] for info in _PATTERNS.values())):
            self.cache.call(3, (_INT,), property_id)

    def close(self):
        for name in ("walker", "cache", "automation"):
            interface = getattr(self, name)
            if interface is not None:
                interface.close()
                setattr(self, name, None)
        if self.initialized:
            self.ole.CoUninitialize()
            self.initialized = False

    def iter_elements(self, window):
        root = self.automation.interface(10, (_PTR, _PTR), window.hwnd, self.cache.pointer)
        if root is None:
            return
        # Depth-first control-view traversal, with a hard visit limit in the worker.
        # Only children of this HWND are visited, so no desktop-wide tree is built.
        ancestors = [root]
        node = self.walker.interface(10, (_PTR, _PTR), root.pointer, self.cache.pointer)
        while node is not None:
            yield node
            child = self.walker.interface(10, (_PTR, _PTR), node.pointer, self.cache.pointer)
            if child is not None:
                ancestors.append(node)
                node = child
                continue
            while node is not root:
                sibling = self.walker.interface(12, (_PTR, _PTR), node.pointer, self.cache.pointer)
                if sibling is not None:
                    node = sibling
                    break
                node = ancestors.pop()
            else:
                return

    def _string(self, element, slot):
        value = element.out(slot, _PTR)
        try:
            return ctypes.wstring_at(value, self.string_len(value)) if value.value else ""
        finally:
            self.free_string(value)

    def _cached_variant(self, element, property_id):
        return element.out(12, _Variant, (_INT,), property_id)

    def _runtime_id(self, element):
        value = self._cached_variant(element, 30000)
        try:
            if value.vt != 0x2003 or not value.data.array:  # VT_ARRAY | VT_I4
                return ()
            bounds = [ctypes.c_long(), ctypes.c_long()]
            if any(fn(value.data.array, 1, ctypes.byref(bound)) < 0
                   for fn, bound in zip(self.array_bound, bounds)):
                return ()
            low, high = (bound.value for bound in bounds)
            if high - low > 128:
                return ()
            result = []
            for index in range(low, high + 1):
                item = ctypes.c_long()
                if self.array_item(value.data.array, ctypes.byref(ctypes.c_long(index)), ctypes.byref(item)) < 0:
                    return ()
                result.append(item.value)
            return tuple(result)
        finally:
            self.clear_variant(ctypes.byref(value))

    def snapshot(self, element):
        rect = element.out(75, wintypes.RECT)
        password = bool(element.out(67, _BOOL).value)
        patterns = []
        for pattern, (_, property_id, _) in _PATTERNS.items():
            value = self._cached_variant(element, property_id)
            try:
                if value.vt == 11 and value.data.boolean:
                    patterns.append(pattern)
            finally:
                self.clear_variant(ctypes.byref(value))
        return {"rect_px": (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
                "role": _ROLES.get(element.out(53, _INT).value, "custom"),
                "name": "" if password else self._string(element, 55),
                "enabled": bool(element.out(60, _BOOL).value), "focusable": bool(element.out(59, _BOOL).value),
                "offscreen": bool(element.out(70, _BOOL).value), "is_password": password,
                "automation_id": self._string(element, 61), "runtime_id": self._runtime_id(element),
                "hwnd": element.out(68, _PTR).value, "patterns": tuple(patterns)}

    def refresh(self, element):
        updated = element.interface(9, (_PTR,), self.cache.pointer)  # BuildUpdatedCache
        return self.snapshot(updated)

    def perform(self, element, action, pattern, value, guard):
        if action == "focus":
            guard()
            element.call(3)  # SetFocus
            return UIAResult("ok")
        if pattern is None:
            point, got = wintypes.POINT(), _BOOL()
            element.call(84, (ctypes.POINTER(wintypes.POINT), ctypes.POINTER(_BOOL)),
                         ctypes.byref(point), ctypes.byref(got))
            guard()
            return UIAResult("fallback", fallback_point=(point.x, point.y)) if got.value else UIAResult("unsupported_pattern")
        pattern_id, _, iid = _PATTERNS[pattern]
        interface = element.interface(14, (_INT, ctypes.POINTER(_GUID)), pattern_id, ctypes.byref(_GUID(iid)))
        if interface is None:
            return UIAResult("unsupported_pattern")
        if pattern == "value":
            if interface.out(5, _BOOL).value:
                return UIAResult("unsupported_pattern")
            string = self.alloc_string(value, len(value.encode("utf-16-le")) // 2)
            if not string:
                raise MemoryError("SysAllocStringLen failed")
            try:
                guard()
                interface.call(3, (_PTR,), string)
            finally:
                self.free_string(string)
        elif pattern == "expand_collapse":
            state = interface.out(5, _INT).value
            guard()
            if state == 3:  # LeafNode
                return UIAResult("unsupported_pattern")
            interface.call(4 if state == 1 else 3)
        else:
            guard()
            interface.call(3)  # Invoke, Toggle, or Select
        return UIAResult("ok")
