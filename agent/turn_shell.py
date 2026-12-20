# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Deterministic, stdlib-only turn lifecycle. No backend or network imports."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import stat
import threading
import time
import uuid
from enum import Enum
from datetime import datetime, timezone
from pathlib import Path


class State(str, Enum):
    IDLE = "idle"
    RECORDING = "recording"
    RECEIVED = "received"
    TRANSCRIBING = "transcribing"
    GATED = "gated"
    ADMITTED = "admitted"
    THINKING = "thinking"
    TOOL_WAIT = "tool_wait"
    VERIFYING = "verifying"
    SPEAKING = "speaking"
    DENIED = "denied"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    LOGGED = "logged"


class Surface(str, Enum):
    TEXT = "text"
    VOICE = "voice"


class PrivacyFlag(str, Enum):
    STANDARD = "standard"
    PRIVATE = "private"
    PII = "pii"
    UNKNOWN = "unknown"


class InvalidTransition(ValueError):
    pass


class JournalError(RuntimeError):
    """A journal failure denies further effects; message never contains input."""


class Event(str, Enum):
    TRANSITION = "transition"
    STILL_WORKING = "still_working"
    BACKEND = "backend"


class StaleTurn(ValueError):
    pass


class LimitExceeded(RuntimeError):
    pass


_FAILURES = frozenset({State.DENIED, State.FAILED, State.CANCELLED, State.TIMED_OUT})
_ACTIVE = frozenset(State) - _FAILURES - {State.IDLE, State.LOGGED}
_NEXT = {
    State.IDLE: {State.RECEIVED, State.RECORDING},
    State.RECORDING: {State.RECEIVED},
    State.RECEIVED: {State.TRANSCRIBING, State.GATED},
    State.TRANSCRIBING: {State.GATED},
    State.GATED: {State.ADMITTED},
    State.ADMITTED: {State.THINKING},
    State.THINKING: {State.TOOL_WAIT, State.VERIFYING},
    State.TOOL_WAIT: {State.THINKING},
    State.VERIFYING: {State.SPEAKING, State.LOGGED},
    State.SPEAKING: {State.LOGGED},
    **{state: {State.LOGGED} for state in _FAILURES},
    State.LOGGED: {State.IDLE},
}


class EventLog:
    """Locked, fsynced, hash-chained JSONL in a trusted profile directory.

    Not root-proof WORM storage. Use external checkpoints to detect tail deletion.
    The private append interface is for TurnShell's closed-schema records only.
    """

    MAX_RECORD_BYTES = 4096

    def __init__(self, path: str | Path, *, genesis: str | None = None):
        self.path = Path(path)
        # Chain start of this segment: zeros for the first segment, or the sealed
        # head of the previous segment after rotation (journal_checkpoint.genesis_for).
        if genesis is not None and (not isinstance(genesis, str) or len(genesis) != 64
                                    or any(c not in "0123456789abcdef" for c in genesis)):
            raise ValueError("genesis must be a 64-hex digest")
        self.genesis = genesis or "0" * 64
        self._lock = threading.Lock()

    @staticmethod
    def _canonical(record):
        return json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

    def _open(self):
        # Rotation (journal_checkpoint.seal) renames/unlinks under the same lock;
        # a writer that opened the old path must not append to the sealed inode.
        for _ in range(8):
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
                         | os.O_NONBLOCK, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise JournalError("journal must be a regular file")
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    current = os.stat(self.path, follow_symlinks=False)
                except FileNotFoundError:
                    current = None
                held = os.fstat(fd)
                if current is None or (current.st_dev, current.st_ino) != (held.st_dev, held.st_ino):
                    os.close(fd)
                    continue
                return fd
            except BaseException:
                os.close(fd)
                raise
        raise JournalError("journal path unstable")

    def _scan(self, fd):
        previous = self.genesis
        count = 0
        os.lseek(fd, 0, os.SEEK_SET)
        with os.fdopen(os.dup(fd), "rb") as stream:
            while line := stream.readline(self.MAX_RECORD_BYTES + 1):
                if len(line) > self.MAX_RECORD_BYTES or not line.endswith(b"\n"):
                    raise JournalError("incomplete or oversized journal record")
                record = json.loads(line)
                digest = record.pop("record_hash")
                if record["prev_hash"] != previous or digest != hashlib.sha256(self._canonical(record)).hexdigest():
                    raise JournalError("journal chain mismatch")
                previous = digest
                count += 1
        return {"records": count, "last_hash": previous}

    def verify(self) -> dict:
        """Verify an entire segment; compare last_hash to an external checkpoint."""
        with self._lock:
            fd = None
            try:
                fd = self._open()
                return self._scan(fd)
            except Exception:
                raise JournalError("journal verification failed") from None
            finally:
                if fd is not None:
                    os.close(fd)

    def _append(self, record: dict) -> None:
        with self._lock:
            fd = None
            try:
                fd = self._open()
                tail = self._scan(fd)
                record = dict(record, schema_version=1, event_id=uuid.uuid4().hex,
                              ts_utc=datetime.now(timezone.utc).isoformat(),
                              monotonic_ns=time.monotonic_ns(), prev_hash=tail["last_hash"])
                record["record_hash"] = hashlib.sha256(self._canonical(record)).hexdigest()
                data = self._canonical(record) + b"\n"
                if len(data) > self.MAX_RECORD_BYTES:
                    raise JournalError("oversized journal record")
                while data:
                    written = os.write(fd, data)
                    if written <= 0:
                        raise JournalError("short journal write")
                    data = data[written:]
                os.fsync(fd)
            except Exception:
                raise JournalError("journal append failed") from None
            finally:
                if fd is not None:
                    os.close(fd)


