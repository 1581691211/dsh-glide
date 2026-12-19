import ctypes
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion.executor import GLIDE_EXTRA_INFO, INPUT, InputController
from companion.hooks import (LLKHF_INJECTED, LLMHF_INJECTED, VK_ESCAPE,
                             WH_KEYBOARD_LL, WH_MOUSE_LL, WM_MOUSEMOVE, WM_QUIT,
                             PhysicalInputMonitor, Win32InputHooks)
from companion.scheduler import ActionScheduler, SchedulerBusy, StaleGeneration
from companion.session import AuthorityUnavailable, SessionAuthority


class AuthorityTests(unittest.TestCase):
    def test_generation_and_cancellation_events(self):
        authority = SessionAuthority()
        self.assertEqual(authority.state, "ready")
        for change, state, reason in (
                (lambda: authority.set_owner("one"), "ready", "owner_change"),
                (lambda: authority.pause("physical_takeover"), "paused", "physical_takeover"),
                (authority.resume, "ready", "resume"),
                (lambda: authority.stop("double_esc"), "stopped", "double_esc"),
                (authority.resume, "ready", "resume"),
                (lambda: authority.set_owner("two"), "ready", "owner_change"),
                (authority.block, "blocked", "blocked")):
            generation, event = authority.generation, authority.cancel_event
            self.assertEqual(change(), generation + 1)
            self.assertTrue(event.is_set())
            self.assertIsNot(event, authority.cancel_event)
            self.assertEqual(authority.cancel_event.is_set(), state in {"paused", "stopped", "blocked"})
            self.assertEqual((authority.state, authority.last_reason), (state, reason))
        self.assertEqual(authority.owner_session, "two")
        generation = authority.generation
        self.assertEqual(authority.set_owner("two"), generation)
        with self.assertRaises(StaleGeneration):
            authority.transition("executing", expected_generation=generation - 1)

    def test_activity_and_stop_priority(self):
        authority = SessionAuthority()
        generation = authority.generation
        for state in ("observing", "executing", "reviewing", "ready"):
            authority.transition(state, expected_generation=generation)
            self.assertEqual(authority.state, state)
            self.assertEqual(authority.generation, generation)
        authority.stop("double_esc")
        authority.pause("physical_takeover")
        self.assertEqual((authority.state, authority.last_reason), ("stopped", "double_esc"))
        with self.assertRaises(AuthorityUnavailable):
            authority.transition("ready", expected_generation=authority.generation)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.authority = SessionAuthority()
        self.authority.set_owner("one")
        self.scheduler = ActionScheduler(self.authority)

    def wait_for_receipt(self, command_id):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            receipt = self.authority.get_receipt(command_id)
            if receipt is not None:
                return receipt
            time.sleep(0.001)
        self.fail(f"No receipt for {command_id}")

    def test_in_progress_and_completed_duplicates(self):
        started, release = threading.Event(), threading.Event()
        calls = []

        def action(cancel):
            calls.append(cancel)
            started.set()
            self.assertTrue(release.wait(3))
            return "result"

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.scheduler.execute, "one", action, command_id="same")
            try:
                self.assertTrue(started.wait(3))
                duplicate = self.scheduler.execute("one", action, command_id="same")
                self.assertEqual(duplicate.status, "in_progress")
                self.assertEqual(self.scheduler.in_flight, duplicate)
                self.assertEqual(self.authority.state, "executing")
            finally:
                release.set()
            completed = pending.result(3)
        self.assertEqual((completed.status, completed.result), ("completed", "result"))
        self.authority.pause()
        self.authority.resume()
        self.assertEqual(self.scheduler.execute("one", action, command_id="same"), completed)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(self.scheduler.in_flight)
        self.assertEqual(self.authority.state, "ready")

    def test_duplicate_of_initial_owner_claim_returns_original_receipt(self):
        authority = SessionAuthority()
        scheduler = ActionScheduler(authority)
        callback = Mock(return_value="done")
        expected = authority.generation
        receipt = scheduler.execute("one", callback, expected_generation=expected, command_id="first")
        self.assertEqual(receipt.generation, expected + 1)
        self.assertEqual(scheduler.execute("one", callback, expected_generation=expected, command_id="first"), receipt)
        with self.assertRaises(StaleGeneration):
            scheduler.execute("one", callback, expected_generation=expected, command_id="new")
        callback.assert_called_once()

    def test_batch_and_direct_actions_share_lane(self):
        entered, release = threading.Event(), threading.Event()
        steps = []

        def first(cancel):
            steps.append("batch-first")
            entered.set()
            self.assertTrue(release.wait(3))

        def second(cancel):
            steps.append("batch-second")

        def direct(cancel):
            steps.append("direct")

        with ThreadPoolExecutor(max_workers=2) as pool:
            batch = pool.submit(self.scheduler.execute_batch, "one", [first, second], command_id="batch")
            try:
                self.assertTrue(entered.wait(3))
                other = pool.submit(self.scheduler.execute, "one", direct, command_id="direct")
                self.assertEqual(self.wait_for_receipt("direct").status, "in_progress")
                self.assertEqual(self.scheduler.execute("one", direct, command_id="direct").status, "in_progress")
                with self.assertRaises(SchedulerBusy):
                    self.scheduler.execute("two", direct, command_id="other-session")
                self.assertEqual(steps, ["batch-first"])
            finally:
                release.set()
            self.assertEqual(batch.result(3).status, "completed")
            self.assertEqual(other.result(3).status, "completed")
        self.assertEqual(steps, ["batch-first", "batch-second", "direct"])
        with self.assertRaises(SchedulerBusy):
            self.scheduler.execute("two", direct)
        self.authority.set_owner("two")
        self.assertEqual(self.scheduler.execute("two", direct).status, "completed")

    def test_stop_invalidates_queued_work_and_late_completion(self):
        entered, release = threading.Event(), threading.Event()
        generation = self.authority.generation
        later = Mock()

        def first(cancel):
            entered.set()
            self.assertTrue(cancel.wait(3))
            self.assertTrue(release.wait(3))

        with ThreadPoolExecutor(max_workers=2) as pool:
            batch = pool.submit(self.scheduler.execute_batch, "one", [first, later],
                                expected_generation=generation, command_id="batch")
            try:
                self.assertTrue(entered.wait(3))
                queued = pool.submit(self.scheduler.execute, "one", later,
                                     expected_generation=generation, command_id="queued")
                self.wait_for_receipt("queued")
                self.authority.stop("double_esc")
                self.assertEqual(queued.result(3).status, "cancelled")
                self.assertIsNotNone(self.scheduler.in_flight)
                with self.assertRaises(AuthorityUnavailable):
                    self.scheduler.execute("one", later)
                self.authority.resume()
                with self.assertRaises(StaleGeneration):
                    self.scheduler.execute("one", later, expected_generation=generation)
                self.authority.transition("observing", expected_generation=self.authority.generation)
            finally:
                release.set()
            self.assertEqual(batch.result(3).status, "unknown_effect")
        later.assert_not_called()
        self.assertEqual(self.authority.state, "observing")
        self.assertIsNone(self.scheduler.in_flight)

    def test_deadline_and_failed_command_receipts(self):
        callback = Mock(side_effect=RuntimeError("uncertain effect"))
        expired = self.scheduler.execute("one", callback, command_id="expired", deadline=time.monotonic() - 1)
        self.assertEqual(expired.status, "expired")
        callback.assert_not_called()
        failed = self.scheduler.execute("one", callback, command_id="failed")
        self.assertEqual(failed.status, "unknown_effect")
        self.assertIn("uncertain effect", failed.error)
        self.assertEqual(self.scheduler.execute("one", callback, command_id="failed"), failed)
        callback.assert_called_once()

    def test_receipt_lru_is_bounded(self):
        callback = Mock(return_value=True)
        for index in range(256):
            self.scheduler.execute("one", callback, command_id=str(index))
        self.scheduler.execute("one", callback, command_id="0")
        self.scheduler.execute("one", callback, command_id="256")
        self.assertEqual(len(self.authority.receipts), 256)
        self.assertIn("0", self.authority.receipts)
        self.assertNotIn("1", self.authority.receipts)
        self.assertEqual(callback.call_count, 257)


