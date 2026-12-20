# SPDX-License-Identifier: Apache-2.0
"""Privacy admission regressions: no real inference or external network."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from egress_proxy import EgressBudget, EgressProxy
from profile_router import ProfileRouter
from turn_shell import PrivacyFlag


def _egress_proxy(metadata, forward):
    """Every proxy in these tests gets its own in-memory aggregate budget."""
    return EgressProxy(metadata, forward, EgressBudget(cap_micros=10_000_000))


class RouterPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.tmp.cleanup)
        self.effects = []

        def metadata(model):
            self.effects.append("metadata")
            return ({"data": {"id": model, "endpoints": [{"tag": "fixture", "status": 0}]}},
                    {"data": [{"model_id": model, "tag": "fixture", "safety_retention": False}]})

        class Response(io.BytesIO):
            status = 200

        def forward(wire):
            self.effects.append("inference")
            return Response(json.dumps({"choices": [{"message": {"content": "synthetic answer"}}]}).encode())

        self.router = ProfileRouter(Path(self.tmp.name).resolve() / "profiles",
                                    identities={("voice", "alice@example.com"): "alice",
                                                ("telegram", "alice.chat@example.com"): "alice"},
                                    proxy=_egress_proxy(metadata, forward))

    def test_case_alias_profiles_are_rejected_before_storage(self):
        cases = [
            ({("voice", "a@example.com"): "alice", ("voice", "b@example.com"): "ALICE"}, None),
            ({("voice", "a@example.com"): "alice"}, ["alice", "ALICE"]),
        ]
        for identities, explicit in cases:
            folder = Path(self.tmp.name).resolve() / "case-alias"
            with self.subTest(profiles=explicit):
                with self.assertRaises(ValueError):
                    ProfileRouter(folder, identities=identities,
                                  profiles=explicit, proxy=self.router._proxy)
                self.assertFalse(folder.exists())

    def test_unspecified_privacy_refuses_before_any_external_effect(self):
        for method, principal in ((self.router.voice, "alice@example.com"),
                                  (self.router.telegram, "alice.chat@example.com")):
            with self.subTest(method=method.__name__):
                with self.assertRaises(PermissionError):
                    method(principal, "synthetic private payload")
                self.assertEqual(self.effects, [])

    def test_restricted_and_invalid_privacy_flags_cannot_admit_cloud(self):
        for flag in (PrivacyFlag.UNKNOWN, PrivacyFlag.PRIVATE, PrivacyFlag.PII,
                     "standard", None, True):
            for method, principal in ((self.router.voice, "alice@example.com"),
                                      (self.router.telegram, "alice.chat@example.com")):
                with self.subTest(flag=flag, method=method.__name__):
                    with self.assertRaises(PermissionError):
                        method(principal, "synthetic payload", privacy_flag=flag)
                    self.assertEqual(self.effects, [])

    def test_explicit_standard_attestation_allows_synthetic_turn(self):
        answer = self.router.voice("alice@example.com", "synthetic public question",
                                   privacy_flag=PrivacyFlag.STANDARD)
        self.assertEqual(answer, "synthetic answer")
        self.assertEqual(self.effects, ["metadata", "inference"])
        events = self.router.context("voice", "alice@example.com").read_events()
        self.assertTrue(events)
        self.assertTrue(all(row["privacy_flag"] == "standard" for row in events))


if __name__ == "__main__":
    unittest.main()
