"""Loopback HTTP API for the desktop companion."""

import hmac
import inspect
import json
import os
import secrets
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .capture import capture, integer, number, wait_for_frame
from .executor import InputController, InputStopped
from .hooks import PhysicalInputMonitor, Win32InputHooks
from .overlay import Guardian, GuardianBusy, Overlay, cursor_duration
from .scheduler import ActionScheduler, SchedulerBusy
from .session import AuthorityUnavailable, SessionAuthority, StaleGeneration
from .voice import VoiceBusy, VoiceCancelled, VoiceEngine, VoiceIdle


ACTION_METHODS = frozenset({
    "move", "down", "up", "click", "double_click", "scroll", "type_text",
    "hotkey", "selection",
})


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
    if method == "type_text":
        text = str(arguments["text"])
        return f"Type text ({len(text)} chars): {text[:60]}{'…' if len(text) > 60 else ''}"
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
    return method in ("move", "scroll") or (
        method == "selection" and arguments.get("operation") == "copy"
    )


class CompanionServer(ThreadingHTTPServer):
    """Own a companion session. Construct on the main thread for Tk."""

    daemon_threads = False

    def __init__(self, host="127.0.0.1", port=0, token=None, *, headless=False,
                 dry_run=False, enable_hooks=True, allow_test_approval=None):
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
        self.monitor = PhysicalInputMonitor(on_takeover=self.pause_actions, on_stop=self.stop_actions)
        self.hooks = Win32InputHooks(self.monitor, enabled=enable_hooks, headless=headless)
        # Session id -> monotonic deadline the user already approved once.
        self._trust = {}
        self._trust_lock = threading.Lock()
        self._trust_generation = None
        super().__init__((host, port), CompanionHandler)
        try:
            self.controller = InputController(dry_run=dry_run)
            self.voice = VoiceEngine(dry_run=dry_run)
            self.overlay = Overlay(headless=headless, on_stop=self.stop_actions,
                                   audio_level=lambda: self.voice.level)
            self.guardian = Guardian(overlay=self.overlay)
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
                    "in_flight": asdict(in_flight) if in_flight is not None else None}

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
                        self._trust.clear()
                        self._trust_generation = generation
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
                trust_seconds=0, session="", speed=None, *, cancel):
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
        x_arg, y_arg = arguments.get("x"), arguments.get("y")
        high_risk = _is_high_risk(method, arguments)
        non_destructive = _is_non_destructive(method, arguments)
        needs_confirm = high_risk or (guardian == "confirm" and not (non_destructive and trust_seconds > 0))
        if needs_confirm:
            # A trust window only covers low-risk actions in this generation.
            with self._trust_lock:
                trusted = not high_risk and self._trust.get(session, 0.0) >= time.monotonic()
            if not trusted:
                x, y = x_arg, y_arg
                if x is None and y is None:
                    x, y = self.overlay.cursor or (0, 0)
                integer(x, "x")
                integer(y, "y")
                check = self.guardian.check
                summary = _action_summary(method, arguments, x, y)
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
                    inspect.signature(check).bind(x, y, timeout, summary=summary, speed=speed)
                except (TypeError, ValueError):
                    try:
                        inspect.signature(check).bind(x, y, timeout, summary=summary)
                    except (TypeError, ValueError):
                        decision = check(x, y, timeout)
                    else:
                        decision = check(x, y, timeout, summary=summary)
                else:
                    decision = check(x, y, timeout, summary=summary, speed=speed)
                with self._stop_lock:
                    if cancel.is_set() or self._stopped.is_set():
                        return {"ok": False, "decision": "stopped"}
                    self.authority.transition("executing", expected_generation=generation)
                    if decision == "approved":
                        self.monitor.start_execution()
                if decision != "approved":
                    return {"ok": False, "decision": decision}
                if trust_seconds and not high_risk:
                    # Lock order (_stop_lock -> _trust_lock) matches stop_actions() so
                    # a concurrent emergency stop can never be overwritten by a stale
                    # approval granting a ghost trust window.
                    with self._stop_lock:
                        if cancel.is_set() or self._stopped.is_set():
                            return {"ok": False, "decision": "stopped"}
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

        try:
            if cancel.is_set() or self._stopped.is_set():
                raise InputStopped("input stopped")
            self.controller.execute(action, arguments)
        except InputStopped:
            return {"ok": False, "decision": "stopped"}
        return {"ok": True}

    def batch(self, commands, guardian="confirm", timeout=30, trust_seconds=0,
              session=None, cursor_speed="fast", observe_after=False,
              command_id=None, expected_generation=None):
        """Execute ordered local commands with the same Guardian policy as /action."""
        if not isinstance(commands, list):
            raise ValueError("commands must be a list")
        _validate_action_policy(guardian, timeout, trust_seconds, session)
        cursor_duration(cursor_speed)
        if type(observe_after) is bool:
            observation_options = {} if observe_after else None
        elif isinstance(observe_after, dict):
            observation_options = observe_after
        else:
            raise ValueError("observe_after must be a boolean or an object")
        if observation_options is not None:
            inspect.signature(wait_for_frame).bind(_stop_event=self._stopped, **observation_options)

        return self._schedule(session or "", lambda cancel: self._batch(
            commands, guardian, timeout, trust_seconds, session or "", cursor_speed,
            observation_options, cancel), command_id, expected_generation,
            {"ok": False, "decision": "stopped", "completed": 0, "total": len(commands)})

    def _batch(self, commands, guardian, timeout, trust_seconds, session, cursor_speed,
               observation_options, cancel):
        completed = 0
        total = len(commands)
        success = False
        try:
            for command in commands:
                if cancel.is_set() or self._stopped.is_set():
                    raise InputStopped("input stopped")
                if not isinstance(command, dict):
                    raise ValueError("each command must be an object")
                kind = command.get("kind")
                arguments = {key: value for key, value in command.items() if key != "kind"}
                if kind == "action":
                    arguments.setdefault("speed", cursor_speed)
                    result = self._action(guardian=guardian, timeout=timeout,
                                          trust_seconds=trust_seconds, session=session,
                                          cancel=cancel, **arguments)
                    if not result["ok"]:
                        return {**result, "completed": completed, "total": total}
                elif kind == "wait":
                    ms = integer(arguments.get("ms"), "ms")
                    number(ms, "ms", 0, 2147483647)
                    if self._stopped.wait(ms / 1000):
                        raise InputStopped("input stopped")
                elif kind in ("box", "text", "clear"):
                    with self._stop_lock:
                        if cancel.is_set() or self._stopped.is_set():
                            raise InputStopped("input stopped")
                        if kind == "clear":
                            self.overlay.clear(**arguments)
                        else:
                            self.overlay.annotate(kind=kind, **arguments)
                else:
                    raise ValueError("unknown batch command kind")
                completed += 1

            if cancel.is_set() or self._stopped.is_set():
                raise InputStopped("input stopped")
            result = {"ok": True, "completed": completed, "total": total}
            if observation_options is not None:
                result["observation"] = wait_for_frame(_stop_event=self._stopped,
                                                       **observation_options)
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
        with self._trust_lock:
            self._trust.clear()
        self.controller.request_stop()
        self.guardian.stop()
        try:
            try:
                self.voice.cancel()
            finally:
                self.controller.release_all()
        finally:
            self.overlay.clear()
            self.overlay.set_pill(pill, True, True)

    def voice_start(self, language=None):
        with self._stop_lock:
            if self._stopped.is_set():
                raise VoiceBusy("companion is stopped")
            self.voice.start(language=language,
                             on_started=lambda: self.overlay.set_pill("Listening...", True, False))
        return {"ok": True, "recording": True}

    def voice_stop(self):
        result = self.voice.stop(
            on_transcribing=lambda: self.overlay.set_pill("Transcribing...", True, False),
            on_finished=lambda: self.overlay.set_pill(visible=False),
        )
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
            self._stopped.clear()
            self.clear_trust()
            generation = self.authority.resume()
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
                self.hooks.stop()
            finally:
                self.shutdown()

    def server_close(self):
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
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(data)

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
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("incomplete request body")
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        return payload

    def do_GET(self):
        if self.path == "/health":
            self._json(200, self.server.health())
        elif self.path == "/state":
            self._json(200, self.server.status())
        else:
            self._json(404, {"ok": False, "error": "unknown endpoint"})

    def do_POST(self):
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
            return 200, {"ok": True, **capture(**body)}
        if self.path == "/action":
            return 200, server.action(**body)
        if self.path == "/batch":
            return 200, server.batch(**body)
        if self.path == "/voice/start":
            return 200, server.voice_start(**body)
        if self.path == "/voice/stop":
            return 200, server.voice_stop(**body)
        if self.path == "/voice/status":
            return 200, {"ok": True, **server.voice.status(**body)}
        if self.path == "/guardian/decision":
            decision = body.get("decision")
            if decision not in ("approve", "cancel"):
                raise ValueError("decision must be approve or cancel")
            if decision == "approve" and not server.allow_test_approval:
                return 403, {"ok": False, "error": "approval requires local confirmation"}
            if not getattr(server.guardian, decision)():
                return 409, {"ok": False, "error": "no pending confirmation"}
            return 200, {"ok": True}
        callbacks = {
            "/annotate": server.overlay.annotate,
            "/annotate/clear": server.overlay.clear,
            "/cursor/move": server.overlay.move,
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
