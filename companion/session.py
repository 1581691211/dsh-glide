"""Control authority shared by action admission and out-of-band cancellation."""

from collections import OrderedDict
from dataclasses import dataclass
from threading import Condition, Event, RLock


ACTIVE_STATES = frozenset({"ready", "observing", "executing", "reviewing"})
RECEIPT_LIMIT = 256


class StaleGeneration(RuntimeError):
    pass


class AuthorityUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Receipt:
    command_id: str | None
    session_id: str
    generation: int
    status: str
    result: object = None
    error: str | None = None


class SessionAuthority:
    """Own the current generation and its cooperative cancellation event.

    Receipts survive generation changes. The latest 256 accessed commands are
    retained, with in-progress entries pinned until they become terminal.
    """

    def __init__(self):
        self._condition = Condition(RLock())
        self._state = "ready"
        self._generation = 0
        self._owner_session = None
        self._last_reason = None
        self._cancel_event = Event()
        self._receipts = OrderedDict()

    @property
    def state(self):
        with self._condition:
            return self._state

    @property
    def generation(self):
        with self._condition:
            return self._generation

    @property
    def owner_session(self):
        with self._condition:
            return self._owner_session

    @property
    def last_reason(self):
        with self._condition:
            return self._last_reason

    @property
    def cancel_event(self):
        with self._condition:
            return self._cancel_event

    @property
    def receipts(self):
        with self._condition:
            return self._receipts.copy()

    def get_receipt(self, command_id):
        with self._condition:
            receipt = self._receipts.get(command_id)
            if receipt is not None:
                self._receipts.move_to_end(command_id)
            return receipt

    def check_generation(self, expected_generation):
        with self._condition:
            if expected_generation is not None and expected_generation != self._generation:
                raise StaleGeneration(f"expected generation {expected_generation}, current {self._generation}")

    def _advance(self, state, reason):
        # Called with the condition held. Never clear an old event: a worker
        # may still be using it after a stop followed immediately by resume.
        self._cancel_event.set()
        self._generation += 1
        self._state = state
        self._last_reason = reason
        self._cancel_event = Event()
        if state not in ACTIVE_STATES:
            self._cancel_event.set()
        self._condition.notify_all()
        return self._generation

    def set_owner(self, session_id):
        """Explicitly transfer or release ownership, revoking the old generation."""
        if session_id is not None and not isinstance(session_id, str):
            raise ValueError("session_id must be a string or None")
        with self._condition:
            if session_id == self._owner_session:
                return self._generation
            self._owner_session = session_id
            state = "ready" if self._state in ACTIVE_STATES else self._state
            return self._advance(state, "owner_change")

    def stop(self, reason="stop"):
        with self._condition:
            return self._advance("stopped", reason)

    def pause(self, reason="pause"):
        with self._condition:
            # A physical takeover notification must not downgrade an emergency stop.
            state = "paused" if self._state in ACTIVE_STATES else self._state
            return self._advance(state, reason if state == "paused" else self._last_reason)

    def resume(self, reason="resume"):
        with self._condition:
            return self._advance("ready", reason)

    def block(self, reason="blocked"):
        with self._condition:
            return self._advance("blocked", reason)

    def transition(self, state, *, expected_generation, reason=None):
        """Change activity state within the same live generation."""
        if state not in ACTIVE_STATES:
            raise ValueError("use pause, stop, or block to revoke authority")
        with self._condition:
            self.check_generation(expected_generation)
            if self._state not in ACTIVE_STATES:
                raise AuthorityUnavailable(self._state)
            self._state = state
            if reason is not None:
                self._last_reason = reason

    def _reserve_receipt(self, receipt):
        if receipt.command_id is None:
            return True
        if len(self._receipts) >= RECEIPT_LIMIT:
            for command_id, previous in self._receipts.items():
                if previous.status != "in_progress":
                    del self._receipts[command_id]
                    break
            else:
                return False
        self._receipts[receipt.command_id] = receipt
        return True

    def _finish_receipt(self, receipt):
        if receipt.command_id is not None:
            self._receipts[receipt.command_id] = receipt
            self._receipts.move_to_end(receipt.command_id)
