"""Clipboard, navigation and adaptive observation without live desktop input."""

import base64
import ctypes
import io
import threading
import time
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from PIL import Image

from companion.executor import InputController, _clipboard_utf16, _write_clipboard_utf16
from companion.observation import activate_window, list_windows
from companion.server import CompanionServer
from test_companion import request
from test_uia_observation import DESKTOP, WINDOW, FakeBackend, control


class ClipboardTests(unittest.TestCase):
    def test_paste_dry_run_records_full_text_without_clipboard_or_input(self):
        controller = InputController(dry_run=True)
        text = "跨窗口\n第二行 😀\r\nlast"
        with patch("companion.executor._write_clipboard_utf16") as write, \
                patch.object(controller, "hotkey") as hotkey:
            controller.execute(controller.paste_text, {"text": text})
            write.assert_not_called()
            hotkey.assert_not_called()
        self.assertEqual(list(controller.events), [("paste_text", text)])
        self.assertEqual(controller.guard.pressed, ())
        for invalid in (None, 123, "embedded\0nul"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                controller.paste_text(invalid)

    def test_utf16_clipboard_memory_and_ownership(self):
        text = "你好\n😀"
        payload = _clipboard_utf16(text)
        self.assertEqual(payload, text.encode("utf-16-le") + b"\0\0")
        self.assertEqual(_clipboard_utf16(""), b"\0\0")
        for success in (True, False):
            with self.subTest(success=success):
                buffer = ctypes.create_string_buffer(len(payload))
                user, kernel = Mock(), Mock()
                user.CreateWindowExW.return_value = 101
                user.OpenClipboard.return_value = True
                user.EmptyClipboard.return_value = True
                user.CloseClipboard.return_value = True
                user.SetClipboardData.return_value = 200 if success else 0
                kernel.GlobalAlloc.return_value = 200
                kernel.GlobalLock.return_value = ctypes.addressof(buffer)
                kernel.GlobalUnlock.return_value = 0
                with patch("companion.executor.ctypes.WinDLL", side_effect=[user, kernel]):
                    if success:
                        _write_clipboard_utf16(payload)
                    else:
                        with self.assertRaises(OSError):
                            _write_clipboard_utf16(payload)
                self.assertEqual(buffer.raw, payload)
                user.OpenClipboard.assert_called_once_with(101)
                kernel.GlobalAlloc.assert_called_once_with(0x0002, len(payload))
                kernel.GlobalLock.assert_called_once_with(200)
                kernel.GlobalUnlock.assert_called_once_with(200)
                user.EmptyClipboard.assert_called_once_with()
                user.SetClipboardData.assert_called_once_with(13, 200)
                user.CloseClipboard.assert_called_once_with()
                user.DestroyWindow.assert_called_once_with(101)
                if success:
                    kernel.GlobalFree.assert_not_called()
                else:
                    kernel.GlobalFree.assert_called_once_with(200)


class WindowTests(unittest.TestCase):
    def test_enumeration_filters_and_limits_visible_windows(self):
        second = replace(WINDOW, hwnd=106, title="Editor", process="editor.exe")
        identities = {101: WINDOW, 102: replace(WINDOW, hwnd=102, title=""),
                      103: replace(WINDOW, hwnd=103, bounds_px=(0, 0, 0, 80)),
                      104: None, 105: replace(WINDOW, hwnd=105), 106: second}
        user = Mock()

        def enumerate_windows(callback, lparam):
            for hwnd in identities:
                self.assertTrue(callback(hwnd, lparam))
            return True

        user.EnumWindows.side_effect = enumerate_windows
        user.IsWindowVisible.side_effect = lambda hwnd: hwnd != 105
        user.IsIconic.side_effect = lambda hwnd: hwnd == 106
        with patch("companion.observation.ctypes.WinDLL", return_value=user), \
                patch("companion.observation.get_window_identity", side_effect=identities.get) as identity:
            windows = list_windows()
            self.assertEqual([item["hwnd"] for item in windows], ["0x65", "0x6a"])
            self.assertEqual(windows[0], {"hwnd": "0x65", "pid": WINDOW.pid,
                             "title": WINDOW.title, "process": WINDOW.process,
                             "bounds_px": list(WINDOW.bounds_px), "minimized": False})
            self.assertTrue(windows[1]["minimized"])
            self.assertNotIn(105, [call.args[0] for call in identity.call_args_list])
            self.assertEqual(list_windows(limit=1), windows[:1])
            self.assertEqual(list_windows(limit=0), [])

    def test_activation_selector_and_not_found(self):
        other = replace(WINDOW, hwnd=106, title="DeepSeek Chat", process="chrome.exe")
        restored = replace(other, bounds_px=(10, 20, 800, 600))
        with patch("companion.observation._visible_windows", return_value=[(WINDOW, False), (other, True)]), \
                patch("companion.observation.get_window_identity", return_value=restored), \
                patch("companion.observation._bring_to_foreground") as bring:
            for selector in ({"title": "DEEPseek"}, {"process": "CHROME"},
                             {"hwnd": 106}, {"hwnd": "0x6a"}):
                with self.subTest(selector=selector):
                    self.assertEqual(activate_window(**selector), restored)
            self.assertEqual(bring.call_count, 4)
            bring.assert_called_with(restored, True)
            with self.assertRaisesRegex(ValueError, "window not found"):
                activate_window(title="missing")
            with self.assertRaises(ValueError):
                activate_window()

    def test_minimized_window_restores_and_attach_fallback_detaches(self):
        user, kernel = Mock(), Mock()
        user.IsIconic.return_value = False
        user.SetForegroundWindow.side_effect = [False, True]
        user.GetForegroundWindow.side_effect = [99, 99, 99, WINDOW.hwnd]
        user.GetWindowThreadProcessId.side_effect = [11, 12]
        user.AttachThreadInput.return_value = True
        kernel.GetCurrentThreadId.return_value = 10
        with patch("companion.observation._visible_windows", return_value=[(WINDOW, True)]), \
                patch("companion.observation.get_window_identity", return_value=WINDOW), \
                patch("companion.observation.ctypes.WinDLL", side_effect=[user, kernel]):
            self.assertEqual(activate_window(hwnd=WINDOW.hwnd), WINDOW)
        user.ShowWindow.assert_called_once_with(WINDOW.hwnd, 9)
        self.assertEqual([call.args for call in user.SetForegroundWindow.call_args_list],
                         [(WINDOW.hwnd,), (WINDOW.hwnd,)])
        self.assertEqual([call.args for call in user.AttachThreadInput.call_args_list],
                         [(10, 11, True), (10, 12, True), (10, 12, False), (10, 11, False)])


class CrossWindowTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeBackend(control(1, name="Delete Account"))
        self.server = CompanionServer(headless=True, dry_run=True, uia_backend=self.backend)
        self.server.uia._foreground = self.server.observation._foreground = lambda: WINDOW
        self.server.uia._identity = self.server.observation._identity = lambda hwnd: WINDOW
        self.server.observation._desktop = lambda: DESKTOP
        self.server.observation._grab = lambda region: Image.new("RGB", region[2:], "red")
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02})
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.request_shutdown()
        self.thread.join(5)
        self.server.server_close()
        self.assertFalse(self.thread.is_alive())

    def post(self, path, body=None):
        return request(self.server.port, path, body, self.server.token)

    def test_auto_high_risk_hotkey_and_uia_invoke_skip_checks(self):
        status, observation = self.post("/observe", {"scope": "active_window"})
        self.assertEqual(status, 200)
        with patch.object(self.server.guardian, "check") as check, \
                patch("companion.server._is_high_risk") as risk, \
                patch("companion.server._is_high_risk_element") as element_risk:
            self.assertEqual(self.post("/action", {"guardian": "auto", "method": "hotkey",
                                                  "arguments": {"keys": ["alt", "f4"]}}),
                             (200, {"ok": True}))
            self.assertEqual(self.post("/element_action", {"guardian": "auto", "method": "invoke",
                "arguments": {"element_id": observation["elements"][0]["id"]}}),
                (200, {"ok": True, "backend": "uia"}))
            check.assert_not_called()
            risk.assert_not_called()
            element_risk.assert_not_called()
        self.assertEqual(len(self.server.controller.events), 4)
        self.assertEqual(self.backend.actions, [(0, "invoke", "invoke", None)])

    def test_window_endpoints_and_atomic_batch_order(self):
        for endpoint in ("/windows", "/window/activate"):
            self.assertEqual(request(self.server.port, endpoint)[0], 401)
        windows = [{"hwnd": "0x65", "title": "Fixture"}]
        with patch("companion.server.list_windows", return_value=windows) as listing:
            self.assertEqual(self.post("/windows", {"limit": 1}), (200, {"ok": True, "windows": windows}))
            listing.assert_called_once_with(limit=1)
        text = "D:\\测试\\文档.txt\n😀"
        command = {"kind": "window_action", "method": "activate", "arguments": {"title": "Editor"}}
        with patch("companion.server.activate_window") as activate, \
                patch("companion.executor._write_clipboard_utf16") as write, \
                patch.object(self.server.guardian, "check") as check:
            self.assertEqual(self.post("/batch", {"guardian": "auto", "commands": [command,
                {"kind": "action", "method": "click", "arguments": {"x": 20, "y": 30}},
                {"kind": "action", "method": "paste_text", "arguments": {"text": text}}]}),
                (200, {"ok": True, "completed": 3, "total": 3}))
            events = list(self.server.controller.events)
            self.assertEqual(events[0], ("activate_window", {"title": "Editor"}))
            self.assertEqual(events[1], ("move", 20, 30))
            self.assertEqual([event.mi.dwFlags for event in events[2:4]], [0x0002, 0x0004])
            self.assertEqual(events[4], ("paste_text", text))
            self.assertEqual(self.post("/window/activate", {"hwnd": "0x65"}),
                             (200, {"ok": True, "window": None}))
            self.assertEqual(self.post("/window/activate", {})[0], 400)
            activate.assert_not_called()
            write.assert_not_called()
            check.assert_not_called()

    def test_auto_grid_threshold_frame_pixels_and_include_windows(self):
        self.backend.elements = [control(i, name=f"Control {i}") for i in range(6)]
        options = {"scope": "active_window", "format": "png"}

        def observe(**extra):
            status, result = self.post("/observe", {**options, **extra})
            self.assertEqual(status, 200, result)
            return result, Image.open(io.BytesIO(base64.b64decode(result["data"])))

        windows = [{"hwnd": "0x65", "title": "Fixture"}]
        with patch("companion.server.list_windows", return_value=windows) as listing:
            low, gridded = observe(include_windows=True)
            listing.assert_called_once_with()
        self.assertTrue(low["auto_grid"])
        self.assertEqual(len(low["elements"]), 6)
        self.assertEqual(low["windows"], windows)
        # Physical x=-200 is at encoded x=100; the line blends with the red frame.
        self.assertNotEqual(gridded.getpixel((100, 30)), (255, 0, 0))
        self.assertNotEqual(gridded.getpixel((100, 30)), (0, 183, 255))
        self.assertEqual(gridded.getpixel((50, 30)), (255, 0, 0))
        clean, image = observe(grid=False)
        self.assertFalse(clean["auto_grid"])
        self.assertEqual(image.getpixel((100, 30)), (255, 0, 0))
        self.assertNotIn("windows", clean)
        self.backend.elements.append(control(7, name="Seventh"))
        high, image = observe(grid="auto")
        self.assertEqual(len(high["elements"]), 7)
        self.assertFalse(high["auto_grid"])
        self.assertEqual(image.getpixel((100, 30)), (255, 0, 0))
        self.assertEqual(high["sha256"], clean["sha256"])

    def test_p1_observe_after_accepts_grid_auto_and_validates_upfront(self):
        status, body = self.post("/batch", {
            "guardian": "auto",
            "commands": [{"kind": "action", "method": "paste_text", "arguments": {"text": "ok"}}],
            "observe_after": {"grid": "auto", "uia": True, "scale": 0.5, "timeout_ms": 40},
        })
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertIn("observation", body)
        self.assertIn("observation_id", body["observation"])

        # Bad observe_after grid must reject upfront BEFORE running paste_text.
        before = len(self.server.controller.events)
        bad_status, _ = self.post("/batch", {
            "guardian": "auto",
            "commands": [{"kind": "action", "method": "paste_text", "arguments": {"text": "SHOULD_NOT_RUN"}}],
            "observe_after": {"grid": "invalid-mode"},
        })
        self.assertEqual(bad_status, 400)
        self.assertEqual(len(self.server.controller.events), before)

    def test_p0_target_window_binding_aborts_paste_when_foreground_drifts(self):
        from companion.observation import WindowIdentity
        win_a = WindowIdentity(hwnd=101, pid=1001, process_create_time=1,
                               process="notepad.exe", title="A", bounds_px=(0, 0, 800, 600))
        win_b = WindowIdentity(hwnd=202, pid=2002, process_create_time=2,
                               process="terminal.exe", title="B", bounds_px=(0, 0, 800, 600))
        server = CompanionServer(headless=True, dry_run=False)
        try:
            with patch("companion.server.get_foreground_window", side_effect=[win_a, win_b]), \
                    patch.object(server.controller, "execute") as execute:
                res = server.batch(
                    [{"kind": "action", "method": "paste_text", "arguments": {"text": "SECRET"}}],
                    guardian="auto",
                )
            self.assertEqual(res["ok"], False)
            self.assertEqual(res["error"], "stale_target")
            execute.assert_not_called()
        finally:
            server.server_close()

    def test_v046_guardian_approval_after_batch_deadline_aborts_without_executing(self):
        server = CompanionServer(headless=True, dry_run=True)
        seen_timeouts = []
        try:
            def slow_approve(x, y, timeout, summary=None, speed=None):
                seen_timeouts.append(timeout)
                time.sleep(0.08)
                return "approved"

            with patch.object(server.guardian, "check", side_effect=slow_approve), \
                    patch.object(server.controller, "execute") as execute:
                res = server.batch(
                    [{"kind": "action", "method": "paste_text", "arguments": {"text": "TOO_LATE"}}],
                    guardian="confirm",
                    timeout=30,
                    trust_seconds=300,
                    session="deadline-s",
                    deadline_ms=50,
                )
            self.assertEqual(res["ok"], False)
            self.assertEqual(res["decision"], "timeout")
            self.assertEqual(res["completed"], 0)
            self.assertEqual(len(seen_timeouts), 1)
            self.assertLessEqual(seen_timeouts[0], 0.1)
            execute.assert_not_called()
            self.assertNotIn("deadline-s", server._trust)
        finally:
            server.server_close()

    def test_v046_observe_to_batch_window_drift_aborts_and_explicit_activate_recovers(self):
        from types import SimpleNamespace
        from companion.observation import WindowIdentity
        win_a = WindowIdentity(hwnd=101, pid=1001, process_create_time=1,
                               process="notepad.exe", title="Notes", bounds_px=(100, 100, 600, 400))
        win_b = WindowIdentity(hwnd=202, pid=2002, process_create_time=2,
                               process="terminal.exe", title="PowerShell", bounds_px=(100, 100, 600, 400))
        server = CompanionServer(headless=True, dry_run=False)
        try:
            with server._observations_lock:
                server._observations["obs-1"] = SimpleNamespace(observation_id="obs-1", window=win_a)
            # User switched foreground to win_b AFTER observe() and BEFORE batch() started.
            with patch("companion.server.get_foreground_window", return_value=win_b), \
                    patch.object(server.controller, "execute") as execute:
                res = server.batch(
                    [{"kind": "action", "method": "paste_text", "arguments": {"text": "SECRET"}}],
                    guardian="auto",
                )
            self.assertEqual(res["ok"], False)
            self.assertEqual(res["error"], "stale_target")
            execute.assert_not_called()

            # Explicit activate re-binds to win_b and succeeds cleanly.
            with patch("companion.server.activate_window", return_value=win_b), \
                    patch("companion.server.get_foreground_window", return_value=win_b), \
                    patch.object(server.controller, "execute") as execute:
                res2 = server.batch(
                    [
                        {"kind": "window_action", "method": "activate", "arguments": {"title": "PowerShell"}},
                        {"kind": "action", "method": "paste_text", "arguments": {"text": "INTENDED"}},
                    ],
                    guardian="auto",
                )
            self.assertTrue(res2["ok"], res2)
            self.assertEqual(res2["completed"], 2)
            execute.assert_called_once()
        finally:
            server.server_close()

    def test_v046_click_outside_bound_window_bounds_is_blocked(self):
        from companion.observation import WindowIdentity
        win_a = WindowIdentity(hwnd=101, pid=1001, process_create_time=1,
                               process="notepad.exe", title="Notes", bounds_px=(100, 100, 400, 300))
        server = CompanionServer(headless=True, dry_run=False)
        try:
            with patch("companion.server.get_foreground_window", return_value=win_a), \
                    patch.object(server.controller, "execute") as execute:
                outside = server.batch(
                    [{"kind": "action", "method": "click", "arguments": {"button": "left", "x": 50, "y": 50}}],
                    guardian="auto",
                )
                self.assertEqual(outside["ok"], False)
                self.assertEqual(outside["error"], "stale_target")
                self.assertEqual(outside.get("reason"), "target_outside_window")
                execute.assert_not_called()

                inside = server.batch(
                    [{"kind": "action", "method": "click", "arguments": {"button": "left", "x": 250, "y": 200}}],
                    guardian="auto",
                )
                self.assertTrue(inside["ok"], inside)
                execute.assert_called_once()
        finally:
            server.server_close()

    def test_v047_visible_window_rect_prefers_dwm_frame_and_falls_back_on_iconic(self):
        from ctypes import wintypes
        from companion.observation import _visible_window_rect

        def fake_get_rect(hwnd, rect_ptr):
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = 93, 100, 507, 407
            return True

        def fake_dwm_get(hwnd, attr, rect_ptr, size):
            self.assertEqual(attr, 9)
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = 100, 100, 500, 400
            return 0

        fake_dwmapi = Mock()
        with patch("companion.observation.ctypes.WinDLL", return_value=fake_dwmapi), \
                patch("companion.observation._bind", return_value=fake_dwm_get):
            visible = _visible_window_rect(123, fake_get_rect, is_iconic=lambda _: False)
            self.assertEqual((visible.left, visible.top, visible.right, visible.bottom), (100, 100, 500, 400))

            iconic = _visible_window_rect(123, fake_get_rect, is_iconic=lambda _: True)
            self.assertEqual((iconic.left, iconic.top, iconic.right, iconic.bottom), (93, 100, 507, 407))


if __name__ == "__main__":
    unittest.main()
