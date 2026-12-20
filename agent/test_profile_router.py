# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Synthetic, offline integration tests. No installed family state or model calls."""
import io
import json
from pathlib import Path
import tempfile
import unittest

from egress_proxy import EgressBudget, EgressProxy, VOICE_MODELS, TEXT_MODELS

from profile_router import ProfileRouter
from turn_shell import PrivacyFlag


def _egress_proxy(metadata, forward):
    """Every proxy in these tests gets its own in-memory aggregate budget."""
    return EgressProxy(metadata, forward, EgressBudget(cap_micros=10_000_000))


IDENTITIES = {("voice", "alice@example.com"): "alice", ("telegram", "alice.chat@example.com"): "alice",
              ("voice", "bob@example.com"): "bob", ("telegram", "bob.chat@example.com"): "bob"}


class Response(io.BytesIO):
    status = 200


def metadata(model):
    return ({"data": {"id": model, "endpoints": [{"tag": "fixture", "status": 0}]}},
            {"data": [{"model_id": model, "tag": "fixture", "safety_retention": False}]})


class ProfileRouterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.wires = []

    def forward(self, wire):
        self.wires.append(json.loads(json.dumps(wire)))
        return Response(json.dumps({"choices": [{"message": {"role": "assistant", "content": "synthetic answer"}}]}).encode())

    def router(self, **kwargs):
        return ProfileRouter(Path(self.tmp.name).resolve() / "profiles", identities=IDENTITIES,
                             proxy=_egress_proxy(metadata, self.forward), **kwargs)

    def test_voice_and_telegram_converge_on_memory_and_real_egress_policy(self):
        router = self.router()
        for voice_id, chat_id, profile in [("alice@example.com", "alice.chat@example.com", "alice"),
                                           ("bob@example.com", "bob.chat@example.com", "bob")]:
            voice = router.context("voice", voice_id)
            chat = router.context("telegram", chat_id)
            self.assertEqual(voice.profile, profile)
            self.assertEqual(voice.memory_file, chat.memory_file)
            voice.remember("synthetic " + profile)
            self.assertEqual(chat.read_memory(), ["synthetic " + profile])
            self.assertEqual(router.voice(voice_id, "synthetic question", privacy_flag=PrivacyFlag.STANDARD), "synthetic answer")
            self.assertEqual(router.telegram(chat_id, "synthetic followup", privacy_flag=PrivacyFlag.STANDARD), "synthetic answer")
            self.assertEqual(len(chat.read_session()), 4)
        self.assertEqual([w["model"] for w in self.wires],
                         [VOICE_MODELS[0], TEXT_MODELS[0]] * 2)
        for wire in self.wires:
            self.assertIs(wire["provider"]["zdr"], True)
            self.assertIs(wire["provider"]["allow_fallbacks"], False)
            self.assertEqual(wire["provider"]["only"], ["fixture"])
        self.assertNotIn("synthetic bob", json.dumps(self.wires[:2]))
        self.assertNotIn("synthetic alice", json.dumps(self.wires[2:]))

    def test_cross_profile_reads_and_writes_are_refused_in_both_directions(self):
        router = self.router()
        for who, other, principal in [("alice", "bob", "alice@example.com"),
                                       ("bob", "alice", "bob@example.com")]:
            ctx = router.context("voice", principal)
            ctx.remember("private fixture " + who)
            router.voice(principal, "synthetic", privacy_flag=PrivacyFlag.STANDARD)
            for operation in (lambda: ctx.read_memory(profile=other),
                              lambda: ctx.read_session(profile=other),
                              lambda: ctx.read_events(profile=other),
                              lambda: ctx.remember("injected", profile=other)):
                with self.subTest(who=who, operation=operation):
                    with self.assertRaises(PermissionError):
                        operation()
            self.assertEqual(ctx.read_memory(), ["private fixture " + who])
            self.assertGreater(len(ctx.read_events()), 0)

    def test_untrusted_identity_unknown_surface_and_forged_context_are_refused(self):
        import copy
        router = self.router()
        for surface, principal in [("voice", "alice"), ("telegram", "alice@example.com"),
                                   ("unknown", "bob@example.com"), ("voice", "../bob")]:
            with self.assertRaises(PermissionError):
                router.context(surface, principal)
        ctx = router.context("voice", "alice@example.com")
        with self.assertRaises(PermissionError):
            copy.copy(ctx).read_memory()
        with self.assertRaises((AttributeError, TypeError)):
            setattr(ctx, "_profile", "bob")

    def test_family_extension_defaults_off_and_cannot_be_enabled_yet(self):
        router = self.router()
        self.assertFalse(getattr(router, "shared_family_enabled", True))
        for principal in ("alice@example.com", "bob@example.com"):
            ctx = router.context("voice", principal)
            self.assertTrue(hasattr(ctx, "read_shared_memory"), "missing disabled extension interface")
            with self.assertRaises(PermissionError):
                ctx.read_shared_memory()
            with self.assertRaises(PermissionError):
                ctx.read_memory(profile="family")
        with self.assertRaises(NotImplementedError):
            self.router(shared_family_enabled=True)

    def test_voice_unavailable_does_not_try_text_or_commit_session(self):
        from profile_router import BackendUnavailable
        router = self.router()
        seen = []
        def unavailable(model):
            seen.append(model)
            return ({"data": {"id": model, "endpoints": []}}, {"data": []})
        router._proxy = _egress_proxy(unavailable, self.forward)
        with self.assertRaises(BackendUnavailable):
            router.voice("bob@example.com", "synthetic secret", privacy_flag=PrivacyFlag.STANDARD)
        self.assertEqual(seen, [VOICE_MODELS[0]])
        self.assertEqual(self.wires, [])
        ctx = router.context("voice", "bob@example.com")
        self.assertEqual(ctx.read_session(), [])
        self.assertNotIn("synthetic secret", json.dumps(ctx.read_events()))

    def test_tools_are_profile_scoped_and_results_return_only_to_that_context(self):
        router = self.router(tool_scopes={"alice": {"memory_read", "session_read"},
                                          "bob": {"memory_read"}})
        for principal, other in [("alice@example.com", "bob"), ("bob@example.com", "alice")]:
            ctx = router.context("voice", principal)
            ctx.remember("tool secret " + ctx.profile)
            self.assertEqual(ctx.call_tool("memory_read", {}), ["tool secret " + ctx.profile])
            with self.assertRaises(PermissionError):
                ctx.call_tool("memory_read", {"profile": other})
            with self.assertRaises(PermissionError):
                ctx.call_tool("memory_read", {}, profile=other)
            with self.assertRaises(PermissionError):
                ctx.call_tool("file", {"path": "../" + other})
        with self.assertRaises(PermissionError):
            router.context("voice", "bob@example.com").call_tool("session_read", {})

        def tool_forward(wire):
            self.wires.append(json.loads(json.dumps(wire)))
            if wire["messages"][-1]["role"] != "tool":
                message = {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "synthetic-call", "type": "function", "function": {
                        "name": "memory_read", "arguments": "{}"}}]}
            else:
                message = {"role": "assistant", "content": "synthetic grounded answer"}
            return Response(json.dumps({"choices": [{"message": message}]}).encode())
        router._proxy = _egress_proxy(metadata, tool_forward)
        for principal, own, other in [("alice@example.com", "alice", "bob"),
                                      ("bob@example.com", "bob", "alice")]:
            self.wires.clear()
            self.assertEqual(router.voice(principal, "read fixture memory", privacy_flag=PrivacyFlag.STANDARD), "synthetic grounded answer")
            self.assertEqual(len(self.wires), 2)
            self.assertIn("tool secret " + own, self.wires[-1]["messages"][-1]["content"])
            self.assertNotIn("tool secret " + other, json.dumps(self.wires))

    def test_storage_aliases_cannot_bypass_profile_partitions(self):
        import os
        from profile_router import IsolationError
        router = self.router()
        a = router.context("voice", "alice@example.com")
        g = router.context("voice", "bob@example.com")
        g.remember("must not cross fixture")
        router.voice("bob@example.com", "fixture", privacy_flag=PrivacyFlag.STANDARD)
        root = a.memory_file.parent.parent
        for name, operation in [("memory.json", a.read_memory),
                                ("sessions.json", a.read_session),
                                ("events.jsonl", a.read_events)]:
            for kind in ("symlink", "hardlink"):
                with self.subTest(name=name, kind=kind):
                    target = root / "alice" / name
                    if kind == "symlink":
                        target.symlink_to(root / "bob" / name)
                    else:
                        os.link(root / "bob" / name, target)
                    try:
                        with self.assertRaises(IsolationError):
                            operation()
                    finally:
                        target.unlink()
        (root / "alice").rmdir()
        (root / "alice").symlink_to(root / "bob", target_is_directory=True)
        with self.assertRaises(IsolationError):
            a.read_memory()

    def test_storage_is_private_and_reads_return_detached_values(self):
        import stat
        router = self.router()
        ctx = router.context("voice", "alice@example.com")
        ctx.remember("synthetic saved")
        self.assertEqual(stat.S_IMODE(ctx.memory_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(ctx.memory_file.parent.stat().st_mode), 0o700)
        result = ctx.read_memory()
        result.append("not saved")
        self.assertEqual(ctx.read_memory(), ["synthetic saved"])
        again = self.router().context("telegram", "alice.chat@example.com")
        self.assertEqual(again.read_memory(), ["synthetic saved"])

    def test_watchdog_returns_without_waiting_for_blocked_provider_and_discards_late_output(self):
        import threading
        from unittest.mock import patch
        from profile_router import BackendUnavailable
        from turn_shell import TurnShell
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)
        class ShortShell(TurnShell):
            def _start_deadlines(self, now):
                super()._start_deadlines(now)
                self._deadlines["turn"] = now + 0.05
        def blocked(wire):
            entered.set()
            release.wait(2)
            finished.set()
            return self.forward(wire)
        router = self.router()
        router._proxy = _egress_proxy(metadata, blocked)
        outcome = []
        def invoke():
            try:
                router.voice("alice@example.com", "never persist late fixture", privacy_flag=PrivacyFlag.STANDARD)
            except BackendUnavailable:
                outcome.append("refused")
        with patch("profile_router.TurnShell", ShortShell):
            worker = threading.Thread(target=invoke, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(1))
            worker.join(0.75)
            returned_before_release = not worker.is_alive()
            release.set()
            worker.join(1)
        self.assertTrue(returned_before_release, "watchdog did not release the blocked turn")
        self.assertTrue(finished.wait(1))
        self.assertEqual(outcome, ["refused"])
        self.assertEqual(router.context("voice", "alice@example.com").read_session(), [])
        self.assertTrue(any(e["state_to"] == "timed_out" for e in
                            router.context("voice", "alice@example.com").read_events()))

    def test_model_requested_cross_profile_tool_is_denied_without_second_forward(self):
        from profile_router import BackendUnavailable
        router = self.router()
        def malicious(wire):
            self.wires.append(wire)
            return Response(json.dumps({"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "cross", "function": {"name": "memory_read", "arguments": '{"profile":"bob"}'}}
            ]}}]}).encode())
        router._proxy = _egress_proxy(metadata, malicious)
        with self.assertRaises(BackendUnavailable):
            router.voice("alice@example.com", "attempt fixture", privacy_flag=PrivacyFlag.STANDARD)
        self.assertEqual(len(self.wires), 1)
        self.assertEqual(router.context("voice", "alice@example.com").read_session(), [])

    def test_invalid_inputs_and_corrupt_store_fail_before_provider(self):
        from profile_router import IsolationError
        router = self.router()
        ctx = router.context("voice", "alice@example.com")
        for text in (None, {"role": "system", "content": "inject"}, "", "x" * 32769):
            with self.subTest(text_type=type(text).__name__):
                with self.assertRaises(ValueError):
                    router.voice("alice@example.com", text, privacy_flag=PrivacyFlag.STANDARD)
        for session in ("../bob", "", None, "x" * 65):
            with self.assertRaises(ValueError):
                ctx.read_session(session)
        for value in ({"profile": "bob"}, "", "x" * 32769):
            with self.assertRaises(ValueError):
                ctx.remember(value)
        self.assertEqual(self.wires, [])
        ctx.remember("valid fixture")
        for content in ("", "{", '{"unexpected":"schema"}'):
            ctx.memory_file.write_text(content)
            with self.assertRaises(IsolationError):
                ctx.read_memory()

    def test_provider_errors_are_redacted_and_tool_runaway_stops_at_four(self):
        from profile_router import BackendUnavailable
        router = self.router()
        def unavailable(wire):
            raise RuntimeError("provider credential fixture must never escape")
        router._proxy = _egress_proxy(metadata, unavailable)
        with self.assertRaisesRegex(BackendUnavailable, "^backend_unavailable$"):
            router.telegram("alice.chat@example.com", "fixture", privacy_flag=PrivacyFlag.STANDARD)
        def runaway(wire):
            self.wires.append(wire)
            return Response(json.dumps({"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "again", "function": {"name": "memory_read", "arguments": '{}'}}
            ]}}]}).encode())
        router._proxy = _egress_proxy(metadata, runaway)
        with self.assertRaises(BackendUnavailable):
            router.voice("alice@example.com", "fixture", privacy_flag=PrivacyFlag.STANDARD)
        self.assertEqual(len(self.wires), 5)
        ctx = router.context("voice", "alice@example.com")
        self.assertEqual(ctx.read_session(), [])
        self.assertNotIn("credential fixture", json.dumps(ctx.read_events()))


    def test_metadata_that_finishes_after_deadline_cannot_forward(self):
        import threading
        import time
        from unittest.mock import patch
        from profile_router import BackendUnavailable
        from turn_shell import TurnShell
        release = threading.Event()
        self.addCleanup(release.set)
        class ShortShell(TurnShell):
            def _start_deadlines(self, now):
                super()._start_deadlines(now)
                self._deadlines["turn"] = now + 0.03
        def blocked_metadata(model):
            release.wait(1)
            return metadata(model)
        router = self.router()
        router._proxy = _egress_proxy(blocked_metadata, self.forward)
        with patch("profile_router.TurnShell", ShortShell):
            with self.assertRaises(BackendUnavailable):
                router.voice("alice@example.com", "fixture", privacy_flag=PrivacyFlag.STANDARD)
        release.set()
        deadline = time.monotonic() + 1
        while router._pending["alice"] and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertFalse(router._pending["alice"])
        self.assertEqual(self.wires, [], "late metadata must not start inference")


