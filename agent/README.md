# `agent/` — what each module is, and what it is not

Experimental standalone seams. None of these modules is a personal assistant, a Hermes install, or a service you
can point at the public internet. No module contains a credential, a password, a token or a personal identifier.
Every test is offline; nothing here has been exercised against a live model or a real provider response.

Run the tests from the repository root:

```sh
env -u PYTHONPATH uv run --no-project --with httpx python -m unittest discover -s agent -p 'test_*.py'
env -u PYTHONPATH python3 -m unittest discover -s tests
env -u PYTHONPATH python3 agent/demo.py
```

`httpx` is needed only for `speech/llama.py` and its test (the repository's only third-party dependency).

| Module | Tests | What this is | What this is not |
|---|---|---|---|
| `egress_proxy.py` | `test_egress_proxy.py`, `test_aggregate_budget.py` | Loopback policy gate for model requests: tier allowlist, fixed field set, fresh ZDR metadata check, one pinned endpoint, and one aggregate pre-effect USD-micro budget ledger (`EgressBudget`) shared by model, STT, TTS and background kinds. Includes a fixed OpenRouter TLS transport and a loopback HTTP server. | Not a retry/load-balancing layer, not a certification of provider behaviour, not a billing system, not a speech router. It reserves budget; it does not perform STT/TTS itself. |
| `turn_shell.py` | `test_turn_shell.py` | Per-turn state machine with generation-based cancellation, cooperative watchdogs and a hash-chained metadata-only journal (`EventLog`), genesis-aware so a rotated segment continues the chain. | Not an authentication or authorization boundary, not immutable storage, not a content classifier. |
| `journal_checkpoint.py` | `test_journal_checkpoint.py` | Sealed-segment journal checkpoints: `seal` rotates to a 0400 segment and appends a hash-chained anchor record; `verify` proves the anchor matches the local log; `prune` records legitimate expiry; `backup` bundles a copy. | Not root-proof WORM storage, not encryption, and it has no default anchor path — you pass `--anchor` (or `LORO_JOURNAL_ANCHOR`). |
| `profile_router.py` | `test_profile_router.py`, `test_profile_set.py` | In-process per-profile capabilities and JSON storage wired through the turn shell and the egress proxy; explicit `PrivacyFlag.STANDARD` admission for every cloud turn. | Not a sandbox, not an authenticating ingress, not a privacy classifier. It trusts a caller-attested flag. |
| `typed_memory.py` | `test_typed_memory.py` | Local SQLite typed-memory store per profile home and principal, with a single foreground turn lease that authorizes tool calls under the leased session key. | Not the Hermes plugin wiring (not published), not encrypted at rest. |
| `hermes_backend.py` | `test_hermes_backend.py`, `test_hermes_streaming.py` | Admission in front of a loopback Hermes profile API: shell, lease, idempotency replay, conversation mapping, streaming; plus a stdlib loopback runner transport. | Not a model loop, not an HTTP ingress, not a Hermes install. |
| `hermes_api.py` | `test_hermes_api.py`, `test_hermes_streaming.py` | Loopback HTTP admission (`POST /p/<profile>/v1/chat/completions`) where a bearer token confers exactly one (profile, tier). | Not internet-facing; ships no tokens and no credentials. |
| `speech/__init__.py`, `speech/llama.py` | `test_llama_stt.py` | Fail-closed STT factory and a local llama-server client for Cohere Transcribe 2.0 Nano: ffmpeg decode to 16 kHz mono PCM, 30 s bound, energy gate, loopback-only URL. | Not a model downloader, process manager, health prober or cloud STT client. Needs `ffmpeg`, `httpx` and a llama-server you run. |
| `surface_handoff.py` | `test_surface_handoff.py` | Per-profile cross-surface handoff outbox with delivery receipts and a standard-only rule for a Telegram target. | Not a delivery mechanism; adapters still deliver and call `receive`. |
| `demo.py` | run by CI | Synthetic, no-network demonstration of the core modules with every model-shaped value labelled a double. | Not evidence of model quality, latency or privacy. |

Full API notes, limits and the assembly example are in `../IMPLEMENTATION.md`. Each file carries the Apache-2.0
SPDX header; see `../LICENSE` and `../NOTICE`.
