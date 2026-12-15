# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Offline tests for the deterministic turn shell (synthetic data only)."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import turn_shell as shell


class TurnShellTest(unittest.TestCase):
    def setUp(self):

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "events.jsonl"

    def test_illegal_transition_leaves_state_and_journal_unchanged(self):
        turn = shell.TurnShell(shell.EventLog(self.path), automatic=False)
        token = turn.start_turn(shell.Surface.TEXT)
        before = self.path.read_bytes()
        with self.assertRaises(shell.InvalidTransition):
            turn.transition(shell.State.SPEAKING, token)
        self.assertEqual(turn.state, shell.State.RECEIVED)
        self.assertEqual(self.path.read_bytes(), before)


    def test_turn_deadline_forces_safe_state_and_fences_late_callback(self):
        clock = FakeClock()
        turn = shell.TurnShell(shell.EventLog(self.path), clock=clock, automatic=False)
        token = turn.start_turn(shell.Surface.TEXT)
        clock.now = 6
        turn.check_watchdogs()
        turn.check_watchdogs()
        records = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual(sum(r["event"] == "still_working" for r in records), 1)
        clock.now = 12
        turn.check_watchdogs()
        self.assertEqual(turn.state, shell.State.TIMED_OUT)
        self.assertTrue(turn.cancelled.is_set())
        self.assertEqual(json.loads(self.path.read_text().splitlines()[-1])["reason_code"],
                         "turn_deadline")
        with self.assertRaises(shell.StaleTurn):
            turn.transition(shell.State.GATED, token)
        before = self.path.read_bytes()
        turn.check_watchdogs()
        self.assertEqual(self.path.read_bytes(), before)

    def test_text_and_voice_successful_lifecycle(self):
        for surface in shell.Surface:
            path = self.path.with_name(surface.value + ".jsonl")
            turn = shell.TurnShell(shell.EventLog(path), automatic=False)
            token = turn.start_turn(surface, recording=surface is shell.Surface.VOICE)
            if surface is shell.Surface.VOICE:
                turn.transition(shell.State.RECEIVED, token)
                turn.transition(shell.State.TRANSCRIBING, token)
            for state in (shell.State.GATED, shell.State.ADMITTED, shell.State.THINKING,
                          shell.State.TOOL_WAIT, shell.State.THINKING, shell.State.VERIFYING):
                turn.transition(state, token)
            if surface is shell.Surface.VOICE:
                turn.transition(shell.State.SPEAKING, token)
            turn.end_turn(token)
            with self.assertRaises(shell.InvalidTransition):
                turn.end_turn(token)
            turn.reset()
            self.assertEqual(turn.state, shell.State.IDLE)
            turn.start_turn(surface)
            with self.assertRaises(shell.StaleTurn):
                turn.transition(shell.State.GATED, token)


    def test_sensitive_fields_and_unknown_keys_never_reach_disk(self):
        turn = shell.TurnShell(shell.EventLog(self.path), automatic=False)
        token = turn.start_turn(shell.Surface.TEXT, privacy_flag=shell.PrivacyFlag.PII)
        turn.emit(shell.Event.BACKEND, token,
                  fields={"transcript": "Synthetic Name, test@example.invalid",
                          "secret-in-a-key@example.invalid": {"url": "https://private.invalid"}},
                  sensitive_fields={"transcript"})
        record = json.loads(self.path.read_text().splitlines()[-1])
        self.assertEqual(record["fields"], "[REDACTED]")
        self.assertTrue(record["sensitive"])
        self.assertEqual(record["privacy_flag"], "pii")
        for secret in ("Synthetic Name", "example.invalid", "private.invalid", "transcript"):
            self.assertNotIn(secret, self.path.read_text())
        with self.assertRaises(ValueError):
            turn.emit("secret@example.invalid", token)

    def test_journal_is_chained_append_only_across_instances(self):
        first = shell.TurnShell(shell.EventLog(self.path), automatic=False)
        token = first.start_turn(shell.Surface.TEXT)
        before = self.path.read_bytes()
        first.emit(shell.Event.BACKEND, token)
        second = shell.TurnShell(shell.EventLog(self.path), automatic=False)
        second.start_turn(shell.Surface.TEXT)
        self.assertTrue(self.path.read_bytes().startswith(before))
        self.assertEqual(shell.EventLog(self.path).verify()["records"], 3)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        tampered = self.path.read_text().replace('"unknown"', '"standard"', 1)
        self.path.write_text(tampered)
        before = self.path.read_bytes()
        with self.assertRaises(shell.JournalError):
            first.emit(shell.Event.BACKEND, token)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(first.state, shell.State.FAILED)
        self.assertTrue(first.cancelled.is_set())

    def test_log_failure_denies_admission_and_invalidates_token(self):
        turn = shell.TurnShell(shell.EventLog(self.path), automatic=False)
        token = turn.start_turn(shell.Surface.TEXT)
        turn.transition(shell.State.GATED, token)
        # A synthetic corrupt/incomplete tail must never be silently repaired.
        with self.path.open("ab") as stream:
            stream.write(b'{"incomplete":')
        with self.assertRaises(shell.JournalError):
            turn.transition(shell.State.ADMITTED, token)
        self.assertEqual(turn.state, shell.State.FAILED)
        with self.assertRaises(shell.StaleTurn):
            turn.transition(shell.State.THINKING, token)

    def test_symlink_journal_is_refused_without_touching_target(self):
        target = self.path.with_name("target")
        target.write_text("do not change")
        self.path.symlink_to(target)
        turn = shell.TurnShell(shell.EventLog(self.path), automatic=False)
        with self.assertRaises(shell.JournalError):
            turn.start_turn(shell.Surface.TEXT)
        self.assertEqual(target.read_text(), "do not change")
        self.assertEqual(turn.state, shell.State.FAILED)


    def admitted_turn(self, *, clock=None, automatic=False):
        kwargs = {"automatic": automatic}
        if clock is not None:
            kwargs["clock"] = clock
        turn = shell.TurnShell(shell.EventLog(self.path), **kwargs)
        token = turn.start_turn(shell.Surface.TEXT)
        for state in (shell.State.GATED, shell.State.ADMITTED, shell.State.THINKING):
            turn.transition(state, token)
        return turn, token

    def test_watchdog_arm_disarm_and_no_extending_deadline(self):
        clock = FakeClock()
        turn, token = self.admitted_turn(clock=clock)
        turn.arm_watchdog(2, token)
        clock.now = 1
        turn.arm_watchdog(10, token)  # Must not extend the existing stage bound.
        clock.now = 2
        turn.check_watchdogs()
        self.assertEqual(turn.state, shell.State.TIMED_OUT)
        turn.end_turn(turn.generation)
        turn.reset()
        clock.now = 10
        token = turn.start_turn(shell.Surface.TEXT)
        turn.arm_watchdog(1, token)
        turn.disarm_watchdog(token)
        clock.now = 12
        turn.check_watchdogs()
        self.assertEqual(turn.state, shell.State.RECEIVED)
        clock.now = 22  # Disarming a stage never disarms the hard turn deadline.
        turn.check_watchdogs()
        self.assertEqual(turn.state, shell.State.TIMED_OUT)

    def test_real_timer_fires_without_backend_polling(self):
        turn, token = self.admitted_turn(automatic=True)
        self.addCleanup(turn.close)
        cancelled = turn.cancelled
        turn.arm_watchdog(0.01, token)
        self.assertTrue(cancelled.wait(2), "independent watchdog did not fire")
        self.assertEqual(turn.state, shell.State.TIMED_OUT)

    def test_runaway_tool_loop_is_stopped_at_four_hops(self):
        turn, token = self.admitted_turn()
        for _ in range(4):
            turn.transition(shell.State.TOOL_WAIT, token)
            turn.transition(shell.State.THINKING, token)
        with self.assertRaises(shell.LimitExceeded):
            turn.transition(shell.State.TOOL_WAIT, token)
        self.assertEqual(turn.state, shell.State.FAILED)
        with self.assertRaises(shell.StaleTurn):
            turn.guard(token)

    def test_cancel_and_close_invalidate_callbacks(self):
        turn, token = self.admitted_turn()
        turn.guard(token)
        turn.transition(shell.State.CANCELLED, token)
        self.assertTrue(turn.cancelled.is_set())
        with self.assertRaises(shell.StaleTurn):
            turn.guard(token)
        turn.end_turn(turn.generation)
        turn.reset()
        token = turn.start_turn(shell.Surface.TEXT)
        turn.close()
        turn.close()
        self.assertEqual(turn.state, shell.State.CANCELLED)
        with self.assertRaises(shell.StaleTurn):
            turn.emit(shell.Event.BACKEND, token)

    def test_guard_refuses_effects_before_admission_or_after_deadline(self):
        clock = FakeClock()
        turn = shell.TurnShell(shell.EventLog(self.path), clock=clock, automatic=False)
        token = turn.start_turn(shell.Surface.TEXT)
        with self.assertRaises(shell.InvalidTransition):
            turn.guard(token)
        turn.transition(shell.State.GATED, token)
        turn.transition(shell.State.ADMITTED, token)
        turn.guard(token)
        clock.now = 12
        with self.assertRaises(shell.StaleTurn):
            turn.guard(token)
        self.assertEqual(turn.state, shell.State.TIMED_OUT)


    def test_stage_deadline_does_not_turn_progress_notice_into_timeout(self):
        clock = FakeClock()
        turn, token = self.admitted_turn(clock=clock)
        turn.arm_watchdog(10, token)
        clock.now = 6
        turn.check_watchdogs()
        self.assertEqual(turn.state, shell.State.THINKING)
        clock.now = 10
        turn.check_watchdogs()
        self.assertEqual(turn.state, shell.State.TIMED_OUT)

    def test_deadline_includes_start_journal_latency(self):
        clock = FakeClock()

        class SlowLog(shell.EventLog):
            def _append(self, record):
                super()._append(record)
                clock.now += 2

        turn = shell.TurnShell(SlowLog(self.path), clock=clock, automatic=False)
        turn.start_turn(shell.Surface.TEXT)
        clock.now = 12
        turn.check_watchdogs()
        self.assertEqual(turn.state, shell.State.TIMED_OUT)

    def test_fsync_failure_fails_closed_with_sanitized_exception(self):
        turn, token = self.admitted_turn()
        with patch.object(shell.os, "fsync", side_effect=OSError("synthetic private exception")):
            with self.assertRaises(shell.JournalError) as caught:
                turn.emit(shell.Event.BACKEND, token)
        self.assertNotIn("private exception", str(caught.exception))
        self.assertEqual(turn.state, shell.State.FAILED)
        self.assertTrue(turn.cancelled.is_set())

    def test_multiple_writers_serialize_complete_chained_records(self):
        barrier = threading.Barrier(4)
        failures = []

        def write():
            try:
                turn = shell.TurnShell(shell.EventLog(self.path), automatic=False)
                barrier.wait(timeout=2)
                token = turn.start_turn(shell.Surface.TEXT)
                for _ in range(8):
                    turn.emit(shell.Event.BACKEND, token)
            except Exception as exc:
                failures.append(exc)

        threads = [threading.Thread(target=write) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(shell.EventLog(self.path).verify()["records"], 4 * 9)

    def test_invalid_watchdog_intervals_do_not_change_active_turn(self):
        turn, token = self.admitted_turn()
        for interval in (0, -1, float("inf"), float("nan"), True, "private"):
            with self.subTest(interval=interval), self.assertRaises(ValueError):
                turn.arm_watchdog(interval, token)
        self.assertEqual(turn.state, shell.State.THINKING)

    def test_recording_deadline_and_all_terminal_states(self):
        clock = FakeClock()
        turn = shell.TurnShell(shell.EventLog(self.path), clock=clock, automatic=False)
        turn.start_turn(shell.Surface.VOICE, recording=True)
        clock.now = 8
        turn.check_watchdogs()
        self.assertEqual(turn.state, shell.State.TIMED_OUT)
        turn.end_turn(turn.generation)
        turn.reset()
        for terminal in (shell.State.DENIED, shell.State.FAILED, shell.State.CANCELLED):
            token = turn.start_turn(shell.Surface.TEXT)
            turn.transition(terminal, token)
            turn.end_turn(turn.generation)
            turn.reset()

    def test_empty_standard_payload_is_not_sensitive_but_unflagged_text_is(self):
        turn = shell.TurnShell(shell.EventLog(self.path), automatic=False)
        token = turn.start_turn(shell.Surface.TEXT, privacy_flag=shell.PrivacyFlag.STANDARD)
        turn.emit(shell.Event.BACKEND, token)
        self.assertFalse(json.loads(self.path.read_text().splitlines()[-1])["sensitive"])
        turn.emit(shell.Event.BACKEND, token, fields={"x": "test@example.invalid"})
        self.assertTrue(json.loads(self.path.read_text().splitlines()[-1])["sensitive"])
        self.assertNotIn("example.invalid", self.path.read_text())

    def test_oversized_or_partial_journal_is_never_extended(self):
        for data in (b"x" * 4097 + b"\n", b"{}"):
            self.path.write_bytes(data)
            turn = shell.TurnShell(shell.EventLog(self.path), automatic=False)
            with self.assertRaises(shell.JournalError):
                turn.start_turn(shell.Surface.TEXT)
            self.assertEqual(self.path.read_bytes(), data)


class FakeClock:
    now = 0.0

    def __call__(self):
        return self.now


if __name__ == "__main__":
    unittest.main()
