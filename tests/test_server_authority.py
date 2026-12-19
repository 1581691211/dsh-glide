import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from companion.hooks import VK_ESCAPE
from companion.layered import LayeredDesktop, LayeredWindow
from companion.overlay import Overlay
from companion.server import CompanionServer
from test_companion import request


class ServerAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.server = CompanionServer(headless=True, dry_run=True, allow_test_approval=False)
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

    def state(self):
        status, body = request(self.server.port, "/state", method="GET", token=self.server.token)
        self.assertEqual(status, 200)
        return body

    def wait_for_confirmation(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.server.guardian.pending:
                return self.server.overlay.confirmation["id"]
            time.sleep(0.005)
        self.fail("no pending confirmation")

    def test_action_and_batch_share_single_writer(self):
        action = {"method": "click", "guardian": "auto", "session": "one"}
        batch = {"commands": [{"kind": "action", "method": "click"}],
                 "guardian": "auto", "session": "one"}
        for first, second in (("/action", "/batch"), ("/batch", "/action")):
            with self.subTest(first=first):
                bodies = {"/action": action, "/batch": batch}
                entered, release = threading.Event(), threading.Event()
                original = self.server.controller.execute

                def blocked(method, arguments):
                    entered.set()
                    self.assertTrue(release.wait(5))
                    original(method, arguments)

                with patch.object(self.server.controller, "execute", side_effect=blocked) as execute:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pending = pool.submit(self.post, first, bodies[first])
                        try:
                            self.assertTrue(entered.wait(5))
                            self.assertEqual(self.state()["state"], "executing")
                            self.assertIsNotNone(self.state()["in_flight"])
                            self.assertEqual(self.post(second, bodies[second])[0], 409)
                            self.assertEqual(self.post(second, {**bodies[second], "session": "two"})[0], 409)
                            self.assertEqual(execute.call_count, 1)
                        finally:
                            release.set()
                        self.assertEqual(pending.result(5)[0], 200)
                self.assertIsNone(self.state()["in_flight"])
                self.assertEqual(self.post(second, bodies[second])[0], 200)

    def test_duplicate_ids_and_stale_generation(self):
        initial = self.state()["generation"]
        action = {"method": "click", "session": "one", "command_id": "click",
                  "expected_generation": initial, "timeout": 5}
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", action)
            request_id = self.wait_for_confirmation()
            self.assertEqual(self.post("/action", action)[0], 409)
            self.server.guardian._decide(request_id, True)
            first = pending.result(5)
        self.assertEqual(first[0], 200)
        self.assertEqual(first[1]["status"], "completed")
        self.assertEqual(self.post("/action", action), first)
        self.assertEqual(len(self.server.controller.events), 2)
        self.assertEqual(self.post("/action", {**action, "command_id": "stale"})[0], 409)

        batch = {"commands": [{"kind": "action", "method": "click"}], "guardian": "auto",
                 "session": "one", "command_id": "batch", "expected_generation": self.state()["generation"]}
        result = self.post("/batch", batch)
        self.assertEqual(result[0], 200)
        self.assertEqual(result[1]["completed"], 1)
        self.assertEqual(self.post("/batch", batch), result)
        self.assertEqual(len(self.server.controller.events), 4)
        self.assertEqual(self.post("/resume"), (200, {"ok": True}))
        self.assertEqual(self.post("/batch", batch), result)
        self.assertEqual(self.post("/batch", {**batch, "command_id": "stale-batch"})[0], 409)

    def test_failed_receipt_is_replayed_without_reexecuting(self):
        body = {"method": "click", "guardian": "auto", "command_id": "failed"}
        with patch.object(self.server.controller, "execute", side_effect=OSError("send failed")) as execute:
            first = self.post("/action", body)
            self.assertEqual(first[0], 500)
            self.assertEqual(first[1]["status"], "unknown_effect")
            self.assertEqual(self.post("/action", body), first)
            execute.assert_called_once()

    def test_http_approval_is_test_only_and_cancel_remains_available(self):
        action = {"method": "click", "timeout": 5}
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/action", action)
            request_id = self.wait_for_confirmation()
            self.assertEqual(self.state()["state"], "reviewing")
            self.assertEqual(self.post("/guardian/decision", {"decision": "approve"})[0], 403)
            self.assertEqual(len(self.server.controller.events), 0)
            self.assertEqual(self.post("/guardian/decision", {"decision": "cancel"}), (200, {"ok": True}))
            self.assertEqual(pending.result(5), (200, {"ok": False, "decision": "cancelled"}))
            pending = pool.submit(self.post, "/action", action)
            next_id = self.wait_for_confirmation()
            self.assertFalse(self.server.guardian._decide(request_id, True))
            self.server.monitor.keyboard_event(0x41, True)
            self.assertEqual(self.state()["state"], "reviewing")
            self.assertTrue(self.server.guardian._decide(next_id, True))
            self.assertEqual(pending.result(5), (200, {"ok": True}))

    def test_high_risk_actions_require_independent_approval(self):
        policy = {"session": "risk", "trust_seconds": 60, "timeout": 5}
        with ThreadPoolExecutor(max_workers=1) as pool:
            click = {**policy, "method": "click", "arguments": {"x": 1, "y": 2}}
            pending = pool.submit(self.post, "/action", click)
            self.server.guardian._decide(self.wait_for_confirmation(), True)
            self.assertEqual(pending.result(5), (200, {"ok": True}))
            self.assertEqual(self.post("/action", click), (200, {"ok": True}))
            for method, arguments in (
                    ("selection", {"operation": "cut"}),
                    ("hotkey", {"keys": ["shift", "DELETE"]}),
                    ("hotkey", {"keys": ["ralt", "F4"]}),
                    ("hotkey", {"keys": ["control", "w"]}),
                    ("hotkey", {"keys": ["lctrl", "return"]})):
                with self.subTest(method=method, arguments=arguments):
                    action = {"method": method, "arguments": arguments}
                    events = list(self.server.controller.events)
                    pending = pool.submit(self.post, "/action", {**policy, **action})
                    self.server.guardian._decide(self.wait_for_confirmation(), False)
                    self.assertEqual(pending.result(5), (200, {"ok": False, "decision": "cancelled"}))
                    self.assertEqual(list(self.server.controller.events), events)
            batch = {**policy, "guardian": "auto", "commands": [
                {"kind": "action", "method": "hotkey", "arguments": {"keys": ["ctrl", "enter"]}}]}
            with patch.object(self.server.guardian, "check", wraps=self.server.guardian.check) as check:
                before = len(self.server.controller.events)
                self.assertEqual(self.post("/batch", batch), (200, {"ok": True, "completed": 1, "total": 1}))
                check.assert_not_called()
                self.assertEqual(len(self.server.controller.events), before + 4)

    def test_physical_takeover_pauses_batch_and_resume_revokes_generation(self):
        entered = threading.Event()
        original = self.server._stopped.wait

        def wait(timeout):
            entered.set()
            return original(timeout)

        batch = {"guardian": "auto", "commands": [{"kind": "action", "method": "down"},
                 {"kind": "wait", "ms": 60000}, {"kind": "action", "method": "click"}]}
        with patch.object(self.server._stopped, "wait", side_effect=wait):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.post, "/batch", batch)
                try:
                    self.assertTrue(entered.wait(5))
                    generation = self.state()["generation"]
                    self.server.monitor.keyboard_event(0x41, True)
                    paused = self.state()
                    self.assertEqual(paused["state"], "paused")
                    self.assertEqual(paused["generation"], generation + 1)
                    self.assertEqual(paused["last_reason"], "physical_takeover")
                    self.assertEqual(self.server.overlay.pill, {"text": "Paused · Takeover", "visible": True})
                    self.assertEqual(pending.result(5), (200, {
                        "ok": False, "decision": "paused", "completed": 1, "total": 3}))
                    self.assertEqual(self.server.controller.guard.pressed, ())
                    self.assertEqual(self.post("/action", {"method": "click", "guardian": "auto"})[0], 409)
                finally:
                    if not pending.done():
                        self.server.stop_actions()
        self.assertEqual(self.post("/resume"), (200, {"ok": True}))
        resumed = self.state()
        self.assertEqual(resumed["generation"], paused["generation"] + 1)
        self.assertEqual(resumed["state"], "ready")
        self.assertFalse(resumed["hooks_active"])
        self.assertEqual(self.post("/status"), (200, resumed))
        self.assertEqual(request(self.server.port, "/status")[0], 401)
        self.assertEqual(self.post("/action", {"method": "click", "guardian": "auto",
                                             "expected_generation": generation})[0], 409)
        self.server.monitor.keyboard_event(VK_ESCAPE, True, now=1)
        self.server.monitor.keyboard_event(VK_ESCAPE, False, now=1.1)
        self.server.monitor.keyboard_event(VK_ESCAPE, True, now=1.2)
        self.assertEqual(self.state()["state"], "stopped")
        self.assertEqual(self.server.overlay.pill["text"], "Stopped · Double-Esc")
        self.assertEqual(self.post("/observe", {"scale": 0.25}), (200, {"ok": False, "decision": "stopped"}))
        self.assertEqual(self.post("/annotate", {"kind": "box", "x": 1, "y": 2, "width": 10, "height": 10}),
                         (200, {"ok": False, "decision": "stopped"}))
        self.assertEqual(self.post("/target_window", {"bounds": [0, 0, 100, 100]}),
                         (200, {"ok": False, "decision": "stopped"}))
        self.assertEqual(self.post("/cursor/move", {"x": 10, "y": 20}),
                         (200, {"ok": False, "decision": "stopped"}))
        self.assertEqual(self.post("/windows"), (200, {"ok": False, "decision": "stopped"}))
        self.assertEqual(self.post("/capture"), (200, {"ok": False, "decision": "stopped"}))

    def test_resume_cannot_rearm_an_in_flight_stopped_command(self):
        started, release = threading.Event(), threading.Event()

        def blocked_capture(**kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return {"sha256": "frame"}

        batch = {"commands": [], "guardian": "auto", "observe_after": True,
                 "command_id": "blocked"}
        with patch("companion.server.wait_for_frame", side_effect=blocked_capture):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.post, "/batch", batch)
                try:
                    self.assertTrue(started.wait(5))
                    self.assertEqual(self.post("/stop"), (200, {"ok": True}))
                    self.assertEqual(self.post("/resume")[0], 409)
                    self.assertIsNotNone(self.state()["in_flight"])
                finally:
                    release.set()
                terminal = pending.result(5)
        self.assertEqual(terminal[1]["status"], "unknown_effect")
        self.assertEqual(self.post("/resume"), (200, {"ok": True}))
        self.assertEqual(self.post("/batch", batch), terminal)

    def test_p0_batch_deadline_aborts_before_late_paste(self):
        status, body = self.post("/batch", {
            "guardian": "auto",
            "deadline_ms": 30,
            "commands": [
                {"kind": "wait", "ms": 200},
                {"kind": "action", "method": "paste_text", "arguments": {"text": "MOCK_ONLY"}},
            ],
        })
        self.assertEqual(status, 200)
        self.assertEqual(body["ok"], False)
        self.assertEqual(body["decision"], "timeout")
        self.assertEqual(body["completed"], 0)
        self.assertFalse(any(ev[0] == "paste_text" for ev in self.server.controller.events))

    def test_p1_get_state_requires_auth_and_session_handoff_releases_held_buttons(self):
        unauth_status, _ = request(self.server.port, "/state", method="GET")
        self.assertEqual(unauth_status, 401)
        self.assertEqual(self.post("/action", {"method": "down", "guardian": "auto", "session": "sx"}),
                         (200, {"ok": True}))
        self.assertEqual(self.server.controller.guard.pressed, (("button", "left"),))
        self.assertEqual(self.post("/action", {"method": "move", "arguments": {"x": 5, "y": 6},
                                               "guardian": "auto", "session": "sy"}),
                         (200, {"ok": True}))
        self.assertEqual(self.server.controller.guard.pressed, ())

    def test_p1_inflight_observe_revoked_by_stop_does_not_leak_screenshot(self):
        started, release = threading.Event(), threading.Event()
        orig_observe = self.server.observation.observe

        def blocking_observe(**kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return orig_observe(**kwargs)

        with patch.object(self.server.observation, "observe", side_effect=blocking_observe):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.post, "/observe", {"scale": 0.25, "uia": False})
                self.assertTrue(started.wait(5))
                self.assertEqual(self.post("/stop"), (200, {"ok": True}))
                release.set()
                status, body = pending.result(timeout=5)
        self.assertEqual((status, body), (200, {"ok": False, "decision": "stopped"}))

    def test_non_destructive_move_scroll_copy_skip_confirm_when_trust_enabled(self):
        # With default trust window (>0), pure navigation/read actions run smoothly
        # without prompting, while clicks still ask once and high-risk still asks.
        for payload in (
            {"method": "move", "arguments": {"x": 120, "y": 240}, "session": "ux", "trust_seconds": 300},
            {"method": "scroll", "arguments": {"amount": -3, "horizontal": False}, "session": "ux", "trust_seconds": 300},
            {"method": "selection", "arguments": {"operation": "copy"}, "session": "ux", "trust_seconds": 300},
        ):
            with self.subTest(method=payload["method"]):
                self.assertEqual(self.post("/action", payload), (200, {"ok": True}))
                self.assertFalse(self.server.guardian.pending)
        self.assertEqual(self.server.overlay.cursor, (120, 240))


