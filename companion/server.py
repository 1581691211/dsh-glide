"""Loopback HTTP API for the desktop companion."""

import hmac
import inspect
import json
import os
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .capture import _capture_settings, capture, integer, number, wait_for_frame
from .executor import InputController, InputStopped
from .hooks import PhysicalInputMonitor, Win32InputHooks
from .observation import (FrameStore, ObservationService, _window_selector, activate_window,
                          get_foreground_window, list_windows)
from .overlay import ChoiceManager, Guardian, GuardianBusy, Overlay, cursor_duration
from .scheduler import ActionScheduler, SchedulerBusy
from .session import AuthorityUnavailable, SessionAuthority, StaleGeneration
from .uia import UIAWorker
from .voice import VoiceBusy, VoiceCancelled, VoiceEngine, VoiceIdle


ACTION_METHODS = frozenset({
    "move", "down", "up", "click", "double_click", "scroll", "type_text",
    "hotkey", "selection", "paste_text",
})
WINDOW_BOUND_METHODS = frozenset({
    "type_text", "paste_text", "hotkey", "selection",
    "click", "double_click", "down", "up",
})
MAX_BODY_BYTES = 64 * 1024
MAX_BATCH_COMMANDS = 64
MAX_BATCH_WAIT_MS = 120_000


class CommandReceiptError(RuntimeError):
    def __init__(self, http_status, receipt, message):
        super().__init__(message)
        self.http_status = http_status
        self.payload = {"ok": False, "error": message, "command_id": receipt.command_id,
                        "generation": receipt.generation, "status": receipt.status}


def _action_summary(method, arguments, x, y):
    point = f"({x}, {y})"
    if method == "move":
        return f"Move {point}"
    if method in ("click", "double_click", "down", "up"):
        label = {"click": "Click", "double_click": "Double click",
                 "down": "Press", "up": "Release"}[method]
        return f"{label} {arguments.get('button', 'left')} {point}"
    if method == "scroll":
        direction = "horizontal" if arguments.get("horizontal") else "vertical"
        return f"Scroll {direction} {arguments['amount']} {point}"
    if method == "hotkey":
        keys = arguments["keys"]
        if isinstance(keys, (list, tuple)):
            keys = "+".join(str(key).upper() for key in keys)
        return f"Hotkey {keys}"
    if method in ("type_text", "paste_text"):
        text = str(arguments["text"])
        label = "Paste" if method == "paste_text" else "Type"
        return f"{label} text ({len(text)} chars): {text[:60]}{'…' if len(text) > 60 else ''}"
    return f"Selection {arguments['operation']}"


def _validate_action_policy(guardian, timeout, trust_seconds, session):
    if guardian not in ("confirm", "auto"):
        raise ValueError("guardian must be confirm or auto")
    number(timeout, "timeout", 0, 300)
    number(trust_seconds, "trust_seconds", 0, 3600)
    if session is not None and not isinstance(session, str):
        raise ValueError("session must be a string")


def _is_high_risk(method, arguments):
    if method == "selection":
        return arguments.get("operation") == "cut"
    if method != "hotkey":
        return False
    keys = arguments.get("keys")
    if not isinstance(keys, (list, tuple)):
        return False
    aliases = {"control": "ctrl", "lctrl": "ctrl", "rctrl": "ctrl",
               "lalt": "alt", "ralt": "alt", "return": "enter"}
    keys = {aliases.get(key.lower(), key.lower()) for key in keys if isinstance(key, str)}
    return any(combo <= keys for combo in ({"delete"}, {"alt", "f4"},
                                            {"ctrl", "w"}, {"ctrl", "enter"},
                                            {"ctrl", "x"}))


def _is_non_destructive(method, arguments):
    """Navigation/read actions skip confirm unless strict per-step mode (trust_seconds=0)."""
    return method in ("move", "scroll", "focus") or (
        method == "selection" and arguments.get("operation") == "copy"
    )


def _is_high_risk_element(method, name):
    return method in ("invoke", "set_value") and any(
        keyword in name.casefold() for keyword in (
            "delete", "remove", "format", "pay", "checkout", "send", "submit",
            "uninstall", "shutdown", "删除", "清空", "付款", "支付", "购买", "发送", "提交", "卸载", "关机"))


def _element_error(status):
    if status in ("unavailable", "degraded", "closed", "busy", "starting", "disabled"):
        status = "uia_unavailable"
    if status == "stopped":
        return {"ok": False, "decision": "stopped"}
    return {"ok": False, "error": status}


def _point_in_bounds(x, y, bounds_px):
    if not bounds_px or len(bounds_px) != 4:
        return True
    bx, by, bw, bh = bounds_px
    if bw <= 0 or bh <= 0:
        return True
    return bx <= x < bx + bw and by <= y < by + bh


def _deadline_expired(deadline):
    return deadline is not None and time.monotonic() >= deadline


