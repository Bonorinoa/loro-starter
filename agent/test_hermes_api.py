# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Offline HTTP admission tests: a real loopback server, synthetic transport only.

No model, provider, network or production store is touched. The transport stub
emulates the native plugin's leased tool call so the test proves the lease taken
at admission authorizes a write in exactly the calling profile's typed memory.
"""
import http.client
import json
import tempfile
import threading
import unittest
import uuid
from pathlib import Path

from hermes_api import make_server
from hermes_backend import HermesBackend
from typed_memory import TypedMemory

TOKENS = {
    "alice": {"voice": "alice-voice-" + "0" * 32, "text": "alice-text-" + "0" * 32},
    "bob": {"voice": "bob-voice-" + "0" * 32, "text": "bob-text-" + "0" * 32},
}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stores = {}
        for name in ("alice", "bob"):
            home = Path(self.tmp.name).resolve() / name
            home.mkdir(mode=0o700)
            self.stores[name] = TypedMemory(home, uuid.uuid4().hex)
        self.calls = []
        self.backend = HermesBackend(self.stores, send=self.send,
                                     cloud_consent={"alice": True, "bob": True})
        self.server = make_server(self.backend, TOKENS, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def send(self, profile, wire, headers):
        """Emulate the plugin's tool call: the foreground lease authorizes a write
        in exactly this profile's store, under the leased session key."""
        self.calls.append((profile, wire["model"]))
        self.stores[profile].call(
            "remember", {"kind": "fact", "content": "canary-" + profile + "-" + wire["model"]},
            session_key=headers["X-Hermes-Session-Key"], operation_id="tool-1")
        return ({"choices": [{"message": {"role": "assistant", "content": "ok"},
                              "finish_reason": "stop"}]}, "effective-session")

    @staticmethod
    def payload():
        return {"messages": [{"role": "user", "content": "synthetic turn"}],
                "privacy_flag": "standard"}

    def post(self, profile, token, key=None, extra=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        values = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        if key is not None:
            values["Idempotency-Key"] = key
        values.update(extra or {})
        connection.request("POST", "/p/" + profile + "/v1/chat/completions",
                           json.dumps(self.payload() if body is None else body).encode(), values)
        response = connection.getresponse()
        status, raw = response.status, response.read()
        connection.close()
        return status, raw

    def facts(self, profile):
        with self.stores[profile].connect() as db:
            return [row["content"] for row in db.execute("SELECT content FROM facts ORDER BY content")]

    def test_profile_path_and_token_write_only_that_profile_memory(self):
        status, raw = self.post("alice", TOKENS["alice"]["text"], key=uuid.uuid4().hex)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "completed")
        self.assertEqual(self.calls, [("alice", "loro-text")])
        self.assertEqual(self.facts("alice"), ["canary-alice-loro-text"])
        self.assertEqual(self.facts("bob"), [])
        journal = (self.stores["alice"].home / "data/events.jsonl")
        self.assertTrue(journal.exists())
        lines = [json.loads(line) for line in journal.read_text().splitlines()]
        self.assertTrue(lines)
        self.assertNotIn("synthetic turn", " ".join(str(entry) for entry in lines))
        self.assertEqual(len({entry["turn_id"] for entry in lines}), 1)

        status, _ = self.post("bob", TOKENS["bob"]["text"], key=uuid.uuid4().hex)
        self.assertEqual(status, 200)
        self.assertEqual(self.calls, [("alice", "loro-text"), ("bob", "loro-text")])
        self.assertEqual(self.facts("bob"), ["canary-bob-loro-text"])
        self.assertEqual(self.facts("alice"), ["canary-alice-loro-text"])

    def test_voice_token_selects_the_voice_tier(self):
        status, _ = self.post("alice", TOKENS["alice"]["voice"], key=uuid.uuid4().hex)
        self.assertEqual(status, 200)
        self.assertEqual(self.calls, [("alice", "loro-voice")])

    def test_idempotency_key_replays_without_a_second_write(self):
        key = uuid.uuid4().hex
        first = self.post("alice", TOKENS["alice"]["text"], key=key)
        second = self.post("alice", TOKENS["alice"]["text"], key=key)
        self.assertEqual((first[0], second[0]), (200, 200))
        self.assertEqual(first[1], second[1])
        self.assertEqual(len(self.calls), 1)

    def test_other_profiles_token_is_refused_before_any_write(self):
        status, raw = self.post("bob", TOKENS["alice"]["text"], key=uuid.uuid4().hex)
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(raw)["error"]["code"], "unauthorized_route")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.facts("bob"), [])
        self.assertFalse((self.stores["bob"].home / "data/events.jsonl").exists())
        self.assertFalse(self.stores["bob"].has_active_turn())

    def test_unknown_route_and_bad_framing_fail_before_admission(self):
        for profile, token, key, extra in (
            ("unknown", TOKENS["alice"]["text"], uuid.uuid4().hex, {}),
            ("alice", TOKENS["alice"]["voice"], uuid.uuid4().hex, {"Content-Type": "text/plain"}),
            ("alice", TOKENS["alice"]["text"], None, {}),
            ("alice", "not-a-real-token-" + "1" * 32, uuid.uuid4().hex, {}),
        ):
            with self.subTest(profile=profile, key=key):
                status, _ = self.post(profile, token, key=key, extra=extra)
                self.assertGreaterEqual(status, 400)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.facts("alice"), [])

    def test_api_binds_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_bad_startup_tokens_are_rejected(self):
        for tokens in ({}, {"alice": {"voice": "x" * 32, "text": "y" * 32}},
                       {**TOKENS, "bob": {"voice": "z" * 32, "text": "z" * 32}},
                       {**TOKENS, "bob": {"voice": TOKENS["alice"]["voice"], "text": "1" * 32}}):
            with self.subTest(tokens=str(sorted(tokens))):
                with self.assertRaises(ValueError):
                    make_server(self.backend, tokens, port=0)


if __name__ == "__main__":
    unittest.main()