class TurnShell:
    """One shell per turn stream. Tokens fence callbacks from older turns."""

    def __init__(self, log: EventLog, *, clock=time.monotonic, automatic: bool = True):
        self.log = log
        self._state = State.IDLE
        self._generation = 0
        self._lock = threading.RLock()
        self._surface = Surface.TEXT
        self._privacy = PrivacyFlag.UNKNOWN
        self._turn_id = None
        self._clock = clock
        self._automatic = automatic
        self._deadlines = {}
        self._timer = None
        self.cancelled = threading.Event()
        self._tool_hops = 0

    @property
    def state(self) -> State:
        with self._lock:
            return self._state

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def start_turn(self, surface: Surface, *, privacy_flag=PrivacyFlag.UNKNOWN,
                   recording: bool = False) -> int:
        with self._lock:
            if self._state is not State.IDLE:
                raise InvalidTransition("turn already started")
            if not isinstance(surface, Surface) or not isinstance(privacy_flag, PrivacyFlag):
                raise ValueError("surface and privacy flag must be enums")
            if recording and surface is not Surface.VOICE:
                raise InvalidTransition("only voice can record")
            self._surface, self._privacy = surface, privacy_flag
            self._turn_id = uuid.uuid4().hex
            self._generation += 1
            self.cancelled = threading.Event()
            self._tool_hops = 0
            received_at = self._clock()
            self._move(State.RECORDING if recording else State.RECEIVED)
            if recording:
                self._deadlines = {"recording": received_at + 8}
            else:
                self._start_deadlines(received_at)
            self._schedule()
            return self._generation

    def transition(self, target: State, generation: int) -> None:
        with self._lock:
            self._check_token(generation)
            self.check_watchdogs()
            self._check_token(generation)
            if target in {State.IDLE, State.LOGGED}:
                raise InvalidTransition("use end_turn or reset")
            if target is State.TOOL_WAIT and self._state is State.THINKING:
                if self._tool_hops >= 4:
                    self._move(State.FAILED, reason="tool_hop_limit")
                    self._invalidate()
                    self._schedule()
                    raise LimitExceeded("tool hop limit reached")
                self._tool_hops += 1
            received_at = self._clock()
            self._move(target)
            self._deadlines.pop("stage", None)
            if target is State.RECEIVED:
                self._start_deadlines(received_at)
            if target in _FAILURES:
                self._invalidate()
            self._schedule()

    def end_turn(self, generation: int) -> None:
        with self._lock:
            self._check_token(generation)
            self.check_watchdogs()
            self._check_token(generation)
            self._move(State.LOGGED)
            self._deadlines.clear()
            self._schedule()

    def reset(self) -> None:
        with self._lock:
            if self._state is not State.LOGGED:
                raise InvalidTransition("turn must be logged before reset")
            self._move(State.IDLE)

    def emit(self, event: Event, generation: int, *, fields=None, sensitive_fields=()) -> None:
        """Emit metadata only. ALL caller fields/keys are discarded, flagged or not.

        No text hashing, exception repr, or regex PII-detection escape hatch exists.
        Only BACKEND is public; callers cannot forge shell lifecycle events.
        """
        with self._lock:
            self._check_token(generation)
            self.check_watchdogs()
            self._check_token(generation)
            if self._state not in _ACTIVE:
                raise InvalidTransition("no active turn")
            if event is not Event.BACKEND:
                raise ValueError("unsupported backend event")
            self._record(event, fields_present=fields is not None or bool(sensitive_fields))

    def _record(self, event, *, target=None, fields_present=False, reason=None):
        try:
            self.log._append({
                "event": event.value, "turn_id": self._turn_id,
                "generation": self._generation, "surface": self._surface.value,
                "state_from": self._state.value,
                "state_to": (self._state if target is None else target).value,
                "privacy_flag": self._privacy.value,
                "reason_code": reason,
                "sensitive": fields_present or self._privacy is not PrivacyFlag.STANDARD,
                "fields": "[REDACTED]" if fields_present else None,
            })
        except JournalError:
            self._state = State.FAILED
            self._invalidate()
            self._schedule()
            raise

    def _check_token(self, generation: int) -> None:
        if type(generation) is not int or generation != self._generation:
            raise StaleTurn("stale generation")

    def guard(self, generation: int) -> None:
        """Check the liveness fence before accepting output or starting an effect.

        This is not authentication, tool authorization or an atomic external write.
        The adapter must carry this generation to its actual commit boundary too.
        """
        with self._lock:
            self._check_token(generation)
            self.check_watchdogs()
            self._check_token(generation)
            if self._state not in {State.ADMITTED, State.THINKING, State.TOOL_WAIT,
                                   State.VERIFYING, State.SPEAKING}:
                raise InvalidTransition("effect outside admitted turn")

    def arm_watchdog(self, timeout_s: float, generation: int) -> None:
        """Shorten the current stage deadline, never extend the hard turn bound."""
        with self._lock:
            self._check_token(generation)
            self.check_watchdogs()
            self._check_token(generation)
            if self._state not in _ACTIVE:
                raise InvalidTransition("no active turn")
            if type(timeout_s) not in {int, float} or not math.isfinite(timeout_s) or timeout_s <= 0:
                raise ValueError("watchdog interval must be positive and finite")
            deadline = self._clock() + timeout_s
            bounds = [value for key, value in self._deadlines.items() if key != "progress"]
            self._deadlines["stage"] = min(deadline, min(bounds))
            self._schedule()

    def disarm_watchdog(self, generation: int) -> None:
        """Disarm only the optional stage timer; built-in limits cannot be disarmed."""
        with self._lock:
            self._check_token(generation)
            self.check_watchdogs()
            self._check_token(generation)
            self._deadlines.pop("stage", None)
            self._schedule()

    def close(self) -> None:
        """Cancel active work and stop timers; terminal/idle calls are idempotent."""
        with self._lock:
            try:
                if self._state in _ACTIVE:
                    self._move(State.CANCELLED)
                    self._invalidate()
            finally:
                self._deadlines.clear()
                self._schedule()

    def _start_deadlines(self, now):
        self._deadlines = {"progress": now + 6, "turn": now + 12}

    def _invalidate(self):
        self._generation += 1
        self.cancelled.set()
        self._deadlines.clear()

    def check_watchdogs(self) -> None:
        """Also called by an independent timer; safe to poll in deterministic tests."""
        with self._lock:
            now = self._clock()
            expired = [key for key, deadline in self._deadlines.items() if now >= deadline]
            if any(key != "progress" for key in expired):
                trigger = next(key for key in ("turn", "recording", "stage") if key in expired)
                self._move(State.TIMED_OUT, reason=trigger + "_deadline")
                self._invalidate()
            elif "progress" in expired:
                self._record(Event.STILL_WORKING)
                del self._deadlines["progress"]
            self._schedule()

    def _schedule(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._automatic and self._deadlines:
            delay = max(0, min(self._deadlines.values()) - self._clock())
            self._timer = threading.Timer(delay, self._timer_check)
            self._timer.daemon = True
            self._timer.start()

    def _timer_check(self):
        try:
            self.check_watchdogs()
        except JournalError:
            # _record has already invalidated the turn. Never dump file paths or
            # payload exceptions from a timer thread into an inherited logger.
            pass

    def _move(self, target: State, *, reason=None) -> None:
        if not isinstance(target, State):
            raise InvalidTransition("state must be an enum")
        allowed = set(_NEXT[self._state])
        if self._state in _ACTIVE:
            allowed |= _FAILURES
        if self._surface is Surface.TEXT:
            allowed -= {State.RECORDING, State.TRANSCRIBING, State.SPEAKING}
        elif self._state is State.VERIFYING:
            allowed.discard(State.LOGGED)
        if target not in allowed:
            raise InvalidTransition("illegal turn transition")
        self._record(Event.TRANSITION, target=target, reason=reason)
        self._state = target