class InjectionMarkerTests(unittest.TestCase):
    def test_all_sendinput_paths_mark_mouse_and_keyboard(self):
        controller = InputController(dry_run=True)
        # Exercise the actual move normalization/SendInput path with a fake API.
        controller.dry_run = False
        events = []

        def send(count, pointer, size):
            self.assertEqual((count, size), (1, ctypes.sizeof(INPUT)))
            events.append(INPUT.from_buffer_copy(ctypes.string_at(pointer, size)))
            return 1

        controller._send_input = send
        with patch("companion.executor.desktop_bounds", return_value=(-100, 0, 200, 100)):
            controller.move(0, 0)
            controller.click()
            controller.scroll(1)
            controller.hotkey(["ctrl", "a"])
            controller.type_text("A\U0001f600")
            controller.down("right")
            controller.release_all()
        self.assertEqual({event.type for event in events}, {0, 1})
        self.assertGreater(len(events), 10)
        for event in events:
            self.assertEqual((event.mi if event.type == 0 else event.ki).dwExtraInfo, GLIDE_EXTRA_INFO)
        self.assertEqual(GLIDE_EXTRA_INFO, 0x474C4944)


class PhysicalMonitorTests(unittest.TestCase):
    def setUp(self):
        self.takeover, self.stop = Mock(), Mock()
        self.monitor = PhysicalInputMonitor(self.takeover, self.stop)

    def test_esc_autorepeat_and_global_double_esc(self):
        self.monitor.keyboard_event(VK_ESCAPE, True, now=0)
        for timestamp in (0.1, 0.2, 0.3):
            self.monitor.keyboard_event(VK_ESCAPE, True, now=timestamp)
        self.stop.assert_not_called()
        self.monitor.keyboard_event(VK_ESCAPE, False, now=0.31)
        self.monitor.keyboard_event(VK_ESCAPE, True, now=0.4)
        self.stop.assert_called_once_with("double_esc")
        self.takeover.assert_not_called()

    def test_esc_outside_window(self):
        self.monitor.keyboard_event(VK_ESCAPE, True, now=0)
        self.monitor.keyboard_event(VK_ESCAPE, False, now=0.1)
        self.monitor.keyboard_event(VK_ESCAPE, True, now=0.451)
        self.stop.assert_not_called()

    def test_injected_and_marked_inputs_ignored(self):
        self.monitor.start_execution((0, 0), now=0)
        for flags, marker in ((LLKHF_INJECTED, 0), (0, GLIDE_EXTRA_INFO)):
            self.monitor.keyboard_event(VK_ESCAPE, True, flags=flags, extra_info=marker, now=0.4)
            self.monitor.keyboard_event(VK_ESCAPE, False, flags=flags, extra_info=marker, now=0.45)
        for flags, marker in ((LLMHF_INJECTED, 0), (0, GLIDE_EXTRA_INFO)):
            self.monitor.mouse_event(WM_MOUSEMOVE, 1000, 1000, flags=flags, extra_info=marker, now=0.4)
            self.monitor.mouse_event(0x0201, 1000, 1000, flags=flags, extra_info=marker, now=0.5)
        self.monitor.mouse_event(WM_MOUSEMOVE, 1001, 1000, now=0.6)
        self.takeover.assert_not_called()
        self.stop.assert_not_called()
        self.monitor.keyboard_event(VK_ESCAPE, True, now=0.7)
        self.stop.assert_not_called()
        self.takeover.assert_called_once_with("physical_takeover")

    def test_synthetic_keyup_cannot_rearm_held_esc(self):
        self.monitor.keyboard_event(VK_ESCAPE, True, now=0)
        self.monitor.keyboard_event(VK_ESCAPE, False, flags=LLKHF_INJECTED, now=0.1)
        self.monitor.keyboard_event(VK_ESCAPE, True, now=0.2)
        self.stop.assert_not_called()

    def test_mouse_grace_and_net_displacement(self):
        self.monitor.start_execution((0, 0), now=0)
        self.monitor.mouse_event(WM_MOUSEMOVE, 100, 0, now=0.2)
        for x in (140, 100, 140, 100, 147):
            self.monitor.mouse_event(WM_MOUSEMOVE, x, 0, now=0.3)
        self.takeover.assert_not_called()
        self.monitor.mouse_event(WM_MOUSEMOVE, 148, 0, now=0.4)
        self.monitor.mouse_event(WM_MOUSEMOVE, 300, 0, now=0.5)
        self.takeover.assert_called_once_with("physical_takeover")

    def test_click_and_key_takeover_immediate_only_while_executing(self):
        self.monitor.keyboard_event(0x41, True, now=0)
        self.monitor.mouse_event(0x0201, 0, 0, now=0)
        self.takeover.assert_not_called()
        self.monitor.start_execution(now=0)
        self.monitor.keyboard_event(0x41, True, now=0.01)
        self.takeover.assert_called_once_with("physical_takeover")
        self.monitor.start_execution(now=1)
        self.monitor.mouse_event(0x0204, 0, 0, now=1.01)
        self.assertEqual(self.takeover.call_count, 2)
        self.monitor.end_execution()
        self.monitor.keyboard_event(0x42, True, now=2)
        self.assertEqual(self.takeover.call_count, 2)

    def test_takeover_disabled_ignores_mouse_and_keys_but_keeps_double_esc(self):
        takeover, stop = Mock(), Mock()
        mon = PhysicalInputMonitor(takeover, stop, takeover_enabled=False)
        mon.start_execution((0, 0), now=0)
        mon.mouse_event(WM_MOUSEMOVE, 400, 400, now=0.5)
        mon.mouse_event(0x0201, 400, 400, now=0.6)
        mon.keyboard_event(0x41, True, now=0.7)
        takeover.assert_not_called()
        stop.assert_not_called()
        mon.keyboard_event(VK_ESCAPE, True, now=1.0)
        mon.keyboard_event(VK_ESCAPE, False, now=1.05)
        mon.keyboard_event(VK_ESCAPE, True, now=1.2)
        stop.assert_called_once_with("double_esc")
        takeover.assert_not_called()