class LocalApprovalTests(unittest.TestCase):
    def test_guardian_window_rejects_injected_mouse_and_keyboard_messages(self):
        desktop = Mock()
        desktop._windows = {}
        click, key = Mock(), Mock()
        window = LayeredWindow(desktop, on_click=click, on_key=key, require_local_input=True)
        window.hit_rects = {"confirm": (0, 0, 10, 10)}
        desktop.local_input.side_effect = [True, False, False, True, True, True]
        window.message(0x0201, 0, 0)
        window.message(0x0202, 0, 0)
        window.message(0x0101, 0x0D, 0)
        click.assert_not_called()
        key.assert_not_called()
        window.message(0x0201, 0, 0)
        window.message(0x0202, 0, 0)
        window.message(0x0101, 0x0D, 0)
        click.assert_called_once_with("confirm")
        key.assert_called_once_with("enter")

    def test_input_message_source_rejects_injected_and_unknown_origin(self):
        desktop = LayeredDesktop.__new__(LayeredDesktop)
        for device, origin, expected in ((1, 1, True), (0, 1, False),
                                         (2, 2, False), (2, 4, False), (2, 0, False)):
            with self.subTest(device=device, origin=origin):
                def source(pointer):
                    pointer._obj.device_type = device
                    pointer._obj.origin_id = origin
                    return True
                desktop._get_input_source = source
                self.assertEqual(desktop.local_input(), expected)
        desktop._get_input_source = Mock(return_value=False)
        self.assertFalse(desktop.local_input())

    def test_gui_hooks_start_and_stop_with_server_lifecycle(self):
        with patch("companion.server.Overlay", return_value=Overlay(headless=True)), \
                patch("companion.server.Win32InputHooks") as hooks:
            server = CompanionServer(headless=False, dry_run=True)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                self.assertFalse(server.allow_test_approval)
                hooks.assert_called_once_with(server.monitor, enabled=True, headless=False)
                hooks.return_value.start.assert_called_once_with()
                server.request_shutdown()
                hooks.return_value.stop.assert_called_once_with()
            finally:
                try:
                    if not server.shutdown_event.is_set():
                        server.request_shutdown()
                finally:
                    thread.join(timeout=5)
                    server.server_close()
            self.assertEqual(hooks.return_value.stop.call_count, 2)


if __name__ == "__main__":
    unittest.main()
