import ctypes
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from PIL import Image

from companion.capture import _FastScreenGrabber, capture, compute_changed_bbox, wait_for_frame
from companion.overlay import CURSOR_SPEEDS, GhostCursor, Overlay
from companion.server import CompanionServer
from test_companion import request


class FastCaptureTests(unittest.TestCase):
    def test_gdi_reuses_buffer_and_returns_independent_rgb_images(self):
        grabber = _FastScreenGrabber()
        grabber._initialized = True
        grabber._metrics = lambda i: {76: -100, 77: -100, 78: 200, 79: 200}[i]
        grabber._get_dc = Mock(return_value=1)
        grabber._release_dc = Mock()
        grabber._create_dc = Mock(return_value=2)
        grabber._delete_dc = Mock()
        grabber._select = Mock(return_value=3)
        grabber._delete_object = Mock()
        buffers = []

        def create_dib(dc, info, usage, bits, section, offset):
            from companion.layered import _BitmapInfoHeader
            header = ctypes.cast(info, ctypes.POINTER(_BitmapInfoHeader)).contents
            self.assertLess(header.height, 0)
            data = (ctypes.c_ubyte * (header.width * -header.height * 4))()
            buffers.append(data)
            ctypes.cast(bits, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(data)
            return 4

        def blt(dc, x, y, width, height, screen, src_x, src_y, flags):
            self.assertEqual(flags, 0x00CC0020)
            color = (3, 2, src_x, 0)
            buffers[-1][:] = color * (width * height)
            return 1

        grabber._create_dib = Mock(side_effect=create_dib)
        grabber._blt = Mock(side_effect=blt)
        grabber._flush = Mock(return_value=1)
        self.addCleanup(grabber.close)
        first = grabber.grab(1, -10, 2, 3)
        second = grabber.grab(9, -10, 2, 3)
        self.assertEqual(first.getpixel((0, 0)), (1, 2, 3))
        self.assertEqual(second.getpixel((0, 0)), (9, 2, 3))
        self.assertEqual(grabber._create_dib.call_count, 1)
        grabber.grab(9, -10, 3, 3)
        self.assertEqual(grabber._create_dib.call_count, 2)
        self.assertEqual(grabber._create_dc.call_count, 1)
        grabber._delete_object.assert_called_once_with(4)
        self.assertEqual(grabber._release_dc.call_count, 3)
        grabber.close()
        grabber._delete_dc.assert_called_once_with(2)

    @patch("companion.capture.enable_dpi_awareness")
    @patch("companion.capture.desktop_bounds", return_value=(-40, 10, 64, 48))
    def test_capture_fast_path_matches_fallback(self, bounds, dpi):
        image = Image.new("RGB", (64, 48), "red")
        with patch("companion.capture._fast_grabber.grab", return_value=image) as fast, \
                patch("companion.capture.ImageGrab.grab", return_value=image) as fallback:
            result = capture(scale=0.5, grid=True)
            fast.assert_called_once_with(-40, 10, 64, 48)
            fallback.assert_not_called()
            fast.side_effect = OSError("GDI unavailable")
            self.assertEqual(capture(scale=0.5, grid=True), result)
            fallback.assert_called_once_with(bbox=None, all_screens=True)
        self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))

    def test_bbox_includes_small_and_edge_changes(self):
        before = Image.new("RGB", (35, 33))
        after = before.copy()
        self.assertIsNone(compute_changed_bbox(before, after))
        after.putpixel((34, 32), (0, 0, 255))
        self.assertEqual(compute_changed_bbox(before, after),
                         {"x": 32, "y": 32, "width": 3, "height": 1})
        self.assertEqual(compute_changed_bbox(before, after, grid_step=1),
                         {"x": 34, "y": 32, "width": 1, "height": 1})