class HookLifecycleTests(unittest.TestCase):
    def test_disabled_and_headless_do_not_load_win32(self):
        with patch("companion.hooks.ctypes.WinDLL") as dll:
            for options in ({"enabled": False}, {"headless": True}):
                hooks = Win32InputHooks(Mock(), **options)
                self.assertFalse(hooks.start())
                self.assertFalse(hooks.running)
                hooks.stop()
            dll.assert_not_called()

    def test_install_and_teardown_with_mocked_win32(self):
        quit_message = threading.Event()
        user = SimpleNamespace(
            SetWindowsHookExW=Mock(side_effect=[11, 12]), UnhookWindowsHookEx=Mock(return_value=1),
            CallNextHookEx=Mock(return_value=0), PeekMessageW=Mock(return_value=0),
            GetMessageW=Mock(side_effect=lambda *args: 0 if quit_message.wait(3) else -1),
            PostThreadMessageW=Mock(side_effect=lambda *args: quit_message.set() or 1))
        kernel = SimpleNamespace(GetModuleHandleW=Mock(return_value=1), GetCurrentThreadId=Mock(return_value=123))
        with patch("companion.hooks.ctypes.WinDLL", side_effect=lambda name, **kwargs: user if name == "user32" else kernel):
            hooks = Win32InputHooks(Mock())
            try:
                self.assertTrue(hooks.start())
                self.assertTrue(hooks.running)
                self.assertTrue(hooks.start())
            finally:
                hooks.stop()
            self.assertFalse(hooks.running)
            hooks.stop()
        self.assertEqual([call.args[0] for call in user.SetWindowsHookExW.call_args_list],
                         [WH_KEYBOARD_LL, WH_MOUSE_LL])
        self.assertEqual([call.args[0] for call in user.UnhookWindowsHookEx.call_args_list], [12, 11])
        user.PostThreadMessageW.assert_called_once_with(123, WM_QUIT, 0, 0)

    def test_partial_installation_failure_unhooks_first_hook(self):
        user = SimpleNamespace(
            SetWindowsHookExW=Mock(side_effect=[11, 0]), UnhookWindowsHookEx=Mock(return_value=1),
            CallNextHookEx=Mock(), PeekMessageW=Mock(), GetMessageW=Mock(), PostThreadMessageW=Mock())
        kernel = SimpleNamespace(GetModuleHandleW=Mock(return_value=1), GetCurrentThreadId=Mock(return_value=123))
        with patch("companion.hooks.ctypes.WinDLL", side_effect=lambda name, **kwargs: user if name == "user32" else kernel):
            hooks = Win32InputHooks(Mock())
            with self.assertRaises(OSError):
                hooks.start()
            self.assertFalse(hooks.running)
            hooks.stop()
        user.UnhookWindowsHookEx.assert_called_once_with(11)
        user.GetMessageW.assert_not_called()


if __name__ == "__main__":
    unittest.main()
