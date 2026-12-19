import base64
import hashlib
import http.client
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from PIL import Image

from companion import __version__
from companion.executor import InputGuard
from companion.overlay import Guardian, GuardianBusy, Overlay, TaskPill
from companion.server import CompanionServer


def request(port, path, payload=None, token=None, method="POST"):
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body = None
    if payload is not None:
        body = json.dumps(payload)
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class InputGuardTests(unittest.TestCase):
    def test_release_all_reverses_press_order(self):
        events = []
        guard = InputGuard(lambda *event: events.append(event))
        self.assertTrue(guard.press("key", 17))
        self.assertTrue(guard.press("button", "left"))
        self.assertFalse(guard.press("key", 17))
        guard.release_all()
        guard.release_all()
        self.assertEqual(guard.pressed, ())
        self.assertEqual(events, [("key", 17, True), ("button", "left", True),
                                  ("button", "left", False), ("key", 17, False)])


class GuardianTests(unittest.TestCase):
    def setUp(self):
        self.overlay = Overlay(headless=True)
        self.guardian = Guardian(overlay=self.overlay)

    def test_approve(self):
        request_id = self.guardian.begin(4, 5)
        self.assertEqual(self.overlay.cursor, (4, 5))
        self.assertTrue(self.guardian.approve())
        self.assertEqual(self.guardian.wait(request_id), "approved")
        self.assertFalse(self.guardian.pending)
        self.assertIsNone(self.overlay.confirmation)

    def test_cancel(self):
        request_id = self.guardian.begin(4, 5)
        self.assertTrue(self.guardian.cancel())
        self.assertEqual(self.guardian.wait(request_id), "cancelled")
        self.assertFalse(self.guardian.approve())

    def test_timeout(self):
        self.assertEqual(self.guardian.check(4, 5, timeout=0), "timeout")
        self.assertFalse(self.guardian.pending)
        self.assertIsNone(self.overlay.confirmation)

    def test_overlapping_confirmation(self):
        request_id = self.guardian.begin(4, 5)
        with self.assertRaises(GuardianBusy):
            self.guardian.check(6, 7, timeout=0)
        self.guardian.cancel()
        self.assertEqual(self.guardian.wait(request_id), "cancelled")

    def test_stop(self):
        request_id = self.guardian.begin(4, 5)
        self.assertTrue(self.guardian.stop())
        self.assertEqual(self.guardian.wait(request_id), "stopped")
        self.assertEqual(self.guardian.check(4, 5, timeout=0), "stopped")
        self.assertIsNone(self.overlay.confirmation)

    def test_stop_before_confirmation(self):
        self.assertFalse(self.guardian.stop())
        self.assertEqual(self.guardian.check(4, 5, timeout=0), "stopped")


