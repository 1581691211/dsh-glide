"""Loopback HTTP API for the desktop companion."""

import hmac
import inspect
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .capture import capture, integer, number, wait_for_frame
from .executor import InputController, InputStopped
from .overlay import Guardian, GuardianBusy, Overlay, cursor_duration
from .voice import VoiceBusy, VoiceCancelled, VoiceEngine, VoiceIdle


ACTION_METHODS = frozenset({
    "move", "down", "up", "click", "double_click", "scroll", "type_text",
    "hotkey", "selection",
})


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


class CompanionServer(ThreadingHTTPServer):
    """Own a companion session. Construct on the main thread for Tk."""

    daemon_threads = False

    def __init__(self, host="127.0.0.1", port=0, token=None, *, headless=False,
                 dry_run=False):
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
        self.shutdown_event = threading.Event()
        self._stopped = threading.Event()
        self._stop_lock = threading.RLock()
        self._batch_active = False
        # Session id -> monotonic deadline the user already approved once.
        self._trust = {}
        self._trust_lock = threading.Lock()
        super().__init__((host, port), CompanionHandler)
        try:
            self.controller = InputController(dry_run=dry_run)
            self.voice = VoiceEngine(dry_run=dry_run)
            self.overlay = Overlay(headless=headless, on_stop=self.stop_actions,
                                   audio_level=lambda: self.voice.level)
            self.guardian = Guardian(overlay=self.overlay)
        except Exception:
            self.server_close()
            raise

    @property
    def port(self):
        return self.server_address[1]

    def health(self):
        return {"ok": True, "pid": os.getpid(), "version": __version__,
                "dry_run": self.dry_run, "headless": self.headless}

    def action(self, method, arguments=None, guardian="confirm", timeout=30,
               trust_seconds=0, session=None, speed=None):
        if not isinstance(method, str) or method not in ACTION_METHODS:
            raise ValueError("unknown action method")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        _validate_action_policy(guardian, timeout, trust_seconds, session)
        if session is None:
            session = ""
        cursor_duration(speed)
        if method == "move" and "speed" in arguments:
            arguments = arguments.copy()
            speed = arguments.pop("speed")
            cursor_duration(speed)
        action = getattr(self.controller, method)
        inspect.signature(action).bind(**arguments)

        if self._stopped.is_set():
            return {"ok": False, "decision": "stopped"}
        x_arg, y_arg = arguments.get("x"), arguments.get("y")
        if guardian == "confirm":
            # One approval covers the rest of the batch inside trust_seconds.
            with self._trust_lock:
                trusted = self._trust.get(session, 0.0) >= time.monotonic()
            if not trusted:
                x, y = x_arg, y_arg
                if x is None and y is None:
                    x, y = self.overlay.cursor or (0, 0)
                integer(x, "x")
                integer(y, "y")
                check = self.guardian.check
                summary = _action_summary(method, arguments, x, y)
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
                if decision != "approved":
                    return {"ok": False, "decision": decision}
                if trust_seconds:
                    # Lock order (_stop_lock -> _trust_lock) matches stop_actions() so
                    # a concurrent emergency stop can never be overwritten by a stale
                    # approval granting a ghost trust window.
                    with self._stop_lock:
                        if self._stopped.is_set():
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
            if self._stopped.is_set():
                raise InputStopped("input stopped")
            self.controller.execute(action, arguments)
        except InputStopped:
            return {"ok": False, "decision": "stopped"}
        return {"ok": True}

    def batch(self, commands, guardian="confirm", timeout=30, trust_seconds=0,
              session=None, cursor_speed="fast", observe_after=False):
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

        with self._stop_lock:
            if self._batch_active:
                raise GuardianBusy("a batch is already running")
            self._batch_active = True

        completed = 0
        total = len(commands)
        success = False
        try:
            for command in commands:
                if self._stopped.is_set():
                    raise InputStopped("input stopped")
                if not isinstance(command, dict):
                    raise ValueError("each command must be an object")
                kind = command.get("kind")
                arguments = {key: value for key, value in command.items() if key != "kind"}
                if kind == "action":
                    arguments.setdefault("speed", cursor_speed)
                    result = self.action(guardian=guardian, timeout=timeout,
                                         trust_seconds=trust_seconds, session=session, **arguments)
                    if not result["ok"]:
                        return {**result, "completed": completed, "total": total}
                elif kind == "wait":
                    ms = integer(arguments.get("ms"), "ms")
                    number(ms, "ms", 0, 2147483647)
                    if self._stopped.wait(ms / 1000):
                        raise InputStopped("input stopped")
                elif kind in ("box", "text", "clear"):
                    with self._stop_lock:
                        if self._stopped.is_set():
                            raise InputStopped("input stopped")
                        if kind == "clear":
                            self.overlay.clear(**arguments)
                        else:
                            self.overlay.annotate(kind=kind, **arguments)
                else:
                    raise ValueError("unknown batch command kind")
                completed += 1

            if self._stopped.is_set():
                raise InputStopped("input stopped")
            result = {"ok": True, "completed": completed, "total": total}
            if observation_options is not None:
                result["observation"] = wait_for_frame(_stop_event=self._stopped,
                                                       **observation_options)
            if self._stopped.is_set():
                raise InputStopped("input stopped")
            success = True
            return result
        except InputStopped:
            return {"ok": False, "decision": "stopped", "completed": completed, "total": total}
        finally:
            try:
                if not success:
                    self.controller.release_all()
            finally:
                with self._stop_lock:
                    self._batch_active = False

    def stop_actions(self):
        with self._stop_lock:
            self._stopped.set()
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
                self.overlay.set_pill("Stopped", True, True)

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
            if self._batch_active and self._stopped.is_set():
                raise ValueError("wait for the stopped batch to finish before resuming")
            self.controller.reset_stop()
            self.guardian.reset_stop()
            self._stopped.clear()
            self.overlay.set_pill("Ready", True, True)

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
            self.shutdown()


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
        else:
            self._json(404, {"ok": False, "error": "unknown endpoint"})

    def do_POST(self):
        if not self._authorized():
            self._json(401, {"ok": False, "error": "unauthorized"})
            return

        try:
            body = self._body()
            status, result = self._dispatch(body)
        except (GuardianBusy, VoiceBusy, VoiceIdle, VoiceCancelled) as exc:
            status, result = 409, {"ok": False, "error": str(exc)}
        except (TypeError, ValueError) as exc:
            status, result = 400, {"ok": False, "error": str(exc)}
        except Exception as exc:
            status, result = 500, {"ok": False, "error": str(exc)}

        self._json(status, result)

    def _dispatch(self, body):
        server = self.server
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
