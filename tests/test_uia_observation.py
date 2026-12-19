"""Scene/frame contracts and deterministic semantic actions without a desktop."""

import ctypes
from ctypes import wintypes
from dataclasses import FrozenInstanceError, replace
import hashlib
import sys
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image

from companion import capture
from companion.observation import (CoordinateTransform, FrameStore, ObservationService,
                                   WindowIdentity, get_window_identity)
from companion.uia import UIAResult, UIAWorker


WINDOW = WindowIdentity(101, 55, "fixture.exe", "Fixture", (-300, 20, 301, 199), 123456)
DESKTOP = (-1600, -100, 3200, 1200)


def control(runtime_id=1, **changes):
    return {"role": "button", "name": "Save", "rect_px": (-280, 40, 45, 20),
            "enabled": True, "patterns": ("invoke",), "automation_id": f"control{runtime_id}",
            "runtime_id": (42, runtime_id), "is_password": False, **changes}


class FakeBackend:
    def __init__(self, *elements):
        self.elements = list(elements)
        self.actions = []
        self.thread = None
        self.closed = threading.Event()

    def open(self):
        self.thread = threading.get_ident()

    def close(self):
        self.closed.set()

    def iter_elements(self, window):
        assert threading.get_ident() == self.thread
        return iter(range(len(self.elements)))

    def snapshot(self, handle):
        assert threading.get_ident() == self.thread
        return self.elements[handle]

    def refresh(self, handle):
        return self.snapshot(handle)

    def perform(self, handle, action, pattern, value, guard):
        guard()
        self.actions.append((handle, action, pattern, value))
        if action == "invoke" and pattern is None:
            return UIAResult("unsupported_pattern", fallback_point=(-260, 50))
        return UIAResult("ok")


class CoordinateTests(unittest.TestCase):
    def test_negative_origin_and_independently_rounded_scales(self):
        transform = CoordinateTransform.from_sizes(WINDOW.bounds_px, (151, 100))
        self.assertNotEqual(transform.scale_x, transform.scale_y)
        self.assertEqual(transform.physical_to_frame(-300, 20), (0, 0))
        for actual, expected in zip(transform.physical_to_frame(1, 219), (151, 100)):
            self.assertAlmostEqual(actual, expected)
        for actual, expected in zip(transform.frame_to_physical(151, 100), (1, 219)):
            self.assertAlmostEqual(actual, expected)
        rect = (-280, 40, 45, 20)
        for actual, expected in zip(transform.rect_to_physical(transform.rect_to_frame(rect)), rect):
            self.assertAlmostEqual(actual, expected)

    def test_mixed_dpi_coordinates_are_physical_pixels(self):
        transform = CoordinateTransform((-1920, -240), .75, 2 / 3)
        self.assertEqual(transform.physical_to_frame(-1440, -90), (360, 100))
        self.assertEqual(transform.frame_to_physical(360, 100), (-1440, -90))


class FrameStoreTests(unittest.TestCase):
    def test_fifo_scope_and_byte_eviction(self):
        store = FrameStore(max_frames=2, max_bytes=100)
        image = Image.new("RGB", (4, 4), "red")
        first = store.add(image, scope="active_window", window=WINDOW, region=(-5, 2, 4, 4))
        second = store.add(image, scope="desktop", topology=DESKTOP)
        self.assertIs(store.latest("desktop", None, (0, 0, 4, 4), DESKTOP), second)
        third = store.add(image)
        self.assertIsNone(store.get(first.frame_id))
        self.assertEqual((first.frame_id, second.frame_id, third.frame_id), (1, 2, 3))
        self.assertEqual((first.scene_revision, second.scene_revision, third.scene_revision), (1, 2, 3))
        self.assertEqual(store.bytes_used, 96)
        fourth = store.add(Image.new("RGB", (5, 5)))
        self.assertIsNone(store.get(second.frame_id))
        self.assertIsNone(store.get(third.frame_id))
        self.assertEqual(store.bytes_used, 75)
        oversized = store.add(Image.new("RGB", (6, 6)))
        self.assertIsNone(store.get(oversized.frame_id))
        self.assertIs(store.get(fourth.frame_id), fourth)

    def test_encoding_is_cached_hash_preserved_and_raw_immutable(self):
        store = FrameStore()
        image = Image.new("RGB", (101, 57), "red")
        frame = store.add(image, region=(-101, -57, 101, 57))
        image.paste("black", (0, 0, 101, 57))
        self.assertEqual(frame.image().getpixel((0, 0)), (255, 0, 0))
        with patch("companion.capture._encode_capture", wraps=capture._encode_capture) as encode:
            first = store.encode(frame, scale=.5, format="jpg", quality=80)
            second = store.encode(frame, scale=.5, format="jpeg", quality=80)
            png = store.encode(frame, scale=.5)
            self.assertIs(first, second)
            self.assertEqual(encode.call_count, 2)
        self.assertEqual(first.sha256, hashlib.sha256(first.data).hexdigest())
        self.assertEqual(first.frame_id, png.frame_id)
        self.assertNotEqual(first.sha256, png.sha256)
        self.assertEqual(first.transform.origin, (-101, -57))
        self.assertEqual(store.bytes_used, len(frame.rgb) + len(first.data) + len(png.data))

    def test_encoding_cannot_exceed_storage_cap(self):
        store = FrameStore(max_bytes=48)
        frame = store.add(Image.new("RGB", (4, 4)))
        encoded = store.encode(frame)
        self.assertEqual(store.bytes_used, 48)
        self.assertIsNot(store.encode(frame), encoded)


