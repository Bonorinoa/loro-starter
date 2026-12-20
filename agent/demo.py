# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
"""Offline demo of the experimental standalone core.

Every model-shaped value is an injected synthetic double. This process does
not read an API key, open a network connection, or claim a unified runtime.
"""
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import urllib.request

from egress_proxy import EgressBudget, EgressProxy, Refused, TEXT_MODELS, VOICE_MODELS
from profile_router import ProfileRouter
from turn_shell import EventLog, JournalError, PrivacyFlag


SYNTHETIC = "SYNTHETIC_DOUBLE: not model output"
LABEL = "SYNTHETIC_DOUBLE: not model output; no network; no API key"


class _Double(io.BytesIO):
    status = 200


def _refuse_network(*_args, **_kwargs):
    raise RuntimeError("demo_network_forbidden")


def _metadata(model, *, retention=False, tag="fixture"):
    return (
        {"data": {"id": model, "endpoints": [{"tag": tag, "status": 0}]}},
        {"data": [{"model_id": model, "tag": tag, "safety_retention": retention}]},
    )


def _double_message():
    return _Double(json.dumps({
        "choices": [{"message": {"role": "assistant", "content": SYNTHETIC}}],
        "synthetic_double": True,
    }).encode())


def main():
    print(LABEL)
    urllib.request.urlopen = _refuse_network
    socket.socket.connect = _refuse_network
    repo = Path(__file__).resolve().parents[1]
    forwards = []

    def forward(wire):
        forwards.append(json.loads(json.dumps(wire)))
        return _double_message()

    cloud_forwards = []

    def cloud_forward(wire):
        cloud_forwards.append(wire)
        raise AssertionError("retaining cloud double must not be called")

    identities = {
        ("voice", "alice@example.com"): "alice",
        ("telegram", "alice.chat@example.com"): "alice",
        ("voice", "bob@example.com"): "bob",
        ("telegram", "bob.chat@example.com"): "bob",
    }
    with tempfile.TemporaryDirectory(prefix="loro-demo-", dir=os.environ.get("TMPDIR")) as directory:
        root = Path(directory).resolve()
        if root.is_relative_to(repo):
            raise RuntimeError("demo_refused_repo_write")
        router = ProfileRouter(
            root / "profiles",
            identities=identities,
            profiles={"alice", "bob"},
            proxy=EgressProxy(_metadata, forward, EgressBudget(cap_micros=1_000_000)),
        )
        alice = router.context("voice", "alice@example.com")
        alice_chat = router.context("telegram", "alice.chat@example.com")
        bob = router.context("voice", "bob@example.com")
        alice.remember("synthetic alice memory")
        bob.remember("synthetic bob memory")
        if alice.memory_file != alice_chat.memory_file:
            raise RuntimeError("cross_surface_memory_diverged")
        voice_answer = router.voice("alice@example.com", "synthetic voice question", privacy_flag=PrivacyFlag.STANDARD)
        chat_answer = router.telegram("alice.chat@example.com", "synthetic telegram question", privacy_flag=PrivacyFlag.STANDARD)
        if voice_answer != SYNTHETIC or chat_answer != SYNTHETIC:
            raise RuntimeError("double_was_not_labeled")
        if alice_chat.read_memory() != ["synthetic alice memory"]:
            raise RuntimeError("cross_surface_memory_missing")
        if len(alice_chat.read_session()) != 4:
            raise RuntimeError("cross_surface_session_missing")
        blocked = []
        for operation in (
            lambda: alice.read_memory(profile="bob"),
            lambda: alice.read_session(profile="bob"),
            lambda: alice.read_events(profile="bob"),
            lambda: alice.remember("injected", profile="bob"),
            lambda: bob.read_memory(profile="alice"),
            lambda: alice.read_shared_memory(),
        ):
            try:
                operation()
            except PermissionError:
                blocked.append(True)
            else:
                raise RuntimeError("cross_profile_access_was_not_blocked")
        if not all("synthetic bob memory" not in json.dumps(wire) for wire in forwards):
            raise RuntimeError("identity_leaked_into_other_profile_wire")
        for wire in forwards:
            provider = wire["provider"]
            if provider["zdr"] is not True or provider["allow_fallbacks"] is not False:
                raise RuntimeError("privacy_flags_not_pinned")
            if provider["data_collection"] != "deny" or provider["only"] != ["fixture"]:
                raise RuntimeError("endpoint_was_not_pinned")
        journal = alice.memory_file.parent / "events.jsonl"
        chain = EventLog(journal).verify()
        raw = journal.read_text(encoding="utf-8")
        if "synthetic voice question" in raw or "synthetic alice memory" in raw:
            raise RuntimeError("journal_stored_payload_text")
        tampered_path = root / "tampered-copy.jsonl"
        tampered_path.write_text(raw.replace(chain["last_hash"], "0" * 64, 1), encoding="utf-8")
        tamper_detected = False
        try:
            EventLog(tampered_path).verify()
        except JournalError:
            tamper_detected = True
        if not tamper_detected:
            raise RuntimeError("tampered_journal_copy_was_accepted")
        if EventLog(journal).verify()["last_hash"] != chain["last_hash"]:
            raise RuntimeError("live_journal_was_modified_by_tamper_demo")
        cloud = EgressProxy(
            lambda model: _metadata(model, retention=True, tag="cloud/retain"),
            cloud_forward,
            EgressBudget(cap_micros=1_000_000),
        )
        cloud_code = None
        try:
            cloud.open("text", {"model": TEXT_MODELS[0], "messages": [
                {"role": "user", "content": "synthetic cloud probe"},
            ]})
        except Refused as refused:
            cloud_code = str(refused)
        else:
            raise RuntimeError("retaining_cloud_was_not_refused")
        if cloud_forwards:
            raise RuntimeError("retaining_cloud_was_forwarded")
        report = {
            "label": LABEL,
            "mode": "synthetic_double_offline",
            "experimental_standalone": True,
            "unified_hermes_runtime": False,
            "network": False,
            "api_key_read": False,
            "presented_as_model_output": False,
            "injected_double": SYNTHETIC,
            "identities": ["alice@example.com", "bob@example.com"],
            "same_user_cross_surface": True,
            "cross_profile_blocks": len(blocked),
            "cloud_retention_refusal": cloud_code,
            "cloud_forwards": len(cloud_forwards),
            "event_chain": {
                "records": chain["records"],
                "verified": True,
                "tamper_on_copy_detected": True,
                "payload_text_in_journal": False,
            },
            "inherited_allowlist_not_availability": {
                "voice": VOICE_MODELS[0],
                "text": TEXT_MODELS[0],
            },
            "limitations": [
                "in_process_profile_capabilities_not_os_isolation",
                "journal_tamper_evident_not_immutable",
                "model_slugs_are_inherited_allowlist_not_availability",
                "no_endpoint_certification",
                "synthetic_doubles_are_not_model_output",
            ],
            "spend_usd": 0,
        }
        print(json.dumps(report, indent=2))
    if Path(directory).exists():
        raise RuntimeError("demo_left_temp_directory")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
