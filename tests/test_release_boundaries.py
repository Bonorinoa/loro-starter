# SPDX-License-Identifier: Apache-2.0
"""Focused release-gate tests for independently identified mutation survivors."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from egress_proxy import EgressBudget, EgressProxy, TEXT_MODELS
from profile_router import BackendUnavailable, ProfileRouter
from turn_shell import EventLog, JournalError, PrivacyFlag, TurnShell


def _egress_proxy(metadata, forward):
    """Every proxy in these tests gets its own in-memory aggregate budget."""
    return EgressProxy(metadata, forward, EgressBudget(cap_micros=10_000_000))


class ReleaseBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_standalone_journal_rejects_symlink_to_empty_valid_target(self):
        target = self.root / "empty-valid.jsonl"
        target.write_bytes(b"")
        link = self.root / "journal.jsonl"
        link.symlink_to(target)
        with self.assertRaises(JournalError):
            EventLog(link).verify()
        self.assertEqual(target.read_bytes(), b"")

    def test_multiple_eligible_endpoints_still_pin_exactly_one(self):
        model = TEXT_MODELS[0]
        endpoints = [{"tag": name, "status": 0} for name in ("zulu", "alpha")]
        eligible = [{"model_id": model, "tag": item["tag"], "safety_retention": False}
                    for item in endpoints]
        wires = []
        proxy = _egress_proxy(lambda _: ({"data": {"id": model, "endpoints": endpoints}},
                                      {"data": eligible}), wires.append)
        proxy.open("text", {"model": model, "messages": []})
        self.assertEqual(wires[0]["provider"]["only"], ["alpha"])
        self.assertIs(wires[0]["provider"]["allow_fallbacks"], False)

    def test_cancellation_after_metadata_guard_blocks_inference_effect(self):
        shells = []
        forwards = []

        class CapturedShell(TurnShell):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                shells.append(self)

        class CancelAfterMetadata(dict):
            def __getitem__(self, key):
                # EgressProxy accesses detail only AFTER guarded_metadata returns.
                # Cancel in that deterministic gap; the forward fence must bite.
                if key == "data":
                    shells[0].close()
                return super().__getitem__(key)

        def metadata(model):
            return (CancelAfterMetadata(data={"id": model, "endpoints": [{"tag": "fixture", "status": 0}]}),
                    {"data": [{"model_id": model, "tag": "fixture", "safety_retention": False}]})

        class Response(io.BytesIO):
            status = 200

        def forward(wire):
            forwards.append(wire)
            return Response(json.dumps({"choices": [{"message": {"content": "synthetic"}}]}).encode())

        router = ProfileRouter(self.root / "profiles",
                               identities={("voice", "alice@example.com"): "alice"},
                               proxy=_egress_proxy(metadata, forward))
        with patch("profile_router.TurnShell", CapturedShell):
            with self.assertRaises(BackendUnavailable):
                router.voice("alice@example.com", "synthetic", privacy_flag=PrivacyFlag.STANDARD)
        self.assertEqual(forwards, [])
        self.assertEqual(len(shells), 1)
        self.assertTrue(shells[0].cancelled.is_set())


if __name__ == "__main__":
    unittest.main()
