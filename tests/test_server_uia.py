"""HTTP observation and semantic action integration with an isolated UIA backend."""

import base64
import hashlib
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from PIL import Image

from companion.server import CompanionServer
from companion.uia import UIAResult
from test_companion import request
from test_uia_observation import DESKTOP, WINDOW, FakeBackend, control


class FakeUIABackend(FakeBackend):
    def perform(self, handle, action, pattern, value, guard):
        result = super().perform(handle, action, pattern, value, guard)
        if result.fallback_point is not None:
            return UIAResult("fallback", fallback_point=result.fallback_point)
        return result


class ServerUIATests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeUIABackend(
            control(1), control(2, role="edit", name="Search", patterns=("value",)),
            control(3, name="Delete Account"), control(4, name="确认支付"),
            control(5, name="Legacy", patterns=()),
            control(6, name="Submit", role="edit", patterns=("value",)))
        self.server = CompanionServer(headless=True, dry_run=True, uia_backend=self.backend)
        self.window = WINDOW
        self.server.uia._foreground = self.server.observation._foreground = lambda: self.window
        self.server.uia._identity = self.server.observation._identity = lambda hwnd: self.window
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
        self.assertTrue(self.backend.closed.wait(1))

    def post(self, path, payload=None):
        return request(self.server.port, path, payload, self.server.token)

    def observe(self, **options):
        status, result = self.post("/observe", {"scope": "active_window", **options})
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"])
        return result

    def element(self, observation, index):
        return {"element_id": observation["elements"][index]["id"]}

    def action(self, method, arguments, **options):
        return {"method": method, "arguments": arguments, "session": "fixture",
                "trust_seconds": 60, "timeout": 2, **options}

    def approve(self, pending, decision=True):
        deadline = time.monotonic() + 2
        while not self.server.guardian.pending and time.monotonic() < deadline:
            if pending.done():
                self.fail(f"action completed without confirmation: {pending.result()}")
            time.sleep(.005)
        self.assertTrue(self.server.guardian.pending)
        self.assertEqual(self.post("/guardian/decision", {"decision": "approve" if decision else "cancel"}),
                         (200, {"ok": True}))
        return pending.result(3)

    def test_observe_auth_structure_and_disabled_uia(self):
        for endpoint in ("/observe", "/element_action"):
            self.assertEqual(request(self.server.port, endpoint)[0], 401)
        result = self.observe(scale=.5, format="png", element_limit=2)
        self.assertEqual(result["uia_status"], "ok")
        self.assertEqual(result["generation"], self.server.authority.generation)
        self.assertEqual(result["window"], WINDOW.to_dict())
        self.assertEqual(result["elements"][0]["id"], f'{result["observation_id"]}:e00')
        self.assertEqual(len(result["elements"]), 2)
        for field in ("data", "format", "width", "height", "source", "origin", "scale", "sha256"):
            self.assertEqual(result[field], result["frame"][field])
        self.assertEqual(result["sha256"], hashlib.sha256(base64.b64decode(result["data"])).hexdigest())
        self.assertEqual(result["origin"], {"x": -300, "y": 20})
        self.assertEqual(self.post("/status")[1]["uia_status"], "ok")
        with patch.object(self.backend, "iter_elements", wraps=self.backend.iter_elements) as scan:
            disabled = self.observe(uia=False)
            scan.assert_not_called()
        self.assertEqual(disabled["uia_status"], "disabled")
        self.assertEqual(disabled["elements"], [])
        with patch.object(self.server.observation, "_grab", side_effect=AssertionError("invalid request grabbed screen")):
            self.assertEqual(self.post("/observe", {"scale": 0})[0], 400)

    def test_observation_history_is_bounded(self):
        ids = [self.observe(uia=False)["observation_id"] for _ in range(10)]
        self.assertEqual(list(self.server._observations), ids[-8:])

    def test_focus_is_confirm_free_and_does_not_grant_trust(self):
        result = self.observe()
        with patch.object(self.server.guardian, "check", wraps=self.server.guardian.check) as check:
            self.assertEqual(self.post("/element_action", self.action("focus", self.element(result, 0))),
                             (200, {"ok": True, "backend": "uia"}))
            check.assert_not_called()
        self.assertEqual(self.server.overlay.cursor, (-258, 50))
        self.assertEqual(self.backend.actions, [(0, "focus", None, None)])
        self.assertEqual(self.server._trust, {})
        with ThreadPoolExecutor(max_workers=1) as pool:
            strict = self.action("focus", self.element(result, 0), trust_seconds=0)
            self.assertTrue(self.approve(pool.submit(self.post, "/element_action", strict))[1]["ok"])

    def test_invoke_set_value_and_coordinate_actions_share_trust(self):
        result = self.observe()
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = self.action("invoke", self.element(result, 0))
            self.assertTrue(self.approve(pool.submit(self.post, "/element_action", first))[1]["ok"])
        with patch.object(self.server.guardian, "check", wraps=self.server.guardian.check) as check:
            batch = {"commands": [{"kind": "element_action", "method": "set_value",
                                   "arguments": {**self.element(result, 1), "value": "你好"}},
                                  {"kind": "action", "method": "click"}],
                     "session": "fixture", "trust_seconds": 60, "timeout": 0,
                     "expected_observation": result["observation_id"]}
            status, response = self.post("/batch", batch)
            self.assertEqual((status, response["ok"], response["completed"]), (200, True, 2))
            check.assert_not_called()
        self.assertEqual(self.backend.actions, [(0, "invoke", "invoke", None), (1, "set_value", "value", "你好")])

    def test_high_risk_names_force_independent_confirmation(self):
        result = self.observe()
        with ThreadPoolExecutor(max_workers=1) as pool:
            normal = self.action("invoke", self.element(result, 0))
            self.assertTrue(self.approve(pool.submit(self.post, "/element_action", normal))[1]["ok"])
            for method, arguments in (("invoke", self.element(result, 2)),
                                      ("invoke", {"selector": {"name": "确认支付"}}),
                                      ("set_value", {**self.element(result, 5), "value": "yes"})):
                with self.subTest(method=method, arguments=arguments):
                    risky = self.action(method, arguments, guardian="confirm")
                    self.assertEqual(self.approve(pool.submit(self.post, "/element_action", risky), False),
                                     (200, {"ok": False, "decision": "cancelled"}))
                    self.assertTrue(self.approve(pool.submit(self.post, "/element_action", risky))[1]["ok"])
                    with patch.object(self.server.guardian, "check", wraps=self.server.guardian.check) as check:
                        auto = {**risky, "guardian": "auto"}
                        self.assertEqual(self.post("/element_action", auto), (200, {"ok": True, "backend": "uia"}))
                        check.assert_not_called()
        self.assertEqual(len(self.backend.actions), 7)

    def test_invoke_fallback_and_unsupported_pattern(self):
        result = self.observe()
        with patch.object(self.server.controller, "click", wraps=self.server.controller.click) as click:
            action = self.action("invoke", self.element(result, 4), guardian="auto")
            self.assertEqual(self.post("/element_action", action), (200, {"ok": True, "backend": "fallback_click"}))
            click.assert_called_once_with(button="left", x=-260, y=50)
            self.assertEqual(self.server.overlay.cursor, (-260, 50))
            action = self.action("set_value", {**self.element(result, 0), "value": "x"}, guardian="auto")
            self.assertEqual(self.post("/element_action", action)[1]["error"], "unsupported_pattern")
            click.assert_called_once()
            batch = {"guardian": "auto", "commands": [{"kind": "element_action", "method": "invoke",
                                                       "arguments": self.element(result, 4)}]}
            status, response = self.post("/batch", batch)
            self.assertEqual((status, response["backend"], response["steps"][0]["backend"]),
                             (200, "fallback_click", "fallback_click"))
            self.assertEqual(click.call_count, 2)

    def test_fallback_rejects_invalid_point_and_stop_revokes_observations(self):
        result = self.observe()
        action = self.action("invoke", self.element(result, 4), guardian="auto")
        with patch.object(self.backend, "perform", return_value=UIAResult("fallback", fallback_point=(900, 900))):
            self.assertEqual(self.post("/element_action", action)[1]["error"], "stale_target")
        self.assertEqual(list(self.server.controller.events), [])
        self.assertEqual(self.post("/stop")[0], 200)
        self.assertEqual(self.post("/resume")[0], 200)
        self.assertEqual(self.post("/element_action", action)[1]["error"], "stale_target")

    def test_stale_ambiguous_and_expected_observation_rejections(self):
        old = self.observe()
        latest = self.observe()
        stale = self.action("invoke", self.element(old, 0), guardian="auto")
        self.assertEqual(self.post("/element_action", stale)[1]["error"], "stale_target")
        batch = {"guardian": "auto", "commands": [{"kind": "action", "method": "click"}]}
        for expected in (old["observation_id"], "unknown"):
            result = self.post("/batch", {**batch, "expected_observation": expected})[1]
            self.assertEqual((result["error"], result["completed"]), ("stale_target", 0))
        self.backend.elements.append(control(20))
        ambiguous = self.action("invoke", {"selector": {"name": "Save"}}, guardian="auto")
        self.assertEqual(self.post("/element_action", ambiguous)[1]["error"], "ambiguous_target")
        self.backend.elements[0] = control(1, name="Renamed")
        stale = self.action("invoke", self.element(latest, 0), guardian="auto")
        self.assertEqual(self.post("/element_action", stale)[1]["error"], "stale_target")
        self.assertEqual(self.backend.actions, [])
        self.assertEqual(list(self.server.controller.events), [])

    def test_revalidation_after_guardian_and_scheduler_exclusion(self):
        result = self.observe()
        action = self.action("invoke", self.element(result, 0))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/element_action", action)
            deadline = time.monotonic() + 2
            while not self.server.guardian.pending and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertTrue(self.server.guardian.pending)
            self.assertEqual(self.post("/action", {"method": "click", "guardian": "auto"})[0], 409)
            self.backend.elements[0] = control(1, name="Delete Account")
            self.assertEqual(self.approve(pending)[1]["error"], "stale_target")
        self.assertEqual(self.backend.actions, [])

    def test_selector_without_observation_and_unavailable_worker(self):
        action = self.action("invoke", {"selector": {"name": "Save"}}, guardian="auto")
        with patch("companion.server.get_foreground_window", return_value=WINDOW):
            self.assertTrue(self.post("/element_action", action)[1]["ok"])
            self.server.uia.close()
            self.assertEqual(self.post("/element_action", action)[1]["error"], "uia_unavailable")

    def test_semantic_annotate_resolves_exact_rect_and_places_label_cleanly(self):
        status, obs = self.post("/observe", {"scale": 0.5, "uia": True})
        self.assertEqual(status, 200)
        elem = obs["elements"][0]
        ex, ey, ew, eh = elem["rect_px"]

        status, res = self.post("/annotate", {"kind": "box", "element_id": elem["id"], "color": "#22d3ee"})
        self.assertEqual((status, res), (200, {"ok": True}))
        status, res = self.post("/annotate", {"kind": "text", "element_id": elem["id"], "text": "Target", "color": "#22d3ee"})
        self.assertEqual((status, res), (200, {"ok": True}))

        self.assertEqual(len(self.server.overlay.annotations), 2)
        box_ann, text_ann = self.server.overlay.annotations
        self.assertEqual((box_ann["x"], box_ann["y"], box_ann["width"], box_ann["height"]), (ex, ey, ew, eh))
        expected_ty = ey - 28 if ey >= 32 else ey + eh + 6
        self.assertEqual((text_ann["x"], text_ann["y"]), (ex, expected_ty))

        bad_status, _ = self.post("/annotate", {"kind": "box", "element_id": "obs999:e99"})
        self.assertEqual(bad_status, 400)


if __name__ == "__main__":
    unittest.main()