class _WorkerFixture(unittest.TestCase):
    def setUp(self):
        self.window = WINDOW
        self.foreground = WINDOW

    def worker(self, backend, **options):
        worker = UIAWorker(backend, identity=lambda hwnd: self.window,
                           foreground=lambda: self.foreground, **options)
        self.addCleanup(worker.close)
        return worker


class WorkerTests(_WorkerFixture):
    def test_password_metadata_only_and_visible_interactive_cap(self):
        class PasswordFields(dict):
            def get(self, key, *args):
                if key.lower() in ("value", "text", "name"):
                    raise AssertionError("password contents must never be read")
                return super().get(key, *args)

        password = PasswordFields(control(role="edit", is_password=True, patterns=("value",),
                                          value="SECRET", name="SECRET"))
        backend = FakeBackend(control(offscreen=True), control(rect_px=(900, 900, 1, 1)),
                              control(role="text", patterns=()), password,
                              *(control(i + 10) for i in range(100)))
        result = self.worker(backend).observe(WINDOW)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.elements), 80)
        self.assertTrue(result.elements[0].is_password)
        self.assertNotIn("SECRET", str(result.elements[0].to_dict()))
        self.assertNotIn("value", result.elements[0].to_dict())

    def test_action_patterns_and_fallback(self):
        backend = FakeBackend(*(control(i, patterns=patterns) for i, patterns in enumerate(
            [("invoke",), ("toggle",), ("selection_item",), ("expand_collapse",), ("value",), ()])))
        worker = self.worker(backend)
        elements = worker.observe(WINDOW, observation_id="obs1").elements
        self.assertEqual(worker.focus(WINDOW, elements[0].id).status, "ok")
        for element, pattern in zip(elements[:4], ("invoke", "toggle", "selection_item", "expand_collapse")):
            self.assertEqual(worker.invoke(WINDOW, element).status, "ok")
            self.assertEqual(backend.actions[-1][2], pattern)
        self.assertEqual(worker.set_value(WINDOW, elements[4], "你好").status, "ok")
        self.assertEqual(backend.actions[-1], (4, "set_value", "value", "你好"))
        self.assertEqual(worker.set_value(WINDOW, elements[0], "x").status, "unsupported_pattern")
        self.assertEqual(worker.invoke(WINDOW, elements[5]).fallback_point, (-260, 50))

    def test_stale_window_and_element_revalidation(self):
        backend = FakeBackend(control())
        worker = self.worker(backend)
        target = worker.observe(WINDOW).elements[0]
        for changed in (replace(WINDOW, pid=999), replace(WINDOW, process_create_time=999),
                        replace(WINDOW, bounds_px=(-299, 20, 301, 199))):
            self.window = changed
            self.assertEqual(worker.invoke(WINDOW, target).status, "stale_target")
        self.window = WINDOW
        self.foreground = replace(WINDOW, hwnd=999)
        self.assertEqual(worker.invoke(WINDOW, target).status, "stale_target")
        self.foreground = WINDOW
        for changed in (control(rect_px=(-270, 40, 45, 20)), control(enabled=False),
                        control(2), control(name="Renamed")):
            backend.elements[0] = changed
            self.assertEqual(worker.invoke(WINDOW, target).status, "stale_target")
        self.assertEqual(backend.actions, [])

    def test_ambiguity_including_after_observation_and_beyond_model_cap(self):
        backend = FakeBackend(control(), control(2))
        worker = self.worker(backend)
        worker.observe(WINDOW)
        self.assertEqual(worker.invoke(WINDOW, {"name": "Save"}).status, "ambiguous_target")
        backend.elements.pop()
        target = worker.observe(WINDOW, element_limit=1).elements[0]
        backend.elements.append(control(3))
        self.assertEqual(worker.invoke(WINDOW, {"name": "Save"}).status, "ambiguous_target")
        self.assertEqual(worker.invoke(WINDOW, target.id).status, "ok")
        worker.observe(WINDOW)
        self.assertEqual(worker.invoke(WINDOW, target.id).status, "stale_target")

    def test_timeout_disables_worker_and_rejects_further_requests(self):
        entered, release = threading.Event(), threading.Event()

        class HangingBackend(FakeBackend):
            def snapshot(self, handle):
                entered.set()
                release.wait(5)
                return super().snapshot(handle)

        backend = HangingBackend(control())
        worker = self.worker(backend, timeout=.1)
        self.addCleanup(release.set)
        start = time.monotonic()
        ticket = worker.begin_observe(WINDOW)
        self.assertTrue(entered.wait(.5))
        self.assertEqual(worker.observe(WINDOW).status, "busy")
        self.assertEqual(worker.finish(ticket).status, "degraded")
        self.assertLess(time.monotonic() - start, .8)
        self.assertEqual(worker.observe(WINDOW).status, "degraded")
        self.assertEqual(worker.invoke(WINDOW, {"name": "Save"}).status, "degraded")
        release.set()
        self.assertTrue(backend.closed.wait(1))
        self.assertEqual(worker.status, "degraded")

    def test_com_unavailable_is_a_capability_result(self):
        class MissingBackend(FakeBackend):
            def open(self):
                raise OSError("COM unavailable")

        self.assertEqual(self.worker(MissingBackend()).observe(WINDOW).status, "unavailable")


