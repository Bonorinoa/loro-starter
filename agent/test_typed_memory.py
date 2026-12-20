# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Synthetic fixtures only; never opens a real profile or family database."""
import os
from pathlib import Path
import tempfile
import time
import unittest
import uuid


class TypedMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.principal = uuid.uuid4().hex

    def store(self, name="alice"):
        from typed_memory import TypedMemory
        home = self.root / name
        home.mkdir(mode=0o700, exist_ok=True)
        return TypedMemory(home, self.principal)

    def test_explicit_remember_and_recall_are_profile_scoped_and_private(self):
        a, g = self.store(), self.store("bob")
        for store, canary in ((a, "A synthetic canary"), (g, "G synthetic canary")):
            store.admit("turn", "session-key", time.monotonic() + 10)
            result = store.call("remember", {"kind": "preference", "content": canary},
                                session_key="session-key", operation_id="call-1")
            rows = store.call("recall", {"query": "canary"}, session_key="session-key")
            self.assertEqual([r["content"] for r in rows], [canary])
            self.assertEqual(rows[0]["id"], result["id"])
            self.assertEqual(os.stat(store.path).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(store.path.parent).st_mode & 0o777, 0o700)

    def test_mutation_replay_and_owner_predicates_on_both_link_ends(self):
        from typed_memory import TypedMemory, MemoryRefused
        store = self.store()
        other = TypedMemory(store.home, uuid.uuid4().hex)  # adversarial mixed-owner fixture
        for s, key in ((store, "a"), (other, "g")):
            s.admit(key, key, time.monotonic() + 10)
        def remember(s, key, text, op, **extra):
            return s.call("remember", {"kind": "fact", "content": text, **extra},
                          session_key=key, operation_id=op)
        a = remember(store, "a", "old", "1")
        self.assertEqual(remember(store, "a", "old", "1"), a)
        g = remember(other, "g", "foreign", "1")
        with self.assertRaises(MemoryRefused):
            remember(store, "a", "new", "2", supersedes=g["id"])
        b = remember(store, "a", "new", "3", supersedes=a["id"])
        with store.connect() as db:
            # A stale/corrupt lineage pointing at a foreign successor must not
            # allow forget to traverse/delete that successor.
            db.execute("UPDATE facts SET superseded_by=? WHERE id=?", (g["id"], a["id"]))
        with self.assertRaises(MemoryRefused):
            store.call("forget", {"fact_id": a["id"]}, session_key="a", operation_id="4")
        with self.assertRaises(MemoryRefused):
            store.call("forget", {"fact_id": g["id"]}, session_key="a", operation_id="5")
        store.call("forget", {"fact_id": b["id"]}, session_key="a", operation_id="6")
        self.assertEqual(other.call("recall", {}, session_key="g")[0]["content"], "foreign")


    def test_place_alias_is_scoped_bounded_and_rejects_injected_authority(self):
        from typed_memory import MemoryRefused
        a, g = self.store(), self.store("bob")
        for s in (a, g):
            s.admit("turn", "key", time.monotonic() + 10)
        args = {"action": "set", "alias": "Home", "latitude": 10.0, "longitude": 20.0}
        a.call("place_alias", args, session_key="key", operation_id="1")
        self.assertEqual(a.call("place_alias", {"action": "get", "alias": "home"},
                                session_key="key")["latitude"], 10.0)
        self.assertIsNone(g.call("place_alias", {"action": "get", "alias": "home"}, session_key="key"))
        for injected in ({"profile": "bob"}, {"path": "/etc/passwd"}, {"user": "bob"}, {"sql": "SELECT 1"}):
            with self.assertRaises(MemoryRefused):
                a.call("place_alias", {**args, **injected}, session_key="key", operation_id="bad")
        a.call("place_alias", {"action": "delete", "alias": "home"}, session_key="key", operation_id="2")
        self.assertIsNone(a.call("place_alias", {"action": "get", "alias": "home"}, session_key="key"))


    def test_revoked_expired_or_unscoped_turn_cannot_mutate(self):
        from typed_memory import MemoryRefused
        s = self.store()
        s.admit("old", "old", time.monotonic() - 1)
        s.admit("live", "live", time.monotonic() + 10)
        s.revoke("live")
        for key in ("old", "live", "unknown", ""):
            with self.assertRaises(MemoryRefused):
                s.call("remember", {"kind": "fact", "content": "late"},
                       session_key=key, operation_id="1")


if __name__ == "__main__":
    unittest.main()
