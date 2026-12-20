# SPDX-License-Identifier: Apache-2.0
"""Regression contract: profile set is explicit, not a fixed two-person roster.

Synthetic identities only (alice/bob/carol at example.com). No network.
"""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

from egress_proxy import EgressBudget, EgressProxy
from profile_router import ProfileRouter
from turn_shell import PrivacyFlag


def _egress_proxy(metadata, forward):
    """Every proxy in these tests gets its own in-memory aggregate budget."""
    return EgressProxy(metadata, forward, EgressBudget(cap_micros=10_000_000))


class _Response(io.BytesIO):
    status = 200


def _metadata(model):
    return (
        {"data": {"id": model, "endpoints": [{"tag": "fixture", "status": 0}]}},
        {"data": [{"model_id": model, "tag": "fixture", "safety_retention": False}]},
    )


class ProfileSetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="loro-profile-set-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.tmp.cleanup)
        repo = Path(__file__).resolve().parents[1]
        self.assertFalse(Path(self.tmp.name).resolve().is_relative_to(repo))
        self.wires = []

    def _proxy(self):
        def forward(wire):
            self.wires.append(json.loads(json.dumps(wire)))
            body = {"choices": [{"message": {"role": "assistant", "content": "synthetic answer"}}]}
            return _Response(json.dumps(body).encode())

        return _egress_proxy(_metadata, forward)

    def _router(self, identities, *, folder="profiles", **kwargs):
        root = Path(self.tmp.name).resolve() / folder
        return ProfileRouter(root, identities=identities, proxy=self._proxy(), **kwargs)

    def test_derived_set_accepts_a_single_profile(self):
        identities = {("voice", "solo@example.com"): "solo",
                      ("telegram", "solo.chat@example.com"): "solo"}
        router = self._router(identities, folder="one")
        voice = router.context("voice", "solo@example.com")
        chat = router.context("telegram", "solo.chat@example.com")
        self.assertEqual(voice.profile, "solo")
        self.assertEqual(voice.memory_file, chat.memory_file)
        voice.remember("synthetic solo")
        self.assertEqual(chat.read_memory(), ["synthetic solo"])
        self.assertEqual({p.name for p in voice.memory_file.parent.parent.iterdir()}, {"solo"})

    def test_derived_set_accepts_five_unrelated_names(self):
        names = ["n0", "profile_b", "Z-9", "alice", "bob"]
        identities = {}
        for name in names:
            identities[("voice", name + "@example.com")] = name
            identities[("telegram", name + ".chat@example.com")] = name
        router = self._router(identities, folder="many")
        root = router.context("voice", "n0@example.com").memory_file.parent.parent
        self.assertEqual({p.name for p in root.iterdir()}, set(names))
        for name in names:
            ctx = router.context("voice", name + "@example.com")
            self.assertEqual(ctx.profile, name)
            ctx.remember("synthetic " + name)
            other = router.context("telegram", name + ".chat@example.com")
            self.assertEqual(other.read_memory(), ["synthetic " + name])

    def test_explicit_profiles_argument_must_cover_identity_values(self):
        identities = {("voice", "alice@example.com"): "alice",
                      ("telegram", "bob@example.com"): "bob"}
        router = self._router(identities, profiles=["alice", "bob", "carol"])
        root = router.context("voice", "alice@example.com").memory_file.parent.parent
        self.assertEqual({p.name for p in root.iterdir()}, {"alice", "bob", "carol"})
        with self.assertRaises(PermissionError):
            router.context("voice", "carol@example.com")
        with self.assertRaises(ValueError):
            self._router(identities, folder="narrow", profiles=frozenset({"alice"}))

    def test_malformed_profiles_are_rejected_before_any_directory_is_created(self):
        parent = Path(self.tmp.name)
        root = parent / "profiles"
        bad = [
            "../escaped", "alice/../../escaped", "alice/bob", "..", ".", "",
            "alice bob", "a" * 65, "al\u00edce", "alice\x00bob", "~alice",
            "/tmp/loro-export-must-not-create", "alice\\bob", None, 3,
        ]
        for value in bad:
            with self.subTest(value=value):
                before = set(parent.iterdir())
                with self.assertRaises(ValueError):
                    ProfileRouter(root, identities={("voice", "alice@example.com"): value},
                                  proxy=self._proxy())
                self.assertEqual(set(parent.iterdir()), before)
                self.assertFalse((parent / "escaped").exists())
                self.assertFalse(root.exists())
                self.assertFalse(Path("/tmp/loro-export-must-not-create").exists())

    def test_path_traversal_in_explicit_set_does_not_escape_root(self):
        parent = Path(self.tmp.name)
        root = parent / "profiles"
        identities = {("voice", "alice@example.com"): "alice"}
        before = set(parent.iterdir())
        with self.assertRaises(ValueError):
            ProfileRouter(root, identities=identities, proxy=self._proxy(),
                          profiles={"alice", "../escaped", "bob/../../escaped"})
        self.assertEqual(set(parent.iterdir()), before)
        self.assertFalse((parent / "escaped").exists())

    def test_empty_identity_and_profile_mappings_are_rejected(self):
        parent = Path(self.tmp.name)
        root = parent / "profiles"
        identities = {("voice", "alice@example.com"): "alice"}
        cases = [
            {},
            {"identities": {}},
            {"identities": identities, "profiles": set()},
            {"identities": identities, "profiles": []},
            {"identities": identities, "profiles": ()},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                before = set(parent.iterdir())
                with self.assertRaises(ValueError):
                    ProfileRouter(root, proxy=self._proxy(), **kwargs)
                self.assertEqual(set(parent.iterdir()), before)

    def test_profile_string_is_not_split_into_path_components(self):
        parent = Path(self.tmp.name)
        root = parent / "profiles"
        identities = {("voice", "alice@example.com"): "alice"}
        with self.assertRaises(ValueError):
            ProfileRouter(root, identities=identities, proxy=self._proxy(), profiles="alice")
        self.assertFalse(root.exists())
        self.assertFalse((parent / "a").exists())

    def test_each_identity_is_isolated_from_every_other_profile(self):
        names = ["alice", "bob", "carol"]
        identities = {}
        for name in names:
            identities[("voice", name + "@example.com")] = name
            identities[("telegram", name + ".chat@example.com")] = name
        router = self._router(identities, folder="isolated")
        for name in names:
            ctx = router.context("voice", name + "@example.com")
            ctx.remember("secret-for-" + name + "@example.com")
            self.assertEqual(router.voice(name + "@example.com", "synthetic question", privacy_flag=PrivacyFlag.STANDARD),
                             "synthetic answer")
        for name in names:
            ctx = router.context("voice", name + "@example.com")
            self.assertEqual(ctx.read_memory(), ["secret-for-" + name + "@example.com"])
            for other in names:
                if other == name:
                    continue
                for operation in (
                    lambda other=other: ctx.read_memory(profile=other),
                    lambda other=other: ctx.read_session(profile=other),
                    lambda other=other: ctx.read_events(profile=other),
                    lambda other=other: ctx.remember("injected", profile=other),
                    lambda other=other: ctx.call_tool("memory_read", {}, profile=other),
                ):
                    with self.assertRaises(PermissionError):
                        operation()
        for wire in self.wires:
            blob = json.dumps(wire)
            owners = [name for name in names if ("secret-for-" + name + "@example.com") in blob]
            self.assertEqual(len(owners), 1)

    def test_tool_scopes_follow_the_resolved_set(self):
        identities = {("voice", name + "@example.com"): name for name in ("alice", "bob", "carol")}
        with self.assertRaises(ValueError):
            self._router(identities, folder="scopes-bad", tool_scopes={
                "alice": {"memory_read"}, "bob": {"memory_read"},
            })
        router = self._router(identities, folder="scopes-ok", tool_scopes={
            "alice": {"memory_read"}, "bob": {"session_read"}, "carol": {"memory_read", "session_read"},
        })
        carol = router.context("voice", "carol@example.com")
        carol.remember("synthetic carol")
        self.assertEqual(carol.call_tool("memory_read", {}), ["synthetic carol"])
        with self.assertRaises(PermissionError):
            router.context("voice", "bob@example.com").call_tool("memory_read", {})


class PublicSourceCanary(unittest.TestCase):
    def test_exported_modules_do_not_embed_the_retired_roster_names(self):
        retired = ["".join(parts) for parts in (("aug", "usto"), ("gas", "ton"))]
        root = Path(__file__).resolve().parent
        for path in sorted(root.glob("*.py")):
            text = path.read_text(encoding="utf-8").lower()
            for name in retired:
                self.assertNotIn(name, text, path.name)


if __name__ == "__main__":
    unittest.main()