class ObservationTests(_WorkerFixture):
    def service(self, grab):
        backend = FakeBackend(control())
        worker = self.worker(backend)
        return ObservationService(uia_worker=worker, foreground=lambda: self.foreground,
                                  identity=lambda hwnd: self.window, desktop=lambda: DESKTOP, grab=grab)

    def test_immutable_observation_with_capture_metadata(self):
        service = self.service(lambda region: Image.new("RGB", region[2:]))
        result = service.observe(generation=12, scale=.5)
        self.assertEqual((result.observation_id, result.scene_revision, result.generation), ("obs1", 1, 12))
        self.assertEqual(result.window, WINDOW)
        self.assertEqual(result.uia_status, "ok")
        self.assertEqual(result.elements[0].id, "obs1:e00")
        self.assertEqual(result.to_dict()["frame"]["origin"], {"x": -300, "y": 20})
        self.assertEqual(result.to_dict()["window"]["bounds_px"], list(WINDOW.bounds_px))
        with self.assertRaises(FrozenInstanceError):
            result.window.title = "Other"
        self.assertEqual(service.observe().scene_revision, 2)

    def test_drift_during_capture_returns_only_degraded_image(self):
        for drift in (replace(WINDOW, hwnd=202), replace(WINDOW, bounds_px=(-320, 20, 301, 199))):
            with self.subTest(drift=drift):
                self.window = self.foreground = WINDOW

                def grab(region):
                    self.window = self.foreground = drift
                    return Image.new("RGB", region[2:])

                service = self.service(grab)
                result = service.observe()
                self.assertEqual(result.uia_status, "stale_target")
                self.assertEqual(result.elements, ())
                self.assertIsNone(result.window)
                self.assertTrue(result.frame.data)
                self.assertEqual(service.uia.invoke(WINDOW, "obs1:e00").status, "stale_target")


@unittest.skipUnless(sys.platform == "win32", "Windows UIA fixture")
class LiveUIATests(unittest.TestCase):
    def test_tkinter_window_with_native_controls(self):
        import tkinter as tk
        from companion.layered import _bind

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk desktop unavailable: {exc}")
        self.addCleanup(root.destroy)
        root.title("Glide UIA fixture")
        root.geometry("360x180+80+80")
        root.update()
        user = ctypes.WinDLL("user32", use_last_error=True)
        ancestor = _bind(user, "GetAncestor", wintypes.HWND, wintypes.HWND, wintypes.UINT)
        hwnd = ancestor(root.winfo_id(), 2)  # GA_ROOT (Tk wraps its drawable HWND)
        window = get_window_identity(hwnd)
        self.assertIsNotNone(window)
        self.assertEqual(window.title, "Glide UIA fixture")
        # Tk widgets do not consistently expose native UIA patterns across Tk versions.
        # Host standard Win32 controls in the actual Tk fixture so UIA has real providers.
        create = _bind(user, "CreateWindowExW", wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR,
                       wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                       ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
        button = create(0, "BUTTON", "Fixture Save", 0x50010000, 10, 10, 140, 35, hwnd, 101, None, None)
        edit = create(0, "EDIT", "", 0x50810080, 10, 60, 140, 35, hwnd, 102, None, None)
        self.assertTrue(button and edit)
        root.update()
        with UIAWorker(timeout=3) as worker:
            results = []
            caller = threading.Thread(target=lambda: results.append(worker.observe(window)), daemon=True)
            caller.start()
            while caller.is_alive():
                root.update()
                caller.join(.01)
            result = results[0]
            if result.status == "unavailable":
                self.skipTest("Windows UI Automation COM capability unavailable")
            self.assertEqual(result.status, "ok")
            self.assertTrue(any(e.role == "button" and e.name == "Fixture Save" for e in result.elements), result)
            self.assertTrue(any(e.role == "edit" for e in result.elements), result)


if __name__ == "__main__":
    unittest.main()