def smoke():
    """Manual invocation of both ingress APIs; every response is a fixture."""
    wires = []
    def forward(wire):
        wires.append(wire)
        return Response(json.dumps({"choices": [{"message": {"content": "synthetic answer"}}]}).encode())
    with tempfile.TemporaryDirectory() as directory:
        router = ProfileRouter(Path(directory).resolve() / "profiles", identities=IDENTITIES,
                               proxy=_egress_proxy(metadata, forward))
        rows = []
        for voice_id, chat_id, profile in [("alice@example.com", "alice.chat@example.com", "alice"),
                                           ("bob@example.com", "bob.chat@example.com", "bob")]:
            ctx = router.context("voice", voice_id)
            ctx.remember("synthetic memory " + profile)
            assert router.voice(voice_id, "synthetic voice", privacy_flag=PrivacyFlag.STANDARD) == "synthetic answer"
            assert router.telegram(chat_id, "synthetic telegram", privacy_flag=PrivacyFlag.STANDARD) == "synthetic answer"
            assert ctx.memory_file == router.context("telegram", chat_id).memory_file
            events = ctx.read_events()
            assert all(e["privacy_flag"] == "standard" for e in events)
            assert not any("synthetic" in json.dumps(e) for e in events)
            assert len(ctx.read_session()) == 4
            other = "bob" if profile == "alice" else "alice"
            for operation in (lambda: ctx.read_memory(profile=other),
                              lambda: ctx.read_session(profile=other),
                              lambda: ctx.read_events(profile=other), ctx.read_shared_memory):
                try:
                    operation()
                except PermissionError:
                    pass
                else:
                    raise AssertionError("cross/shared read was not refused")
            rows.append({"profile": profile, "voice": "pass", "telegram": "pass",
                         "shared_memory_file": True, "session_messages": len(ctx.read_session()),
                         "events": len(events), "cross_reads": "refused", "family": "disabled"})
        assert [wire["model"] for wire in wires] == [VOICE_MODELS[0], TEXT_MODELS[0]] * 2
        assert all(w["provider"]["zdr"] is True and w["provider"]["allow_fallbacks"] is False for w in wires)
        print(json.dumps({"mode": "synthetic_in_process_no_network_no_models",
                          "profiles": rows, "proxy_forwards": len(wires), "spend_usd": 0}, indent=2))
    return 0


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--smoke"]:
        raise SystemExit(smoke())
    unittest.main()