class CompanionServer(ThreadingHTTPServer):
    """Own a companion session. Construct on the main thread for Tk."""

    daemon_threads = False

    def __init__(self, host="127.0.0.1", port=0, token=None, *, headless=False,
                 dry_run=False, enable_hooks=True, takeover_enabled=True,
                 allow_test_approval=None, uia_backend=None):
        if host != "127.0.0.1":
            raise ValueError("the companion must bind to 127.0.0.1")
        if token is None:
            token = secrets.token_hex(32)
        if not isinstance(token, str) or not token or any(
                not 33 <= ord(character) <= 126 for character in token):
            raise ValueError("token must be nonempty printable ASCII without spaces")
        self.token = token
        self.headless = headless
        self.dry_run = dry_run
        self.allow_test_approval = bool(headless) if allow_test_approval is None else allow_test_approval
        self.shutdown_event = threading.Event()
        self._stopped = threading.Event()
        self._stop_lock = threading.RLock()
        self.authority = SessionAuthority()
        self.scheduler = ActionScheduler(self.authority)
        self.monitor = PhysicalInputMonitor(
            on_takeover=self.pause_actions,
            on_stop=self.stop_actions,
            takeover_enabled=takeover_enabled,
        )
        self.hooks = Win32InputHooks(self.monitor, enabled=enable_hooks, headless=headless)
        # Session id -> monotonic deadline the user already approved once.
        self._trust = {}
        self._trust_lock = threading.Lock()
        self._trust_generation = None
        self._observe_lock = threading.Lock()
        self._observations_lock = threading.Lock()
        self._observations = OrderedDict()
        super().__init__((host, port), CompanionHandler)
        try:
            self.frame_store = FrameStore()
            self.uia = UIAWorker(backend=uia_backend)
            self.observation = ObservationService(self.frame_store, self.uia)
            self._simulate_uia = dry_run and uia_backend is None
            self.controller = InputController(dry_run=dry_run)
            self.voice = VoiceEngine(dry_run=dry_run)
            self.overlay = Overlay(headless=headless, on_stop=self.stop_actions,
                                   audio_level=lambda: self.voice.level)
            self.guardian = Guardian(overlay=self.overlay)
            self.choices = ChoiceManager(overlay=self.overlay)
            if not headless:
                self.hooks.start()
        except Exception:
            self.server_close()
            raise

    @property
    def port(self):
        return self.server_address[1]

    def health(self):
        return {"ok": True, "pid": os.getpid(), "version": __version__,
                "dry_run": self.dry_run, "headless": self.headless}

    def status(self):
        with self.authority._condition:
            in_flight = self.scheduler.in_flight
            return {**self.health(), "state": self.authority.state,
                    "generation": self.authority.generation,
                    "owner_session": self.authority.owner_session,
                    "last_reason": self.authority.last_reason,
                    "hooks_active": self.hooks.running,
                    "uia_status": self.uia.status,
                    "in_flight": asdict(in_flight) if in_flight is not None else None}

    def observe(self, scope="desktop", region=None, scale=1.0, format="jpeg", quality=82,
                max_dimension=1280, grid="auto", uia=True, element_limit=80, include_windows=False):
        if self._stopped.is_set():
            return {"ok": False, "decision": "stopped"}
        if type(include_windows) is not bool:
            raise ValueError("include_windows must be a boolean")
        with self._observe_lock:
            generation = self.authority.generation
            observation = self.observation.observe(
                generation=generation, scope=scope, region=region, scale=scale, format=format,
                quality=quality, max_dimension=max_dimension, grid=grid, uia=uia,
                element_limit=element_limit)
            # Publish in capture order, and discard results revoked during capture.
            with self.authority._condition:
                if self._stopped.is_set() or generation != self.authority.generation:
                    return {"ok": False, "decision": "stopped"}
                with self._observations_lock:
                    self._observations[observation.observation_id] = observation
                    if len(self._observations) > 8:
                        self._observations.popitem(last=False)
        result = observation.to_dict()
        if include_windows:
            result["windows"] = list_windows()
        return {"ok": True, **result["frame"], **result}

    def _latest_observation(self):
        with self._observations_lock:
            return next(reversed(self._observations.values()), None)

    def _find_observed_element(self, element_id):
        target = element_id[1:] if isinstance(element_id, str) and element_id.startswith("@") else element_id
        with self._observations_lock:
            for obs in reversed(self._observations.values()):
                for elem in obs.elements:
                    if elem.id == target:
                        return elem
        return None

    def annotate(self, kind, x=None, y=None, width=None, height=None, text=None,
                 color="#00c8ff", element_id=None):
        if element_id is not None:
            if not isinstance(element_id, str) or not element_id:
                raise ValueError("element_id must be a nonempty string")
            elem = self._find_observed_element(element_id)
            if elem is None:
                raise ValueError(f"unknown or expired element_id {element_id}")
            ex, ey, ew, eh = elem.rect_px
            if kind == "box":
                x, y, width, height = ex, ey, ew, eh
            elif kind == "text":
                x = ex
                y = ey - 28 if ey >= 32 else ey + eh + 6
        self.overlay.annotate(kind=kind, x=x, y=y, width=width, height=height, text=text, color=color)

    def _matches_observation(self, expected):
        latest = self._latest_observation()
        return expected is None or (latest is not None and latest.observation_id == expected)

    def _schedule(self, session, callback, command_id, expected_generation, stopped_result):
        if expected_generation is not None:
            integer(expected_generation, "expected_generation")

        def execute(cancel):
            with self._stop_lock:
                if cancel.is_set() or self._stopped.is_set():
                    return stopped_result
                generation = self.scheduler.in_flight.generation
                with self._trust_lock:
                    if generation != self._trust_generation:
                        handoff = self._trust_generation is not None
                        self._trust.clear()
                        self._trust_generation = generation
                        if handoff:
                            self.controller.release_all()
                self.monitor.start_execution()
            try:
                result = callback(cancel)
                if result.get("decision") == "stopped" and self.authority.state == "paused":
                    result = {**result, "decision": "paused"}
                return result
            finally:
                self.monitor.end_execution()

        try:
            # HTTP callers historically received a busy response while another
            # request was running. Legacy sessions may hand off an idle lane;
            # generation-aware calls require the current owner.
            receipt = self.scheduler.execute(session, execute, command_id=command_id,
                                             expected_generation=expected_generation,
                                             fail_fast=True, claim_idle=expected_generation is None)
        except AuthorityUnavailable:
            # Legacy stopped requests had a successful HTTP transport with a
            # negative action decision. Generation-aware callers get a conflict.
            if command_id is None and expected_generation is None and self.authority.state == "stopped":
                return stopped_result
            raise
        if receipt.status == "in_progress":
            raise SchedulerBusy("command is already in progress")
        if receipt.error is not None:
            kind, _, message = receipt.error.partition(": ")
            if command_id is not None:
                http_status = {"ValueError": 400, "TypeError": 400, "GuardianBusy": 409}.get(kind, 500)
                raise CommandReceiptError(http_status, receipt, message)
            if kind in ("ValueError", "TypeError"):
                raise ValueError(message)
            if kind == "GuardianBusy":
                raise GuardianBusy(message)
            raise RuntimeError(receipt.error)
        result = receipt.result
        if result is None:
            result = {**stopped_result, "status": receipt.status}
        elif receipt.status != "completed" and result.get("ok"):
            result = {**result, "ok": False, "decision": "stopped", "status": receipt.status}
        if command_id is not None:
            return {**result, "command_id": receipt.command_id,
                    "generation": receipt.generation, "status": receipt.status}
        return result

    def action(self, method, arguments=None, guardian="confirm", timeout=30,
               trust_seconds=0, session=None, speed=None, command_id=None,
               expected_generation=None):
        _validate_action_policy(guardian, timeout, trust_seconds, session)
        return self._schedule(session or "", lambda cancel: self._action(
            method, arguments, guardian, timeout, trust_seconds, session or "", speed, cancel=cancel),
            command_id, expected_generation, {"ok": False, "decision": "stopped"})

    def _action(self, method, arguments=None, guardian="confirm", timeout=30,
                trust_seconds=0, session="", speed=None, *, cancel, bound_window=None,
                deadline=None):
        if not isinstance(method, str) or method not in ACTION_METHODS:
            raise ValueError("unknown action method")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        cursor_duration(speed)
        if method == "move" and "speed" in arguments:
            arguments = arguments.copy()
            speed = arguments.pop("speed")
            cursor_duration(speed)
        action = getattr(self.controller, method)
        inspect.signature(action).bind(**arguments)

        if cancel.is_set() or self._stopped.is_set():
            return {"ok": False, "decision": "stopped"}
        if _deadline_expired(deadline):
            return {"ok": False, "decision": "timeout"}
        x_arg, y_arg = arguments.get("x"), arguments.get("y")
        high_risk = guardian == "confirm" and _is_high_risk(method, arguments)
        non_destructive = _is_non_destructive(method, arguments)
        refusal = self._authorize_action(
            guardian, timeout, trust_seconds, session, speed, cancel, high_risk, non_destructive,
            x_arg, y_arg, lambda x, y: _action_summary(method, arguments, x, y),
            deadline=deadline)
        if refusal is not None:
            return refusal

        try:
            if not self._wait_for_cursor_glide(x_arg, y_arg, speed, cancel, deadline=deadline):
                return {"ok": False, "decision": "stopped"}
            if cancel.is_set() or self._stopped.is_set():
                raise InputStopped("input stopped")
            if _deadline_expired(deadline):
                return {"ok": False, "decision": "timeout"}
            if not self.dry_run and bound_window is not None and method in WINDOW_BOUND_METHODS:
                current_fg = get_foreground_window()
                if current_fg is None or current_fg.key != bound_window.key:
                    return _element_error("stale_target")
                if x_arg is not None and y_arg is not None:
                    bounds = getattr(current_fg, "bounds_px", None) or getattr(bound_window, "bounds_px", None)
                    if not _point_in_bounds(x_arg, y_arg, bounds):
                        return {**_element_error("stale_target"), "reason": "target_outside_window"}
            self._highlight_active_window(bound_window)
            self.controller.execute(action, arguments)
            if method in ("click", "double_click", "mouse_down"):
                self.overlay.pulse_cursor()
        except InputStopped:
            return {"ok": False, "decision": "stopped"}
        return {"ok": True}

    def _highlight_active_window(self, window=None):
        """Frame the target window with a glowing yellow click-through border."""
        try:
            if window is None:
                if self.dry_run:
                    return
                window = get_foreground_window()
            if window is None:
                return
            pid = window.get("pid") if isinstance(window, dict) else getattr(window, "pid", None)
            if pid == os.getpid():
                return
            bounds = window.get("bounds_px") if isinstance(window, dict) else getattr(window, "bounds_px", None)
            if bounds and len(bounds) == 4 and bounds[2] > 0 and bounds[3] > 0:
                self.overlay.set_target_window(bounds)
        except Exception:
            pass

    def _wait_for_cursor_glide(self, x_arg, y_arg, speed, cancel, deadline=None):
        """Let the live virtual cursor finish gliding before SendInput snaps the OS pointer."""
        if self.dry_run or self.overlay.headless or x_arg is None or y_arg is None:
            return True
        duration = min(cursor_duration(speed), 0.25)
        if duration <= 0:
            return True
        glide_end = time.monotonic() + duration
        if deadline is not None:
            glide_end = min(glide_end, deadline)
        while True:
            if cancel.is_set() or self._stopped.is_set():
                return False
            remaining = glide_end - time.monotonic()
            if remaining <= 0:
                return True
            if self._stopped.wait(min(remaining, 0.015)):
                return False

    def _authorize_action(self, guardian, timeout, trust_seconds, session, speed, cancel,
                          high_risk, non_destructive, x_arg, y_arg, describe, deadline=None):
        if cancel.is_set() or self._stopped.is_set():
            return {"ok": False, "decision": "stopped"}
        if _deadline_expired(deadline):
            return {"ok": False, "decision": "timeout"}
        needs_confirm = guardian == "confirm" and (high_risk or not (non_destructive and trust_seconds > 0))
        if needs_confirm:
            # A trust window only covers low-risk actions in this generation.
            with self._trust_lock:
                trusted = not high_risk and self._trust.get(session, 0.0) >= time.monotonic()
            if not trusted:
                effective_timeout = timeout
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return {"ok": False, "decision": "timeout"}
                    effective_timeout = min(timeout, remaining)
                x, y = x_arg, y_arg
                if x is None and y is None:
                    x, y = self.overlay.cursor or (0, 0)
                integer(x, "x")
                integer(y, "y")
                check = self.guardian.check
                summary = describe(x, y)
                # Local approval itself is physical input. Suspend takeover
                # detection while reviewing; global Double-Esc remains armed.
                with self._stop_lock:
                    if cancel.is_set() or self._stopped.is_set():
                        return {"ok": False, "decision": "stopped"}
                    self.monitor.end_execution()
                    generation = self.scheduler.in_flight.generation
                    self.authority.transition("reviewing", expected_generation=generation)
                # Older guardian implementations and test doubles may still
                # expose the original three-argument signature. Bind before
                # calling so an internal TypeError cannot replay a decision.
                try:
                    inspect.signature(check).bind(x, y, effective_timeout, summary=summary, speed=speed)
                except (TypeError, ValueError):
                    try:
                        inspect.signature(check).bind(x, y, effective_timeout, summary=summary)
                    except (TypeError, ValueError):
                        decision = check(x, y, effective_timeout)
                    else:
                        decision = check(x, y, effective_timeout, summary=summary)
                else:
                    decision = check(x, y, effective_timeout, summary=summary, speed=speed)
                with self._stop_lock:
                    if cancel.is_set() or self._stopped.is_set():
                        return {"ok": False, "decision": "stopped"}
                    self.authority.transition("executing", expected_generation=generation)
                    if decision == "approved" and not _deadline_expired(deadline):
                        self.monitor.start_execution()
                if decision != "approved":
                    return {"ok": False, "decision": decision}
                if _deadline_expired(deadline):
                    return {"ok": False, "decision": "timeout"}
                if trust_seconds and not high_risk:
                    # Lock order (_stop_lock -> _trust_lock) matches stop_actions() so
                    # a concurrent emergency stop can never be overwritten by a stale
                    # approval granting a ghost trust window.
                    with self._stop_lock:
                        if cancel.is_set() or self._stopped.is_set():
                            return {"ok": False, "decision": "stopped"}
                        if _deadline_expired(deadline):
                            return {"ok": False, "decision": "timeout"}
                        with self._trust_lock:
                            self._trust[session] = time.monotonic() + trust_seconds
            elif x_arg is not None and y_arg is not None:
                integer(x_arg, "x")
                integer(y_arg, "y")
                self.overlay.move(x_arg, y_arg, speed=speed)
        elif x_arg is not None and y_arg is not None:
            integer(x_arg, "x")
            integer(y_arg, "y")
            self.overlay.move(x_arg, y_arg, speed=speed)

        if _deadline_expired(deadline):
            return {"ok": False, "decision": "timeout"}
        return None

    def element_action(self, method, arguments=None, guardian="confirm", timeout=30,
                       trust_seconds=0, session=None, speed=None, command_id=None,
                       expected_generation=None, expected_observation=None):
        _validate_action_policy(guardian, timeout, trust_seconds, session)
        return self._schedule(session or "", lambda cancel: self._element_action(
            method, arguments, guardian, timeout, trust_seconds, session or "", speed,
            cancel=cancel, expected_observation=expected_observation), command_id,
            expected_generation, {"ok": False, "decision": "stopped"})

    def _element_action(self, method, arguments=None, guardian="confirm", timeout=30,
                        trust_seconds=0, session="", speed=None, *, cancel,
                        expected_observation=None, deadline=None):
        if method not in ("focus", "invoke", "set_value"):
            raise ValueError("unknown element action method")
        if not isinstance(arguments, dict) or arguments.keys() - {"element_id", "selector", "value"}:
            raise ValueError("arguments must contain element_id or selector, and optional value")
        if ("element_id" in arguments) == ("selector" in arguments):
            raise ValueError("provide exactly one of element_id or selector")
        element_id = arguments.get("element_id")
        selector = arguments.get("selector")
        if "element_id" in arguments and (not isinstance(element_id, str) or not element_id):
            raise ValueError("element_id must be a nonempty string")
        if "selector" in arguments and not isinstance(selector, dict):
            raise ValueError("selector must be an object")
        if method == "set_value" and not isinstance(arguments.get("value"), str):
            raise ValueError("value must be a string")
        cursor_duration(speed)

        # Resolve before showing Guardian so reviewers see the actual target name.
        # Capture and UIA registry updates share this lock, released during review.
        with self._observe_lock:
            if cancel.is_set():
                return _element_error("stopped")
            if not self._matches_observation(expected_observation):
                return _element_error("stale_target")
            observation = self._latest_observation()
            observation_id = observation.observation_id if observation else None
            if element_id is not None:
                if observation is None or not any(e.id == element_id for e in observation.elements):
                    return _element_error("stale_target")
                selector = element_id
            window = observation.window if observation else get_foreground_window()
            if window is None:
                return _element_error("stale_target" if observation and observation.uia_status == "stale_target"
                                      else "uia_unavailable")
            if not self.uia.window_is_current(window):
                return _element_error("stale_target")
            registry_id = observation_id
            if observation is None or observation.uia_status == "disabled":
                collected = self.uia.observe(window)
                if collected.status != "ok":
                    return _element_error(collected.status)
                registry_id = None
            elif observation.uia_status != "ok":
                return _element_error(observation.uia_status)
            resolved = self.uia.resolve(window, selector, expected_observation=registry_id, cancel=cancel)
            if resolved.status != "ok":
                return _element_error(resolved.status)
            element = resolved.elements[0]

        x, y, width, height = element.rect_px
        center = x + width // 2, y + height // 2
        refusal = self._authorize_action(
            guardian, timeout, trust_seconds, session, speed, cancel,
            guardian == "confirm" and _is_high_risk_element(method, element.name), method == "focus", *center,
            lambda x, y: f"{method.replace('_', ' ').capitalize()} {element.name or element.role} ({x}, {y})",
            deadline=deadline)
        if refusal is not None:
            return refusal

        # An observation or a changing provider may invalidate the approved target.
        with self._observe_lock:
            if cancel.is_set() or self._stopped.is_set():
                return _element_error("stopped")
            if _deadline_expired(deadline):
                return {"ok": False, "decision": "timeout"}
            if self._latest_observation() is not observation:
                return _element_error("stale_target")
            options = {"expected_element": element, "cancel": cancel, "simulate": self._simulate_uia}
            if method == "set_value":
                options["value"] = arguments["value"]
            self._highlight_active_window(window)
            result = getattr(self.uia, method)(window, selector, **options)
            if result.status == "ok":
                self.overlay.pulse_cursor()
                return {"ok": True, "backend": "uia"}
            if method != "invoke" or result.status != "fallback" or result.fallback_point is None:
                return _element_error("unsupported_pattern" if result.status == "fallback" else result.status)
            cx, cy = result.fallback_point
            wx, wy, ww, wh = window.bounds_px
            if not (x <= cx < x + width and y <= cy < y + height and
                    wx <= cx < wx + ww and wy <= cy < wy + wh):
                return _element_error("stale_target")
            self.overlay.move(cx, cy, speed=speed)
            if not self._wait_for_cursor_glide(cx, cy, speed, cancel, deadline=deadline):
                return _element_error("stopped")
            if _deadline_expired(deadline):
                return {"ok": False, "decision": "timeout"}
            if not self.uia.window_is_current(window, point=(cx, cy)):
                return _element_error("stale_target")
            try:
                if cancel.is_set() or self._stopped.is_set():
                    raise InputStopped("input stopped")
                self.controller.execute(self.controller.click, {"button": "left", "x": cx, "y": cy})
                self.overlay.pulse_cursor()
            except InputStopped:
                return _element_error("stopped")
            return {"ok": True, "backend": "fallback_click"}

    def window_activate(self, title=None, process=None, hwnd=None, session=None,
                        command_id=None, expected_generation=None):
        _validate_action_policy("auto", 0, 0, session)
        arguments = {"title": title, "process": process, "hwnd": hwnd}
        return self._schedule(session or "", lambda cancel: self._window_action(
            "activate", arguments, cancel=cancel), command_id, expected_generation,
            {"ok": False, "decision": "stopped"})

    def _window_action(self, method, arguments=None, *, cancel, on_activated=None):
        if method != "activate":
            raise ValueError("unknown window action method")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        _window_selector(**arguments)
        if cancel.is_set() or self._stopped.is_set():
            return {"ok": False, "decision": "stopped"}
        if self.dry_run:
            self.controller.events.append(("activate_window", dict(arguments)))
            window = None
        else:
            identity = activate_window(**arguments)
            window = identity.to_dict()
            self._highlight_active_window(identity)
            self.overlay.reveal_cursor()
            if on_activated is not None:
                on_activated(identity)
        with self._observations_lock:
            self._observations.clear()
        return {"ok": True, "window": window}

    def batch(self, commands, guardian="confirm", timeout=30, trust_seconds=0,
              session=None, cursor_speed="fast", observe_after=False,
              command_id=None, expected_generation=None, expected_observation=None,
              deadline_ms=None):
        """Execute ordered local commands with the same Guardian policy as /action."""
        if not isinstance(commands, list):
            raise ValueError("commands must be a list")
        if len(commands) > MAX_BATCH_COMMANDS:
            raise ValueError(f"batch cannot exceed {MAX_BATCH_COMMANDS} commands")
        _validate_action_policy(guardian, timeout, trust_seconds, session)
        cursor_duration(cursor_speed)
        deadline = None
        if deadline_ms is not None:
            number(deadline_ms, "deadline_ms", 1, 300_000)
            deadline = time.monotonic() + (deadline_ms / 1000.0)

        # Upfront validation of every command & total wait before any side effects run.
        total_wait_ms = 0
        for command in commands:
            if not isinstance(command, dict):
                raise ValueError("each command must be an object")
            kind = command.get("kind")
            if kind not in ("action", "element_action", "window_action", "wait", "box", "text", "clear"):
                raise ValueError("unknown batch command kind")
            if kind == "wait":
                ms = integer(command.get("ms"), "ms")
                number(ms, "ms", 0, MAX_BATCH_WAIT_MS)
                total_wait_ms += ms
                if total_wait_ms > MAX_BATCH_WAIT_MS:
                    raise ValueError(f"total batch wait exceeds {MAX_BATCH_WAIT_MS}ms")

        include_uia = False
        obs_scope = "active_window"
        obs_grid = "auto"
        if type(observe_after) is bool:
            observation_options = {} if observe_after else None
        elif isinstance(observe_after, dict):
            observation_options = dict(observe_after)
            if "uia" in observation_options:
                include_uia = observation_options.pop("uia")
                if type(include_uia) is not bool:
                    raise ValueError("observe_after.uia must be a boolean")
            if "scope" in observation_options:
                obs_scope = observation_options.pop("scope")
                if obs_scope not in ("desktop", "active_window"):
                    raise ValueError("observe_after.scope must be desktop or active_window")
            if "grid" in observation_options:
                obs_grid = observation_options["grid"]
                if obs_grid == "auto":
                    observation_options["grid"] = False
                elif type(obs_grid) is not bool and (type(obs_grid) is not int or obs_grid <= 0):
                    raise ValueError("observe_after.grid must be a boolean, positive integer, or 'auto'")
        else:
            raise ValueError("observe_after must be a boolean or an object")
        if observation_options is not None:
            inspect.signature(wait_for_frame).bind(_stop_event=self._stopped, **observation_options)
            _capture_settings(
                region=observation_options.get("region"),
                scale=observation_options.get("scale", 1.0),
                grid=observation_options.get("grid", False),
                format=observation_options.get("format", "jpeg"),
                quality=observation_options.get("quality", 82),
                max_dimension=observation_options.get("max_dimension", 1280),
            )

        return self._schedule(session or "", lambda cancel: self._batch(
            commands, guardian, timeout, trust_seconds, session or "", cursor_speed,
            observation_options, cancel, expected_observation,
            include_uia=include_uia, obs_scope=obs_scope, obs_grid=obs_grid,
            deadline=deadline), command_id, expected_generation,
            {"ok": False, "decision": "stopped", "completed": 0, "total": len(commands)})

    def _batch(self, commands, guardian, timeout, trust_seconds, session, cursor_speed,
               observation_options, cancel, expected_observation, *,
               include_uia=False, obs_scope="active_window", obs_grid="auto", deadline=None):
        completed = 0
        total = len(commands)
        success = False
        steps = []
        bound_window = None
        if not self.dry_run:
            obs = self._latest_observation()
            if obs is not None and obs.window is not None and obs.window.pid != os.getpid():
                bound_window = obs.window
            else:
                fg = get_foreground_window()
                if fg is not None and fg.pid != os.getpid():
                    bound_window = fg

        def timed_out():
            return _deadline_expired(deadline)

        try:
            if not self._matches_observation(expected_observation):
                return {**_element_error("stale_target"), "completed": completed, "total": total}
            for command in commands:
                if cancel.is_set() or self._stopped.is_set():
                    raise InputStopped("input stopped")
                if timed_out():
                    return {"ok": False, "decision": "timeout", "completed": completed, "total": total,
                            **({"steps": steps} if steps else {})}
                if not isinstance(command, dict):
                    raise ValueError("each command must be an object")
                kind = command.get("kind")
                arguments = {key: value for key, value in command.items() if key != "kind"}
                if kind in ("action", "element_action", "window_action"):
                    if kind == "window_action":
                        activated = []
                        result = self._window_action(cancel=cancel, on_activated=activated.append, **arguments)
                        if result.get("ok") and activated:
                            bound_window = activated[0]
                    elif kind == "element_action":
                        arguments.setdefault("speed", cursor_speed)
                        result = self._element_action(guardian=guardian, timeout=timeout,
                                                      trust_seconds=trust_seconds, session=session,
                                                      cancel=cancel, expected_observation=expected_observation,
                                                      deadline=deadline, **arguments)
                        steps.append({"index": completed, **result})
                    else:
                        arguments.setdefault("speed", cursor_speed)
                        result = self._action(guardian=guardian, timeout=timeout,
                                              trust_seconds=trust_seconds, session=session,
                                              cancel=cancel, bound_window=bound_window,
                                              deadline=deadline, **arguments)
                    if not result["ok"]:
                        return {**result, "completed": completed, "total": total,
                                **({"steps": steps} if steps else {})}
                elif kind == "wait":
                    ms = integer(arguments.get("ms"), "ms")
                    number(ms, "ms", 0, MAX_BATCH_WAIT_MS)
                    wait_s = ms / 1000.0
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return {"ok": False, "decision": "timeout", "completed": completed, "total": total}
                        if wait_s > remaining:
                            if self._stopped.wait(remaining):
                                raise InputStopped("input stopped")
                            return {"ok": False, "decision": "timeout", "completed": completed, "total": total}
                    if self._stopped.wait(wait_s):
                        raise InputStopped("input stopped")
                elif kind in ("box", "text", "clear"):
                    with self._stop_lock:
                        if cancel.is_set() or self._stopped.is_set():
                            raise InputStopped("input stopped")
                        if kind == "clear":
                            self.overlay.clear(**arguments)
                        else:
                            self.annotate(kind=kind, **arguments)
                else:
                    raise ValueError("unknown batch command kind")
                completed += 1

            if cancel.is_set() or self._stopped.is_set():
                raise InputStopped("input stopped")
            if timed_out():
                return {"ok": False, "decision": "timeout", "completed": completed, "total": total,
                        **({"steps": steps} if steps else {})}
            result = {"ok": True, "completed": completed, "total": total}
            if steps:
                result.update(backend=steps[-1]["backend"], steps=steps)
            if observation_options is not None:
                settled = wait_for_frame(_stop_event=self._stopped, **observation_options)
                if include_uia and not cancel.is_set() and not self._stopped.is_set():
                    try:
                        obs = self.observe(
                            scope=obs_scope,
                            scale=observation_options.get("scale", 1.0),
                            format=observation_options.get("format", "jpeg"),
                            quality=observation_options.get("quality", 82),
                            max_dimension=observation_options.get("max_dimension", 1280),
                            grid=obs_grid,
                            uia=True,
                        )
                        if obs.get("ok"):
                            if "changed" in settled:
                                obs["changed"] = settled["changed"]
                            if "changed_bbox" in settled:
                                obs["changed_bbox"] = settled["changed_bbox"]
                            result["observation"] = obs
                        else:
                            result["observation"] = settled
                    except Exception:
                        result["observation"] = settled
                else:
                    result["observation"] = settled
            if cancel.is_set() or self._stopped.is_set():
                raise InputStopped("input stopped")
            success = True
            return result
        except InputStopped:
            return {"ok": False, "decision": "stopped", "completed": completed, "total": total}
        finally:
            if not success:
                self.controller.release_all()

    def stop_actions(self, reason="stop"):
        with self._stop_lock:
            self.authority.stop(reason)
            self._cancel_actions("Stopped · Double-Esc" if reason == "double_esc" else "Stopped")

    def pause_actions(self, reason="physical_takeover"):
        with self._stop_lock:
            self.authority.pause(reason)
            if self.authority.state == "paused":
                self._cancel_actions("Paused · Takeover")

    def _cancel_actions(self, pill):
        self._stopped.set()
        self.monitor.end_execution()
        with self._observations_lock:
            self._observations.clear()
        with self._trust_lock:
            self._trust.clear()
        self.controller.request_stop()
        self.guardian.stop()
        self.choices.stop()
        try:
            try:
                self.voice.cancel()
            finally:
                self.controller.release_all()
        finally:
            self.overlay.clear()
            self.overlay.clear_target_window()
            self.overlay.clear_caption()
            self.overlay.hide_cursor()
            self.overlay.set_pill(pill, True, True)

    def voice_start(self, language=None, continuous=False):
        with self._stop_lock:
            if self._stopped.is_set():
                raise VoiceBusy("companion is stopped")
            def on_partial(text, speaker="user", final=False):
                self.overlay.set_caption(
                    text=text, speaker=speaker, visible=True, partial=not final,
                    auto_hide_ms=0 if not final else 5500,
                )
            def on_started():
                self.overlay.set_pill("Listening...", True, False)
                is_zh = (language or "").lower().startswith("zh") or (self.overlay.locale == "zh")
                if continuous:
                    prompt_text = "正在聆听，说完停顿 1 秒即自动执行…" if is_zh else "Listening — speak & pause to run..."
                else:
                    prompt_text = "正在聆听，请说话…" if is_zh else "Listening, speak now..."
                self.overlay.set_caption(
                    text=prompt_text, speaker="user", visible=True, partial=True, auto_hide_ms=0,
                )
            self.voice.start(
                language=language,
                on_started=on_started,
                on_partial=on_partial,
                continuous=bool(continuous),
            )
        return {"ok": True, "recording": True, **({"continuous": True} if continuous else {})}

    def voice_stop(self):
        result = self.voice.stop(
            on_transcribing=lambda: self.overlay.set_pill("Transcribing...", True, False),
            on_finished=lambda: self.overlay.set_pill(visible=False),
        )
        if result.get("assistant_text"):
            self.overlay.set_caption(
                text=result["assistant_text"], speaker="assistant",
                visible=True, partial=False, auto_hide_ms=5500,
            )
        elif result.get("text"):
            self.overlay.set_caption(
                text=result["text"], speaker="user",
                visible=True, partial=False, auto_hide_ms=2600,
            )
        else:
            self.overlay.clear_caption()
        return {"ok": True, **result}

    def clear_trust(self, session=None):
        if session is not None and not isinstance(session, str):
            raise ValueError("session must be a string")
        with self._trust_lock:
            if session is None:
                self._trust.clear()
            else:
                self._trust.pop(session, None)

    def resume_actions(self):
        with self._stop_lock:
            if self.shutdown_event.is_set():
                raise ValueError("companion is shutting down")
            if self.scheduler.in_flight is not None:
                raise SchedulerBusy("wait for the active command to finish before resuming")
            self.controller.reset_stop()
            self.guardian.reset_stop()
            self.choices.reset_stop()
            self._stopped.clear()
            self.clear_trust()
            generation = self.authority.resume()
            with self._observations_lock:
                self._observations.clear()
            self.overlay.set_pill("Ready", True, True)
            return {"ok": True, "generation": generation, "state": self.authority.state}

    def request_shutdown(self):
        """Shut down from a thread other than the serving thread."""
        try:
            with self._stop_lock:
                try:
                    self.stop_actions()
                finally:
                    self.overlay.close()
                    self.shutdown_event.set()
        finally:
            try:
                self._close_observation()
            finally:
                try:
                    self.hooks.stop()
                finally:
                    self.shutdown()

    def _close_observation(self):
        try:
            if hasattr(self, "observation"):
                self.observation.close()
        finally:
            # ObservationService does not own an injected worker.
            if hasattr(self, "uia"):
                self.uia.close()

    def server_close(self):
        try:
            self._close_observation()
        finally:
            try:
                self.hooks.stop()
            finally:
                super().server_close()