class HTTPTests(unittest.TestCase):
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
        self.assertFalse(self.thread.is_alive())

    def post(self, path, body=None):
        return request(self.server.port, path, body, self.server.token)

    def wait_for_confirmation(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.server.guardian.pending:
                return
            time.sleep(0.01)
        self.fail("no pending confirmation")

    def test_health_and_auth(self):
        status, health = request(self.server.port, "/health", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(health, {"ok": True, "pid": os.getpid(),
                                 "version": __version__, "dry_run": True, "headless": True})
        self.assertEqual(len(bytes.fromhex(self.server.token)), 32)
        for endpoint in ("/capture", "/annotate", "/annotate/clear", "/cursor/move",
                         "/pill", "/action", "/guardian/decision", "/stop", "/resume", "/shutdown"):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(request(self.server.port, endpoint)[0], 401)
                self.assertEqual(request(self.server.port, endpoint, token="wrong")[0], 401)
        self.assertEqual(self.post("/pill", {"text": "Working"}), (200, {"ok": True}))
        self.assertEqual(self.post("/unknown")[0], 404)

    def test_capture(self):
        region = {"x": -5, "y": 10, "width": 20, "height": 12}
        with patch("companion.capture.enable_dpi_awareness"), \
                patch("companion.capture.desktop_bounds", return_value=(-5, 10, 20, 12)), \
                patch("companion.capture.ImageGrab.grab", return_value=Image.new("RGB", (20, 12))) as grab:
            status, result = self.post("/capture", {"region": region, "scale": 0.5})
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertEqual((result["width"], result["height"]), (10, 6))
        self.assertEqual(result["origin"], {"x": -5, "y": 10})
        data = base64.b64decode(result["data"])
        self.assertEqual(hashlib.sha256(data).hexdigest(), result["sha256"])
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.size, (10, 6))
            self.assertEqual(image.format, "PNG")
        grab.assert_called_once_with(bbox=(-5, 10, 15, 22), all_screens=True)

    def test_overlay_endpoints(self):
        self.assertEqual(self.post("/cursor/move", {"x": -10, "y": 20}), (200, {"ok": True}))
        self.assertEqual(self.server.overlay.cursor, (-10, 20))
        box = {"kind": "box", "x": 1, "y": 2, "width": 30, "height": 40}
        self.assertEqual(self.post("/annotate", box), (200, {"ok": True}))
        self.assertEqual(len(self.server.overlay.annotations), 1)
        self.assertEqual(self.post("/annotate/clear"), (200, {"ok": True}))
        self.assertEqual(self.server.overlay.annotations, [])
        self.assertEqual(self.post("/pill", {"text": "Working", "visible": False}), (200, {"ok": True}))
        self.assertEqual(self.server.overlay.pill, {"text": "Working", "visible": False})
        # A running status must stay up until the plugin closes the task.
        self.assertEqual(self.post("/pill", {"text": "Working", "visible": True, "auto_hide": False}),
                         (200, {"ok": True}))
        self.assertFalse(self.server.overlay.pill_auto_hide)
        self.assertEqual(self.post("/pill", {"visible": False}), (200, {"ok": True}))
        self.assertFalse(self.server.overlay.pill["visible"])

    def test_pill_is_hidden_until_a_status_is_reported(self):
        # Spawning the helper for a capture or an annotation must not drop a
        # topmost bar on the user's screen; only stop/resume raise the pill.
        self.assertEqual(self.server.overlay.pill, {"text": "DSH Glide", "visible": False})

    def test_task_pill_dismisses_itself(self):
        # "Stopped" would otherwise stay topmost forever: nothing except
        # stop/resume ever touches the pill, so it hides on a timer.
        self.assertGreater(TaskPill.HIDE_AFTER_MS, 0)
        self.assertLessEqual(TaskPill.HIDE_AFTER_MS, 15000)

    def test_auto_action_and_validation(self):
        action = {"method": "click", "arguments": {"x": 9, "y": 8}, "guardian": "auto"}
        self.assertEqual(self.post("/action", action), (200, {"ok": True}))
        self.assertEqual(self.server.controller.events[0], ("move", 9, 8))
        self.assertEqual(len(self.server.controller.events), 3)
        for invalid in ({"method": "reset_stop"}, {"method": "_send"},
                        {"method": "move", "arguments": []}, {"method": "move"},
                        {"method": "click", "guardian": "invalid"},
                        {"method": "click", "timeout": -1},
                        {"method": "click", "trust_seconds": -1},
                        {"method": "click", "trust_seconds": 4000},
                        {"method": "click", "session": 7}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.post("/action", invalid)[0], 400)
        self.assertEqual(self.post("/guardian/decision", {"decision": "approve"})[0], 409)
        self.assertEqual(self.post("/guardian/decision", {"decision": "unknown"})[0], 400)

    def test_confirm_approve_cancel_timeout_and_busy(self):
        action = {"method": "move", "arguments": {"x": 7, "y": 6}, "timeout": 5}
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", action)
            self.wait_for_confirmation()
            self.assertEqual(self.server.overlay.cursor, (7, 6))
            self.assertEqual(self.post("/action", action)[0], 409)
            self.assertEqual(len(self.server.controller.events), 0)
            self.assertEqual(self.post("/guardian/decision", {"decision": "approve"}), (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": True}))
            pending = pool.submit(self.post, "/action", action)
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "cancel"}), (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": False, "decision": "cancelled"}))
        self.assertEqual(self.post("/action", {**action, "timeout": 0}),
                         (200, {"ok": False, "decision": "timeout"}))
        self.assertEqual(list(self.server.controller.events), [("move", 7, 6)])

    def test_confirm_trust_window_covers_the_batch(self):
        action = {"method": "click", "arguments": {"x": 3, "y": 4},
                  "session": "s1", "trust_seconds": 5}
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", action)
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "approve"}),
                             (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": True}))
        # Later actions in the same session run without a second prompt.
        self.assertEqual(self.post("/action", {**action, "arguments": {"x": 5, "y": 6}}),
                         (200, {"ok": True}))
        self.assertFalse(self.server.guardian.pending)
        # Another session still has to confirm.
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", {**action, "session": "s2", "timeout": 5})
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "cancel"}),
                             (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5),
                             (200, {"ok": False, "decision": "cancelled"}))
        # A zero window keeps asking every time.
        again = {**action, "trust_seconds": 0}
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", {**again, "session": "s3", "timeout": 5})
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "approve"}),
                             (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": True}))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", {**again, "session": "s3", "timeout": 5})
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "cancel"}),
                             (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5),
                             (200, {"ok": False, "decision": "cancelled"}))

    def test_stop_clears_the_trust_window(self):
        action = {"method": "click", "arguments": {"x": 1, "y": 2},
                  "session": "s1", "trust_seconds": 60}
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", action)
            self.wait_for_confirmation()
            self.post("/guardian/decision", {"decision": "approve"})
            self.assertEqual(pending.result(timeout=5), (200, {"ok": True}))
        self.assertEqual(self.post("/stop"), (200, {"ok": True}))
        self.assertEqual(self.post("/resume"), (200, {"ok": True}))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", {**action, "timeout": 5})
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "cancel"}),
                             (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5),
                             (200, {"ok": False, "decision": "cancelled"}))

    def test_trusted_action_syncs_virtual_cursor_and_clear_trust_revokes(self):
        action = {"method": "click", "arguments": {"x": 10, "y": 20},
                  "session": "sync-s", "trust_seconds": 60}
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", action)
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "approve"}), (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": True}))
        self.assertEqual(
            self.post("/action", {"method": "click", "arguments": {"x": 88, "y": 99},
                                  "session": "sync-s", "trust_seconds": 60}),
            (200, {"ok": True}),
        )
        self.assertEqual(self.server.overlay.cursor, (88, 99))
        self.assertEqual(self.post("/trust/clear", {"session": "sync-s"}), (200, {"ok": True}))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", {**action, "timeout": 5})
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "cancel"}), (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": False, "decision": "cancelled"}))

    def test_stop_racing_approval_never_leaves_ghost_trust_window(self):
        original_check = self.server.guardian.check
        def approve_then_stop(x, y, timeout=30):
            self.server.stop_actions()
            return "approved"
        self.server.guardian.check = approve_then_stop
        try:
            status, body = self.post("/action", {
                "method": "click", "arguments": {"x": 5, "y": 6},
                "session": "race-s", "trust_seconds": 600,
            })
            self.assertEqual((status, body), (200, {"ok": False, "decision": "stopped"}))
            self.assertNotIn("race-s", self.server._trust)
        finally:
            self.server.guardian.check = original_check

    def test_stop_releases_inputs_and_denies_later_actions(self):
        action = {"method": "down", "guardian": "auto"}
        self.assertEqual(self.post("/action", action), (200, {"ok": True}))
        self.assertEqual(self.server.controller.guard.pressed, (("button", "left"),))
        self.post("/annotate", {"kind": "text", "x": 1, "y": 2, "text": "Pending"})
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", {"method": "click", "timeout": 5})
            self.wait_for_confirmation()
            self.assertEqual(self.post("/stop"), (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": False, "decision": "stopped"}))
        self.assertEqual(self.server.controller.guard.pressed, ())
        self.assertEqual(self.server.overlay.annotations, [])
        self.assertEqual(self.server.overlay.pill, {"text": "Stopped", "visible": True})
        self.assertIsNone(self.server.overlay.confirmation)
        events = len(self.server.controller.events)
        for mode in ("auto", "confirm"):
            self.assertEqual(self.post("/action", {"method": "click", "guardian": mode}),
                             (200, {"ok": False, "decision": "stopped"}))
        self.assertEqual(len(self.server.controller.events), events)

    def test_resume_restores_auto_and_confirm_actions(self):
        self.assertEqual(self.post("/stop"), (200, {"ok": True}))
        self.assertEqual(self.post("/resume"), (200, {"ok": True}))
        self.assertEqual(self.server.overlay.pill, {"text": "Ready", "visible": True})
        self.assertEqual(self.post("/action", {"method": "click", "guardian": "auto"}),
                         (200, {"ok": True}))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", {"method": "click", "timeout": 5})
            self.wait_for_confirmation()
            self.assertEqual(self.post("/guardian/decision", {"decision": "approve"}),
                             (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": True}))

    def test_shutdown_cancels_pending_action(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", {"method": "click", "timeout": 5})
            self.wait_for_confirmation()
            self.assertEqual(self.post("/shutdown"), (200, {"ok": True}))
            self.assertEqual(pending.result(timeout=5), (200, {"ok": False, "decision": "stopped"}))
        self.assertTrue(self.server.shutdown_event.wait(5))
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())


class CLITests(unittest.TestCase):
    def test_ready_and_shutdown(self):
        self.check_ready_and_shutdown([])

    def test_explicit_token(self):
        self.check_ready_and_shutdown(["--host", "127.0.0.1", "--port", "0",
                                       "--token", "test-token"], expected_token="test-token")

    def check_ready_and_shutdown(self, args, expected_token=None):
        with subprocess.Popen([sys.executable, "-m", "companion.main", "--headless", "--dry-run", *args],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              encoding="utf-8") as process:
            lines = queue.Queue()
            reader = threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True)
            reader.start()
            try:
                ready = json.loads(lines.get(timeout=10))
                self.assertTrue(ready["ready"])
                self.assertEqual(ready["pid"], process.pid)
                self.assertGreater(ready["port"], 0)
                if expected_token is None:
                    self.assertEqual(len(bytes.fromhex(ready["token"])), 32)
                else:
                    self.assertEqual(ready["token"], expected_token)
                status, health = request(ready["port"], "/health", method="GET")
                self.assertEqual(status, 200)
                self.assertTrue(health["headless"] and health["dry_run"])
                self.assertEqual(request(ready["port"], "/shutdown", token=ready["token"]),
                                 (200, {"ok": True}))
                stdout, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, stderr)
                self.assertEqual(stdout, "")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)


class CaptureMaxDimensionTests(unittest.TestCase):
    def test_max_dimension_downsamples_and_reports_effective_scale(self):
        from companion.capture import capture
        desktop = (0, 0, 1280, 720)
        with patch("companion.capture.desktop_bounds", return_value=desktop), \
                patch("companion.capture._grab_rgb", return_value=Image.new("RGB", desktop[2:])):
            result = capture(scale=1.0, format="jpeg", quality=60, max_dimension=320)
        self.assertLessEqual(max(result["width"], result["height"]), 320)
        self.assertEqual((result["width"], result["height"]), (320, 180))
        self.assertEqual(result["source"], {"width": 1280, "height": 720})
        self.assertEqual(result["scale"], .25)
        with self.assertRaises(ValueError):
            capture(max_dimension=16)

    def test_coordinate_click_and_double_click_restore_user_cursor(self):
        from companion.executor import InputController
        ctrl = InputController(dry_run=False)
        moves = []
        clicks = []
        with patch("companion.executor._cursor_pos", side_effect=[(123, 456), (700, 500)]), \
                patch.object(ctrl, "move", side_effect=lambda x, y: moves.append((x, y))), \
                patch.object(ctrl, "_click_in_place", side_effect=lambda b: clicks.append(b)):
            ctrl.click("left", 700, 500)
            self.assertEqual(moves, [(700, 500), (123, 456)])
            self.assertEqual(clicks, ["left"])

        # If the user physically moved their mouse during the settle window, do NOT yank it back.
        moves.clear()
        clicks.clear()
        with patch("companion.executor._cursor_pos", side_effect=[(123, 456), (300, 300)]), \
                patch.object(ctrl, "move", side_effect=lambda x, y: moves.append((x, y))), \
                patch.object(ctrl, "_click_in_place", side_effect=lambda b: clicks.append(b)):
            ctrl.double_click("left", 800, 600)
            self.assertEqual(moves, [(800, 600)])
            self.assertEqual(clicks, ["left", "left"])


if __name__ == "__main__":
    unittest.main()