class FrameFenceTests(unittest.TestCase):
    def setUp(self):
        self.before = Image.new("RGB", (64, 48))
        self.after = self.before.copy()
        self.after.paste("white", (17, 18, 30, 30))
        for target, kwargs in [
            ("companion.capture.enable_dpi_awareness", {}),
            ("companion.capture.desktop_bounds", {"return_value": (-40, 10, 64, 48)}),
        ]:
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_change_settles_and_bbox_uses_desktop_coordinates(self):
        with patch("companion.capture._fast_grabber.grab",
                   side_effect=[self.before, self.after] + [self.after] * 30):
            result = wait_for_frame(scale=0.5, format="png", timeout_ms=200,
                                    poll_ms=5, settle_ms=15)
        self.assertTrue(result["changed"])
        self.assertEqual(result["changed_bbox"], {"x": -24, "y": 26, "width": 16, "height": 16})
        self.assertEqual((result["width"], result["height"]), (32, 24))

    def test_timeout_and_existing_hash(self):
        with patch("companion.capture._fast_grabber.grab", return_value=self.before) as grab:
            prior = capture(format="jpeg", quality=82, max_dimension=1280)
            result = wait_for_frame(previous_sha256=prior["sha256"], timeout_ms=20,
                                    settle_ms=10, poll_ms=5)
            self.assertGreater(grab.call_count, 1)
        self.assertFalse(result["changed"])
        self.assertEqual(result["sha256"], prior["sha256"])
        self.assertNotIn("changed_bbox", result)
        with patch("companion.capture._fast_grabber.grab", return_value=self.after):
            result = wait_for_frame(previous_sha256=prior["sha256"], timeout_ms=100,
                                    settle_ms=0)
        self.assertTrue(result["changed"])
        self.assertNotEqual(result["sha256"], prior["sha256"])
        self.assertEqual(result["changed_bbox"], {"x": -24, "y": 26, "width": 16, "height": 16})

    def test_second_change_restarts_settle_window(self):
        last = self.after.copy()
        last.putpixel((60, 40), (255, 255, 255))
        with patch("companion.capture._fast_grabber.grab",
                   side_effect=[self.before, self.after, last] + [last] * 30):
            result = wait_for_frame(format="png", timeout_ms=200, poll_ms=5, settle_ms=20)
        with patch("companion.capture._fast_grabber.grab", return_value=last):
            expected = capture(format="png")
        self.assertEqual(result["sha256"], expected["sha256"])


class CursorSpeedTests(unittest.TestCase):
    def test_speed_mapping_validation_and_headless_state(self):
        overlay = Overlay(headless=True)
        with patch.object(overlay, "_post") as post:
            for speed, duration in CURSOR_SPEEDS.items():
                overlay.move(3, 4, speed=speed)
                post.assert_called_with(overlay._animate_cursor, 3, 4, duration)
                self.assertEqual(overlay.cursor, (3, 4))
            overlay.move(4, 5)
            post.assert_called_with(overlay._animate_cursor, 4, 5, CURSOR_SPEEDS["normal"])
        for invalid in ("warp", [], 0):
            with self.assertRaises(ValueError):
                overlay.move(1, 2, speed=invalid)
        self.assertEqual(overlay.cursor, (4, 5))

    @patch("companion.overlay.LayeredWindow")
    def test_instant_move_finishes_without_scheduling_animation(self, window):
        root = Mock()
        desktop = Mock()
        desktop.cursor_position.return_value = None
        window.return_value.desktop = desktop
        window.return_value.visible = True
        cursor = GhostCursor(root, desktop)
        cursor.move(1, 2, 0)
        cursor.move(100, 200, 0)
        self.assertEqual(cursor.position, (100, 200))
        root.after.assert_not_called()

    @patch("companion.overlay.LayeredWindow")
    def test_first_move_glides_from_os_cursor_and_pulses_then_hides(self, window):
        root = Mock()
        desktop = Mock()
        desktop.cursor_position.return_value = (10, 20)
        win = window.return_value
        win.desktop = desktop
        win.visible = False
        cursor = GhostCursor(root, desktop)
        cursor.move(300, 400, 0.12)
        self.assertEqual(cursor._start, (10.0, 20.0))
        win.present.assert_called()
        win.raise_top.assert_called()
        self.assertTrue(root.after.called)

        win.visible = True
        cursor.pulse()
        self.assertIsNotNone(cursor._click_pulse_started)

        cursor.hide()
        win.hide.assert_called_once()
        self.assertIsNone(cursor.position)
        win.visible = False
        win.present.reset_mock()
        cursor.move(50, 60, 0)
        win.present.assert_called_once()


