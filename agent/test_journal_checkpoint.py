# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Offline tests for sealed-segment journal checkpoints and anchored readback.

Stdlib only; no network, no VPS, no production paths.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

import journal_checkpoint as jc
import turn_shell as shell


def write_turn(path, genesis=None):
    """Append one complete metadata-only turn through the real TurnShell."""
    log = shell.EventLog(path, genesis=genesis or jc.GENESIS)
    turn = shell.TurnShell(log, automatic=False)
    token = turn.start_turn(shell.Surface.TEXT)
    turn.transition(shell.State.GATED, token)
    turn.transition(shell.State.ADMITTED, token)
    turn.transition(shell.State.THINKING, token)
    turn.transition(shell.State.VERIFYING, token)
    turn.end_turn(token)
    turn.reset()
    return log.verify()


class JournalCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log = self.root / "events" / "events.jsonl"
        self.log.parent.mkdir(parents=True)
        self.anchor = self.root / "backups" / "journal-checkpoints.jsonl"

    def seal(self, now):
        return jc.seal(self.log, anchor_path=self.anchor, now=now)

    def seal_record(self, now):
        return self.seal(now)["record"]

    def anchors(self):
        return [json.loads(line) for line in self.anchor.read_text().splitlines()]

    # -- sealing at rotation ------------------------------------------------
    def test_seal_rotates_to_0400_segment_and_appends_chained_anchor(self):
        before = write_turn(self.log)
        raw = self.log.read_bytes()
        stamp = 1797744000.0  # fixed UTC instant; only ordering matters
        out = self.seal(stamp)
        rec = out["record"]

        self.assertTrue(out["sealed"])
        sealed = self.log.parent / "sealed" / rec["sealed"]
        self.assertTrue(sealed.is_file())
        self.assertEqual(stat.S_IMODE(sealed.stat().st_mode), 0o400)
        self.assertEqual(sealed.read_bytes(), raw)
        self.assertFalse(self.log.exists(), "active segment must be rotated away")
        self.assertEqual(rec["records"], before["records"])
        self.assertEqual(rec["chain_head"], before["last_hash"])
        self.assertEqual(rec["segment_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(rec["prev_anchor_hash"], jc.GENESIS)
        self.assertEqual(rec["anchor_hash"], hashlib.sha256(jc._canonical(
            {k: v for k, v in rec.items() if k != "anchor_hash"})).hexdigest())

        # next segment chains from the sealed head
        log2 = shell.EventLog(self.log, genesis=jc.genesis_for(self.log))
        self.assertEqual(jc.genesis_for(self.log), before["last_hash"])
        write_turn(self.log, genesis=jc.genesis_for(self.log))
        self.assertTrue(self.log.exists())
        self.assertTrue(log2.path.exists())
        first = json.loads(self.log.read_text().splitlines()[0])
        self.assertEqual(first["prev_hash"], before["last_hash"])

        rec2 = self.seal_record(stamp + 86400)
        self.assertEqual(rec2["prev_anchor_hash"], rec["anchor_hash"])
        self.assertEqual(len(self.anchors()), 2)
        self.assertNotEqual(rec2["sealed"], rec["sealed"])

    def test_empty_or_missing_segment_is_not_sealed(self):
        self.assertEqual(jc.seal(self.log, anchor_path=self.anchor)["sealed"], False)
        self.assertFalse(self.anchor.exists())
        self.log.write_bytes(b"")
        out = self.seal(1.0)
        self.assertEqual(out["sealed"], False)
        self.assertEqual(out["reason"], "empty_segment")
        self.assertFalse(self.anchor.exists())

    def test_seal_refuses_tampered_active_segment_and_leaves_it_alone(self):
        write_turn(self.log)
        lines = self.log.read_text().splitlines()
        rec = json.loads(lines[1])
        rec["state_to"] = "idle"
        lines[1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
        tampered = ("\n".join(lines) + "\n").encode()
        self.log.write_bytes(tampered)
        with self.assertRaises(jc.CheckpointError):
            self.seal(1.0)
        self.assertEqual(self.log.read_bytes(), tampered)
        self.assertFalse((self.log.parent / "sealed").exists())
        self.assertFalse(self.anchor.exists())

    def test_failed_anchor_write_leaves_active_segment_and_no_sealed_copy(self):
        write_turn(self.log)
        before = self.log.read_bytes()
        # A directory cannot be opened as the anchor file.
        with self.assertRaises((jc.CheckpointError, OSError)):
            jc.seal(self.log, anchor_path=self.root, now=1.0)
        self.assertEqual(self.log.read_bytes(), before)
        sealed = self.log.parent / "sealed"
        self.assertEqual(list(sealed.glob("*.jsonl")) if sealed.exists() else [], [])

    # -- anchored readback ---------------------------------------------------
    def test_readback_proves_anchor_matches_local_log(self):
        write_turn(self.log)
        self.seal(1797744000.0)
        write_turn(self.log, genesis=jc.genesis_for(self.log))
        report = jc.verify([self.log], anchor_path=self.anchor)
        self.assertTrue(report["ok"])
        self.assertEqual(report["anchor_records"], 1)
        info = report["logs"][str(self.log.resolve())]
        self.assertEqual(info["anchored_records"], 7)
        self.assertEqual(info["checkpoints"], 1)
        self.assertEqual(info["active"]["records"], 7)
        self.assertTrue(info["active"]["present"])

    def test_readback_and_prune_after_retention(self):
        write_turn(self.log)
        self.seal(1797744000.0)
        # 13 days later: nothing pruned, segment still anchored and verified.
        self.assertEqual(jc.prune(self.log, anchor_path=self.anchor,
                                  now=1797744000.0 + 13 * 86400), [])
        self.assertTrue(jc.verify([self.log], anchor_path=self.anchor)["ok"])
        # 15 days later: the old sealed segment is deleted and recorded.
        pruned = jc.prune(self.log, anchor_path=self.anchor,
                          now=1797744000.0 + 15 * 86400)
        self.assertEqual(len(pruned), 1)
        self.assertFalse((self.log.parent / "sealed" / pruned[0]).exists())
        kinds = [r["kind"] for r in self.anchors()]
        self.assertEqual(kinds, ["journal.checkpoint", "journal.pruned"])
        report = jc.verify([self.log], anchor_path=self.anchor,
                           now=1797744000.0 + 15 * 86400)
        self.assertTrue(report["ok"])
        self.assertFalse(report["logs"][str(self.log.resolve())]["active"]["present"])

    # -- tamper detection ----------------------------------------------------
    def test_tampered_sealed_segment_is_detected(self):
        write_turn(self.log)
        rec = self.seal_record(1797744000.0)
        sealed = self.log.parent / "sealed" / rec["sealed"]
        os.chmod(sealed, 0o600)
        raw = bytearray(sealed.read_bytes())
        raw[10] = ord("X") if raw[10] != ord("X") else ord("Y")
        sealed.write_bytes(bytes(raw))
        os.chmod(sealed, 0o400)
        with self.assertRaises(jc.CheckpointError):
            jc.verify([self.log], anchor_path=self.anchor)

    def test_deleted_sealed_segment_is_detected(self):
        write_turn(self.log)
        rec = self.seal_record(1797744000.0)
        os.unlink(self.log.parent / "sealed" / rec["sealed"])
        with self.assertRaises(jc.CheckpointError):
            jc.verify([self.log], anchor_path=self.anchor)

    def test_rewritten_active_segment_is_detected(self):
        write_turn(self.log)
        self.seal(1797744000.0)
        # A fresh chain from the zero genesis cannot continue the sealed head.
        write_turn(self.log)
        with self.assertRaises(jc.CheckpointError):
            jc.verify([self.log], anchor_path=self.anchor)

    def test_tampered_or_truncated_anchor_file_is_detected(self):
        write_turn(self.log)
        self.seal(1797744000.0)
        write_turn(self.log, genesis=jc.genesis_for(self.log))
        self.seal(1797744000.0 + 86400)
        lines = self.anchor.read_text().splitlines()
        self.assertEqual(len(lines), 2)

        # Drop the last anchor line: its sealed segment becomes unreferenced.
        self.anchor.write_text(lines[0] + "\n")
        with self.assertRaises(jc.CheckpointError):
            jc.verify([self.log], anchor_path=self.anchor)

        # Edit a field: the anchor hash chain no longer matches.
        bad = json.loads(lines[0])
        bad["records"] = 99
        self.anchor.write_text(json.dumps(bad, sort_keys=True,
                                          separators=(",", ":")) + "\n" + lines[1] + "\n")
        with self.assertRaises(jc.CheckpointError):
            jc.verify([self.log], anchor_path=self.anchor)

        self.anchor.unlink()
        with self.assertRaises(jc.CheckpointError):
            jc.verify([self.log], anchor_path=self.anchor)

    def test_unreferenced_sealed_segment_is_detected(self):
        write_turn(self.log)
        self.seal_record(1797744000.0)
        stray = self.log.parent / "sealed" / (
            "events.jsonl-20260101T000000Z-" + "a" * 16 + ".jsonl")
        stray.write_bytes(b"{}\n")
        stray.chmod(0o400)
        with self.assertRaises(jc.CheckpointError):
            jc.verify([self.log], anchor_path=self.anchor)
        stray.unlink()
        self.assertTrue(jc.verify([self.log], anchor_path=self.anchor)["ok"])

    # -- what the nightly backup bundles ------------------------------------
    def test_backup_seals_prunes_and_bundles_segments_and_anchor(self):
        old = 1797744000.0
        write_turn(self.log)
        self.seal(old)
        write_turn(self.log, genesis=jc.genesis_for(self.log))
        dest = self.root / "work" / "journal"
        out = jc.backup(dest, anchor_path=self.anchor,
                        dirs=[self.log.parent], now=old + 2 * 86400)
        self.assertEqual(len(out["sealed"]), 1)
        self.assertEqual(out["pruned"], [])
        files = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
        self.assertIn("journal-checkpoints.jsonl", files)
        self.assertEqual(sum("/sealed/" in f and f.endswith(".jsonl") for f in files), 2)
        self.assertEqual((dest / "journal-checkpoints.jsonl").read_bytes(),
                         self.anchor.read_bytes())
        # A legacy non-chained file in the same directory is left untouched.
        legacy = self.log.parent / "call_legacy.jsonl"
        legacy.write_text('{"event":"call.started"}\n')
        out2 = jc.backup(self.root / "work2" / "journal", anchor_path=self.anchor,
                         dirs=[self.log.parent], now=old + 16 * 86400)
        self.assertEqual(out2["sealed"], [])
        self.assertEqual(len(out2["pruned"]), 1)
        self.assertFalse(any("call_legacy" in f for f in out2["files"]))
        self.assertTrue(legacy.exists())


if __name__ == "__main__":
    unittest.main()