class CompanionHandler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, format, *args):
        # The companion's stdout is reserved for the ready message.
        pass

    def _json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(data)

    def _valid_loopback_headers(self):
        # Block browser CSRF / DNS-rebinding attempts against the loopback IPC server.
        if self.headers.get("Origin") is not None:
            return False, "cross-origin requests are forbidden"
        host = self.headers.get("Host")
        if host is not None:
            raw = host.strip().lower()
            if raw.startswith("["):
                hostname, sep, tail = raw[1:].partition("]")
                if not sep or (tail and not tail.startswith(":")):
                    return False, "invalid Host header"
                port_str = tail[1:] if tail.startswith(":") else ""
            else:
                hostname, _, port_str = raw.partition(":")
            if hostname not in ("127.0.0.1", "localhost", "::1"):
                return False, "invalid Host header"
            if port_str and port_str != str(self.server.port):
                return False, "invalid Host port"
        return True, None

    def _authorized(self):
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(
            token.encode("utf-8"), self.server.token.encode("utf-8"))

    def _body(self):
        if self.headers.get("Transfer-Encoding"):
            raise ValueError("Transfer-Encoding is not supported")
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0:
            raise ValueError("invalid Content-Length")
        if length > MAX_BODY_BYTES:
            raise ValueError(f"request body exceeds {MAX_BODY_BYTES} bytes")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("incomplete request body")
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        return payload

    def do_GET(self):
        valid, reason = self._valid_loopback_headers()
        if not valid:
            self._json(403, {"ok": False, "error": reason})
            return
        if self.path == "/health":
            self._json(200, self.server.health())
        elif self.path == "/state":
            if not self._authorized():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            self._json(200, self.server.status())
        else:
            self._json(404, {"ok": False, "error": "unknown endpoint"})

    def do_POST(self):
        valid, reason = self._valid_loopback_headers()
        if not valid:
            self._json(403, {"ok": False, "error": reason})
            return
        if not self._authorized():
            self._json(401, {"ok": False, "error": "unauthorized"})
            return

        try:
            body = self._body()
            status, result = self._dispatch(body)
        except CommandReceiptError as exc:
            status, result = exc.http_status, exc.payload
        except (GuardianBusy, VoiceBusy, VoiceIdle, VoiceCancelled,
                SchedulerBusy, StaleGeneration, AuthorityUnavailable) as exc:
            status, result = 409, {"ok": False, "error": str(exc)}
        except (TypeError, ValueError) as exc:
            status, result = 400, {"ok": False, "error": str(exc)}
        except Exception as exc:
            status, result = 500, {"ok": False, "error": str(exc)}

        self._json(status, result)

    def _dispatch(self, body):
        server = self.server
        if self.path == "/status":
            return 200, server.status()
        if self.path == "/capture":
            if server._stopped.is_set():
                return 200, {"ok": False, "decision": "stopped"}
            return 200, {"ok": True, **capture(**body)}
        if self.path == "/observe":
            return 200, server.observe(**body)
        if self.path == "/windows":
            if server._stopped.is_set():
                return 200, {"ok": False, "decision": "stopped"}
            return 200, {"ok": True, "windows": list_windows(**body)}
        if self.path == "/window/activate":
            return 200, server.window_activate(**body)
        if self.path == "/action":
            return 200, server.action(**body)
        if self.path == "/element_action":
            return 200, server.element_action(**body)
        if self.path == "/batch":
            return 200, server.batch(**body)
        if self.path == "/voice/start":
            return 200, server.voice_start(**body)
        if self.path == "/voice/stop":
            return 200, server.voice_stop(**body)
        if self.path == "/voice/status":
            return 200, {"ok": True, **server.voice.status(**body)}
        if self.path == "/voice/config":
            return 200, {"ok": True, **server.voice.configure(**body)}
        if self.path == "/guardian/decision":
            decision = body.get("decision")
            if decision not in ("approve", "cancel"):
                raise ValueError("decision must be approve or cancel")
            if decision == "approve" and not server.allow_test_approval:
                return 403, {"ok": False, "error": "approval requires local confirmation"}
            if not getattr(server.guardian, decision)():
                return 409, {"ok": False, "error": "no pending confirmation"}
            return 200, {"ok": True}
        if self.path == "/target_window":
            if body.get("visible") is False or body.get("bounds") is None:
                server.overlay.clear_target_window()
                return 200, {"ok": True}
            if server._stopped.is_set():
                return 200, {"ok": False, "decision": "stopped"}
            server.overlay.set_target_window(
                body.get("bounds"),
                color=body.get("color", "#facc15"),
                auto_hide=body.get("auto_hide", True),
            )
            return 200, {"ok": True}
        if self.path == "/annotate":
            if server._stopped.is_set():
                return 200, {"ok": False, "decision": "stopped"}
            server.annotate(**body)
            return 200, {"ok": True}
        if self.path == "/ask":
            if server._stopped.is_set():
                return 200, {"ok": False, "decision": "stopped"}
            return 200, server.choices.ask(
                body.get("question"),
                body.get("options"),
                timeout=body.get("timeout", 45),
            )
        if self.path == "/ask/respond":
            if not server.allow_test_approval:
                return 403, {"ok": False, "error": "clarification response requires local input"}
            idx = body.get("index")
            if idx is not None and type(idx) is not int:
                raise ValueError("index must be an integer or null")
            if not server.choices.respond(idx):
                return 409, {"ok": False, "error": "no pending clarification"}
            return 200, {"ok": True}
        if self.path == "/caption":
            if body.get("visible") is False:
                server.overlay.clear_caption()
                return 200, {"ok": True}
            if server._stopped.is_set():
                return 200, {"ok": False, "decision": "stopped"}
            server.overlay.set_caption(**body)
            return 200, {"ok": True}
        if self.path == "/cursor/move":
            if server._stopped.is_set():
                return 200, {"ok": False, "decision": "stopped"}
            server.overlay.move(**body)
            return 200, {"ok": True}
        callbacks = {
            "/annotate/clear": server.overlay.clear,
            "/pill": server.overlay.set_pill,
            "/stop": server.stop_actions,
            "/resume": server.resume_actions,
            "/trust/clear": server.clear_trust,
        }
        if self.path in callbacks:
            callbacks[self.path](**body)
            return 200, {"ok": True}
        if self.path == "/shutdown":
            server.request_shutdown()
            return 200, {"ok": True}
        return 404, {"ok": False, "error": "unknown endpoint"}
