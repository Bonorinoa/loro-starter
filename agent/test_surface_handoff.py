# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Offline tests for the per-profile cross-surface handoff outbox.

Synthetic fixtures only: one profile home per person, no model, provider,
network or production store is touched.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from surface_handoff import HandoffRefused, HandoffStore


class HandoffStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.stores = {}
        for name in ("alice", "bob"):
            home = self.root / name
            home.mkdir(mode=0o700)
            self.stores[name] = HandoffStore(home, name + "-principal")

    def _log(self, name):
        return (self.root / name / "data" / "handoff.jsonl").read_text().splitlines()

    def test_offer_pending_and_receipt_roundtrip(self):
        store = self.stores["alice"]
        hid = store.offer(origin="ptt", target="telegram", kind="artifact",
                          classification="standard", summary="synthetic shared note",
                          ref="https://example.invalid/a/1")
        self.assertRegex(hid, r"^[a-f0-9]{32}$")
        pending = store.pending("telegram")
        self.assertEqual([r["id"] for r in pending], [hid])
        self.assertEqual(pending[0]["origin"], "ptt")
        self.assertEqual(pending[0]["ref"], "https://example.invalid/a/1")
        receipt = store.receive(hid)
        self.assertEqual(receipt["type"], "receipt")
        self.assertEqual(store.pending("telegram"), [])
        # Replaying delivery does not append a second receipt.
        again = store.receive(hid)
        self.assertEqual(again["delivered_at"], receipt["delivered_at"])
        receipts = [json.loads(line) for line in self._log("alice")
                    if json.loads(line)["type"] == "receipt"]
        self.assertEqual(len(receipts), 1)

    def test_telegram_target_refuses_non_standard_privacy(self):
        store = self.stores["alice"]
        for classification in ("private", "pii", "unknown"):
            with self.subTest(classification=classification):
                with self.assertRaises(HandoffRefused):
                    store.offer(origin="ptt", target="telegram", kind="summary",
                                classification=classification, summary="secret")
        self.assertEqual(store.pending("telegram"), [])
        self.assertEqual(self._log("alice"), [])
        # The private surface (ptt) may queue the same content.
        hid = store.offer(origin="telegram", target="ptt", kind="summary",
                          classification="private", summary="private note")
        self.assertEqual([r["id"] for r in store.pending("ptt")], [hid])

    def test_routes_kinds_and_bounds_are_validated(self):
        store = self.stores["alice"]
        with self.assertRaises(HandoffRefused):
            store.offer(origin="ptt", target="ptt", kind="summary", classification="standard", summary="x")
        with self.assertRaises(HandoffRefused):
            store.offer(origin="email", target="telegram", kind="summary", classification="standard", summary="x")
        with self.assertRaises(HandoffRefused):
            store.offer(origin="ptt", target="telegram", kind="fax", classification="standard", summary="x")
        with self.assertRaises(HandoffRefused):
            store.offer(origin="ptt", target="telegram", kind="summary", classification="standard", summary="")
        with self.assertRaises(HandoffRefused):
            store.offer(origin="ptt", target="telegram", kind="summary", classification="standard", summary="x\x00y")
        with self.assertRaises(HandoffRefused):
            store.offer(origin="ptt", target="telegram", kind="summary", classification="standard",
                        summary="x", ref="y" * 201)
        with self.assertRaises(HandoffRefused):
            store.pending("discord")
        self.assertEqual(store.pending("telegram"), [])

    def test_receipt_only_for_a_known_offer(self):
        store = self.stores["alice"]
        with self.assertRaises(HandoffRefused):
            store.receive("0" * 32)
        with self.assertRaises(HandoffRefused):
            store.receive("not-hex")

    def test_cross_profile_isolation(self):
        self.stores["alice"].offer(origin="ptt", target="telegram", kind="artifact",
                                     classification="standard", summary="alice only")
        self.assertEqual(self.stores["bob"].pending("telegram"), [])
        hid = self.stores["alice"].pending("telegram")[0]["id"]
        with self.assertRaises(HandoffRefused):
            self.stores["bob"].receive(hid)

    def test_resolve_returns_content_and_receipt_state_for_this_profile_only(self):
        store = self.stores["alice"]
        ref = "ptt-turn:abc123"
        hid = store.offer(origin="ptt", target="telegram", kind="artifact",
                          classification="standard",
                          summary="REPORT_CANARY https://example.invalid/report", ref=ref)
        resolved = store.resolve(ref)
        self.assertEqual(resolved["ref"], ref)
        self.assertEqual(resolved["handoff_id"], hid)
        self.assertEqual(resolved["summary"], "REPORT_CANARY https://example.invalid/report")
        self.assertEqual((resolved["origin"], resolved["target"]), ("ptt", "telegram"))
        self.assertFalse(resolved["delivered"])
        self.assertIsNone(resolved["delivered_at"])
        receipt = store.receive(hid)
        again = store.resolve(ref)
        self.assertTrue(again["delivered"])
        self.assertEqual(again["delivered_at"], receipt["delivered_at"])
        # The other profile's store cannot resolve someone else's reference.
        with self.assertRaises(HandoffRefused):
            self.stores["bob"].resolve(ref)
        # A later offer with the same ref is the one that resolves.
        hid2 = store.offer(origin="ptt", target="telegram", kind="artifact",
                           classification="standard", summary="second content", ref=ref)
        self.assertEqual(store.resolve(ref)["handoff_id"], hid2)
        # Unknown and malformed references are refused.
        for bad in ("ptt-turn:missing", "", None, 7, "x" * 201, "bad\x00ref"):
            with self.subTest(ref=bad):
                with self.assertRaises(HandoffRefused):
                    store.resolve(bad)

    def test_unsafe_storage_is_refused(self):
        home = self.root / "symlinky"
        home.mkdir(mode=0o700)
        (home / "data").mkdir(mode=0o700)
        target = self.root / "elsewhere.jsonl"
        target.write_text("")
        os.symlink(target, home / "data" / "handoff.jsonl")
        with self.assertRaises(HandoffRefused):
            HandoffStore(home, "principal")

    def test_loose_permissions_are_refused(self):
        home = self.root / "loose"
        home.mkdir(mode=0o700)
        (home / "data").mkdir(mode=0o700)
        path = home / "data" / "handoff.jsonl"
        path.write_text("")
        os.chmod(path, 0o644)
        with self.assertRaises(HandoffRefused):
            HandoffStore(home, "principal")


if __name__ == "__main__":
    unittest.main()
