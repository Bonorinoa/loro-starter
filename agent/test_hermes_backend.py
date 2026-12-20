# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
import concurrent.futures
import json
from pathlib import Path
import tempfile
import threading
import unittest
import uuid

from typed_memory import TypedMemory


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stores = {}
        for name in ("alice", "bob"):
            home = Path(self.tmp.name).resolve() / name
            home.mkdir(mode=0o700)
            self.stores[name] = TypedMemory(home, uuid.uuid4().hex)
        self.calls = []

    def backend(self, send=None):
        from hermes_backend import HermesBackend
        return HermesBackend(self.stores, send=send or self.send, cloud_consent={"alice": True, "bob": True})

    def send(self, profile, payload, headers):
        self.calls.append((profile, payload, headers))
        return {"choices": [{"message": {"role": "assistant", "content": "synthetic answer"}, "finish_reason": "stop"}]}, "effective-session"

    @staticmethod
    def payload(**kwargs):
        return {"messages": [{"role": "user", "content": "synthetic text"}], "privacy_flag": "standard", **kwargs}

    def test_shell_admission_precedes_api_and_retries_do_not_execute_again(self):
        backend = self.backend()
        key = uuid.uuid4().hex
        result = backend.turn("alice", "text", self.payload(), key)
        self.assertEqual(backend.turn("alice", "text", self.payload(), key), result)
        self.assertEqual(len(self.calls), 1)
        profile, wire, headers = self.calls[0]
        self.assertEqual(profile, "alice")
        self.assertEqual(headers["Idempotency-Key"], result["turn_id"])
        self.assertEqual(wire["model"], "loro-text")
        self.assertEqual(wire["stream"], False)
        events = [json.loads(line) for line in (self.stores[profile].home / "data/events.jsonl").read_text().splitlines()]
        self.assertEqual({e["turn_id"] for e in events}, {result["turn_id"]})
        self.assertEqual(events[-1]["state_to"], "logged")
        self.assertNotIn("synthetic text", json.dumps(events))


    def test_foreground_is_single_per_principal_and_profiles_overlap(self):
        from hermes_backend import BackendRefused
        entered, release = threading.Event(), threading.Event()
        def slow(profile, payload, headers):
            entered.set()
            release.wait(2)
            return self.send(profile, payload, headers)
        backend = self.backend(slow)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            first = pool.submit(backend.turn, "alice", "text", self.payload(), uuid.uuid4().hex)
            self.assertTrue(entered.wait(1))
            try:
                with self.assertRaises(BackendRefused):
                    backend.turn("alice", "voice", self.payload(), uuid.uuid4().hex)
            finally:
                release.set()
            first.result(2)

    def test_cross_profile_conversation_and_private_turn_are_refused(self):
        from hermes_backend import BackendRefused
        backend = self.backend()
        result = backend.turn("alice", "text", self.payload(), uuid.uuid4().hex)
        count = len(self.calls)
        for profile, payload in (("bob", self.payload(conversation_id=result["conversation_id"])),
                                 ("alice", self.payload(privacy_flag="unknown")),
                                 ("alice", self.payload(profile="bob"))):
            with self.assertRaises(BackendRefused):
                backend.turn(profile, "text", payload, uuid.uuid4().hex)
        self.assertEqual(len(self.calls), count)

if __name__ == "__main__":
    unittest.main()
