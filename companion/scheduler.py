"""A synchronous, single-writer lane for direct actions and whole batches."""

from collections import deque
from dataclasses import replace
from math import isfinite
from threading import TIMEOUT_MAX, get_ident
from time import monotonic

from .session import (ACTIVE_STATES, RECEIPT_LIMIT, AuthorityUnavailable, Receipt,
                      StaleGeneration)


class SchedulerBusy(RuntimeError):
    pass


class ActionScheduler:
    """Serialize callbacks for one SessionAuthority.

    Callbacks receive the admitted generation's cancellation Event and must
    check it before irreversible work and during interruptible operations.
    Deadlines are absolute monotonic times. Once a callback has started, an
    error or cancellation may mean it had an effect, so its receipt records
    unknown_effect. No callback runs while the authority condition is held.
    """

    def __init__(self, authority):
        self.authority = authority
        self._condition = authority._condition
        self._waiting = deque()
        self._in_flight = None
        self._writer_thread = None

    @property
    def in_flight(self):
        with self._condition:
            return self._in_flight

    def execute(self, session_id, callback, *, expected_generation=None,
                command_id=None, deadline=None, fail_fast=False, claim_idle=False):
        """Admit a callback, optionally rejecting concurrent work or claiming an idle lane."""
        if not isinstance(session_id, str):
            raise ValueError("session_id must be a string")
        if command_id is not None and (not isinstance(command_id, str) or not command_id):
            raise ValueError("command_id must be a nonempty string")
        if deadline is not None and not isfinite(deadline):
            raise ValueError("deadline must be a finite monotonic time")
        authority = self.authority
        with self._condition:
            if command_id is not None:
                previous = authority.get_receipt(command_id)
                if previous is not None:
                    if previous.session_id != session_id:
                        raise SchedulerBusy("command ID belongs to another session")
                    # A retry can read its receipt even after its original
                    # generation was revoked, since it cannot start any work.
                    return previous
            authority.check_generation(expected_generation)
            if authority.state not in ACTIVE_STATES:
                raise AuthorityUnavailable(authority.state)
            busy = self._in_flight is not None or bool(self._waiting)
            if fail_fast and busy:
                raise SchedulerBusy("execution lane is busy")
            if (authority.owner_session not in (None, session_id) and
                    (not claim_idle or busy)):
                raise SchedulerBusy("another session owns the input lane")
            if self._in_flight is not None and self._in_flight.session_id != session_id:
                raise SchedulerBusy("another session owns the input lane")
            if self._writer_thread == get_ident() or len(self._waiting) >= RECEIPT_LIMIT:
                raise SchedulerBusy("execution lane is busy")
            if authority.owner_session != session_id:
                authority.set_owner(session_id)
            receipt = Receipt(command_id, session_id, authority.generation, "in_progress")
            cancel = authority.cancel_event
            if not authority._reserve_receipt(receipt):
                raise SchedulerBusy("receipt store is full of pending commands")

            ticket = object()
            self._waiting.append(ticket)
            try:
                while True:
                    remaining = None if deadline is None else deadline - monotonic()
                    if cancel.is_set():
                        receipt = replace(receipt, status="cancelled")
                        break
                    if remaining is not None and remaining <= 0:
                        receipt = replace(receipt, status="expired")
                        break
                    if self._in_flight is None and self._waiting[0] is ticket:
                        self._in_flight = receipt
                        self._writer_thread = get_ident()
                        authority.transition("executing", expected_generation=receipt.generation)
                        break
                    self._condition.wait(None if remaining is None else min(remaining, TIMEOUT_MAX))
            except BaseException:
                authority._finish_receipt(replace(receipt, status="cancelled"))
                raise
            finally:
                self._waiting.remove(ticket)
                self._condition.notify_all()
            if receipt.status != "in_progress":
                authority._finish_receipt(receipt)
                return receipt

        result = None
        error = None
        status = "unknown_effect"
        try:
            if cancel.is_set():
                status = "cancelled"
            elif deadline is not None and monotonic() >= deadline:
                status = "expired"
            else:
                result = callback(cancel)
                status = "completed"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            with self._condition:
                if status == "completed" and (cancel.is_set() or
                        deadline is not None and monotonic() >= deadline):
                    status = "unknown_effect"
                receipt = replace(receipt, status=status, result=result, error=error)
                authority._finish_receipt(receipt)
                if receipt.generation == authority.generation:
                    authority.transition("ready", expected_generation=receipt.generation)
                self._in_flight = None
                self._writer_thread = None
                self._condition.notify_all()
        return receipt

    def execute_batch(self, session_id, callbacks, *, expected_generation=None,
                      command_id=None, deadline=None):
        """Hold the lane for all steps, checking cancellation between them."""
        def batch(cancel):
            results = []
            for callback in callbacks:
                if cancel.is_set() or deadline is not None and monotonic() >= deadline:
                    break
                results.append(callback(cancel))
            return results

        return self.execute(session_id, batch, expected_generation=expected_generation,
                            command_id=command_id, deadline=deadline)