class BatchHTTPTests(unittest.TestCase):
    def setUp(self):
        self.server = CompanionServer(headless=True, dry_run=True)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        try:
            self.server.request_shutdown()
        finally:
            self.thread.join(timeout=5)
            self.server.server_close()

    def post(self, path, body=None):
        return request(self.server.port, path, body, self.server.token)

    def test_batch_auth_and_mixed_commands(self):
        self.assertEqual(request(self.server.port, "/batch", {"commands": []})[0], 401)
        commands = [
            {"kind": "action", "method": "move", "arguments": {"x": 7, "y": 8}},
            {"kind": "box", "x": 1, "y": 2, "width": 30, "height": 40},
            {"kind": "text", "x": 3, "y": 4, "text": "hello"},
            {"kind": "wait", "ms": 1},
            {"kind": "action", "method": "click"},
            {"kind": "clear"},
        ]
        with patch.object(self.server.overlay, "move", wraps=self.server.overlay.move) as move, \
                patch.object(self.server.overlay, "pulse_cursor", wraps=self.server.overlay.pulse_cursor) as pulse:
            status, result = self.post("/batch", {"guardian": "auto", "commands": commands})
            move.assert_called_once_with(7, 8, speed="fast")
            pulse.assert_called_once()
        self.assertEqual((status, result), (200, {"ok": True, "completed": 6, "total": 6}))
        self.assertEqual(self.server.controller.events[0], ("move", 7, 8))
        self.assertEqual(len(self.server.controller.events), 3)
        self.assertEqual(self.server.overlay.annotations, [])

    def test_speed_on_direct_action_and_cursor_endpoints(self):
        self.assertEqual(self.post("/cursor/move", {"x": 2, "y": 3, "speed": "instant"})[0], 200)
        with patch.object(self.server.overlay, "move", wraps=self.server.overlay.move) as move:
            status, result = self.post("/action", {"method": "move", "guardian": "auto",
                                       "arguments": {"x": 4, "y": 5, "speed": "slow"}})
            move.assert_called_once_with(4, 5, speed="slow")
        self.assertEqual((status, result), (200, {"ok": True}))
        self.assertEqual(list(self.server.controller.events), [("move", 4, 5)])
        self.assertEqual(self.post("/cursor/move", {"x": 1, "y": 2, "speed": "warp"})[0], 400)
        self.assertEqual(self.post("/action", {"method": "move", "guardian": "auto",
                                               "arguments": {"x": 1, "y": 2, "speed": "bad"}})[0], 400)

    def test_trust_window_covers_multiple_actions(self):
        body = {"commands": [{"kind": "action", "method": "click"}] * 2,
                "session": "batch", "trust_seconds": 10, "timeout": 5}
        with ThreadPoolExecutor(max_workers=1) as pool:
            with patch.object(self.server.guardian, "check", wraps=self.server.guardian.check) as check:
                future = pool.submit(self.post, "/batch", body)
                deadline = time.monotonic() + 5
                while not self.server.guardian.pending and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertEqual(self.post("/guardian/decision", {"decision": "approve"})[0], 200)
                self.assertEqual(future.result(timeout=5),
                                 (200, {"ok": True, "completed": 2, "total": 2}))
                self.assertEqual(check.call_count, 1)
        self.assertIn("batch", self.server._trust)

    def test_stop_interrupts_wait_and_releases_pressed_button(self):
        entered = threading.Event()
        original_wait = self.server._stopped.wait

        def signal_wait(timeout):
            entered.set()
            return original_wait(timeout)

        body = {"guardian": "auto", "commands": [
            {"kind": "action", "method": "down"},
            {"kind": "wait", "ms": 60000},
            {"kind": "action", "method": "click"},
        ]}
        with patch.object(self.server._stopped, "wait", side_effect=signal_wait):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.post, "/batch", body)
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.server.controller.guard.pressed, (("button", "left"),))
                self.assertEqual(self.post("/stop"), (200, {"ok": True}))
                self.assertEqual(future.result(timeout=1), (200, {
                    "ok": False, "decision": "stopped", "completed": 1, "total": 3}))
        self.assertEqual(self.server.controller.guard.pressed, ())
        self.assertEqual(len(self.server.controller.events), 2)
        self.assertEqual(self.post("/resume"), (200, {"ok": True}))

    def test_failed_command_releases_inputs_and_allows_next_batch(self):
        body = {"guardian": "auto", "commands": [
            {"kind": "action", "method": "down"},
            {"kind": "wait", "ms": -1},
        ]}
        self.assertEqual(self.post("/batch", body)[0], 400)
        self.assertEqual(self.server.controller.guard.pressed, ())
        self.assertEqual(self.post("/batch", {"guardian": "auto",
                                              "commands": [{"kind": "action", "method": "click"}]}),
                         (200, {"ok": True, "completed": 1, "total": 1}))

    @patch("companion.capture.enable_dpi_awareness")
    @patch("companion.capture.desktop_bounds", return_value=(0, 0, 64, 48))
    @patch("companion.capture._fast_grabber.grab", return_value=Image.new("RGB", (64, 48)))
    def test_observe_after_returns_capture(self, grab, bounds, dpi):
        commands = [{"kind": "action", "method": "move", "arguments": {"x": 1, "y": 2}}]
        for options in (True, {"format": "png", "timeout_ms": 0}):
            with self.subTest(options=options):
                status, result = self.post("/batch", {
                    "guardian": "auto", "commands": commands, "observe_after": options})
                self.assertEqual(status, 200)
                self.assertTrue(result["ok"])
                self.assertEqual(result["completed"], 1)
                self.assertIn("sha256", result["observation"])
                self.assertFalse(result["observation"]["changed"])


if __name__ == "__main__":
    unittest.main()
