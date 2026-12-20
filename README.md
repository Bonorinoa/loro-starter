# Loro Starter

Design notes, a small set of loopback policy and seam modules (each with offline tests), and archived ops examples for a household-scale personal AI that answers only through open-weight models on zero-data-retention (ZDR) routes and fails closed.

This is a technical starter, not an application. Read the limits below before anything else.

## Status and limits (read first)

**What you can run today:** a stdlib-only Python test suite (one module, `agent/speech/llama.py`, needs `httpx` and `ffmpeg`) and a no-network synthetic demonstration of the modules in `agent/`. No API keys are needed.

**What this repository does not contain or do:**

- It does not install or run a personal assistant. There is no installed Hermes runtime or plugin, no Push-to-Talk (PTT) web app, no Telegram adapter, no speech server, no text-to-speech, no OS-level sandbox, and no production state.
- No real model inference has been tested through these modules. The tests and the demo use synthetic fixtures. A fixture is not a provider response and says nothing about model quality or latency.
- The `ops/` directory holds archived examples captured from one private reference deployment. They are not a turnkey install recipe. Several systemd units point at scripts that are **not in this repository**; `ops/rebuild/REBUILD.md` lists them.
- The Hermes plugin wiring of `typed_memory.py` and any cloud speech-to-text backend are not published.
- Local OCR, document indexing, and the "Pulse" observability view are not implemented.
- The earlier custom push-to-talk voice loop is intentionally not published.

**What the modules do not guarantee:**

- The event journal is append-only at the application level and hash-chained. It is tamper-evident, not immutable. A process with the same file permissions, or root, can delete the tail or rewrite the whole chain. `journal_checkpoint.py` adds sealed-segment rotation and an external anchor file that detects that, but only if you keep the anchor somewhere the log writer cannot rewrite.
- Capability isolation in `profile_router.py` is in-process. It is not an operating-system sandbox, does not stop malicious code running as the same user, and gives no privacy from the server administrator. `typed_memory.py` is a SQLite store, not encryption.
- "ZDR" here means provider-endpoint metadata that the egress module checks before each request. Metadata is not proof of what a provider does with data. It does not cover cloud speech-to-text or text-to-speech, which are outside this routing (the only published STT client is local).
- The aggregate budget ledger (`EgressBudget`) reserves worst-case spend from one durable USD-micro ledger before each paid effect and fails closed on corrupt state. Prices are configuration, not invoices; the ledger is a pre-effect bound, not a billing reconciliation.
- No privacy classifier or local model route is shipped. Router turns default to `PrivacyFlag.UNKNOWN` and are refused before outbound work. Only an explicit `PrivacyFlag.STANDARD` from a trusted adapter admits the cloud route. That declaration must cover the entire payload: saved memory, session history, and new message. It is not automatic content detection. Nothing here certifies latency, availability, or privacy.
- `hermes_backend.py` / `hermes_api.py` are the loopback seam in front of a Hermes profile API you run yourself. They ship no tokens, no credentials and no ingress for the public internet.
- Windows is not supported (`turn_shell.py` uses `fcntl`). The target is macOS and Linux with Python 3.11 or newer; the CI workflow runs macOS and Linux on 3.11 and 3.14, and `IMPLEMENTATION.md` records what has been verified.

Roadmap items in `BLUEPRINT.md`, including the 15 February 2027 goal, are targets, not delivery promises.

## Try it offline

From the repository root:

```sh
env -u PYTHONPATH uv run --no-project --with httpx python3 -m unittest discover -s agent -p 'test_*.py'
env -u PYTHONPATH python3 -m unittest discover -s tests
env -u PYTHONPATH python3 agent/demo.py
```

The first command runs the unit tests (it needs `httpx`, used only by `speech/llama.py`, and `ffmpeg` for the audio decode tests). The second runs the publishing/privacy/documentation regression tests. The third runs a synthetic two-user demonstration with no network calls. `env -u PYTHONPATH` removes any `PYTHONPATH` that could shadow the standard library. There is no package installer: import the modules from the `agent/` path. `IMPLEMENTATION.md` documents each API and what the tests cover; `agent/README.md` is a one-line "what this is / is not" per module.

## What is here

| Path | Contents | State |
|---|---|---|
| `BLUEPRINT.md` | Design: locks, three layers, dated measurements, open questions, roadmap target | Documentation |
| `IMPLEMENTATION.md` | What each module implements, how to assemble them, what is not built | Documentation |
| `agent/README.md` | Short per-module README: what this is / is not, and its tests | Documentation |
| `ADOPTION_GUIDE.md` | A guide for an AI coding agent helping an operator decide what to build | Documentation |
| `MEMBER_GUIDE.md` | Template for what an operator tells a household member | Template; not usable as-is |
| `CHANGELOG.md` | What changed in each revision | Documentation |
| `agent/egress_proxy.py` | Loopback HTTP boundary that sends model requests to one fixed OpenRouter target with a single pinned endpoint, plus the aggregate pre-effect budget ledger | Code, tested offline |
| `agent/turn_shell.py` | Per-turn state machine, generation-based cancellation, cooperative watchdogs, hash-chained metadata journal | Code, tested offline |
| `agent/journal_checkpoint.py` | Sealed-segment journal rotation, hash-chained anchor file, anchored readback, retention pruning, backup bundling | Code, tested offline |
| `agent/profile_router.py` | In-process scoped per-profile capabilities and JSON storage, wired through the shell and the proxy | Code, tested offline |
| `agent/typed_memory.py` | Local SQLite typed-memory store with a single-turn lease | Code, tested offline |
| `agent/hermes_backend.py` | Loopback admission in front of a Hermes profile API: shell, lease, idempotency, streaming, runner transport | Code, tested offline |
| `agent/hermes_api.py` | Loopback HTTP admission with per-profile, per-tier bearer tokens | Code, tested offline |
| `agent/speech/llama.py` | Local llama-server STT client (Cohere Transcribe 2.0 Nano): ffmpeg decode, length bound, energy gate | Code, tested offline; needs `httpx` and `ffmpeg` |
| `agent/surface_handoff.py` | Per-profile cross-surface handoff outbox with delivery receipts | Code, tested offline |
| `agent/demo.py` | Synthetic, no-network demonstration | Code |
| `ops/compute/` | Bootstrap script and notes for an optional compute node | Archived example |
| `ops/rebuild/` | systemd units, firewall and Redis snapshots, runbook | Archived example, incomplete |
| `prompts/loro_en.md`, `prompts/loro_es.md` | Persona and tool-routing prompts | Reference text |
| `.env.example` | Environment variable names with blank values or non-secret loopback defaults | Template |

## Reading order

1. `BLUEPRINT.md` for the design and what evidence supports it.
2. `IMPLEMENTATION.md` for what the code does and does not do.
3. `agent/README.md` for the one-line scope of each module.
4. `ADOPTION_GUIDE.md` if you are an operator, or an agent working for one, deciding what to build.

## Before you publish anything derived from this

```sh
bash ops/rebuild/scan_secrets.sh
python3 scripts/scan_public.py
```

Both commands run the same conservative whole-checkout check; the shell entry point is a compatibility wrapper. Both must print nothing and exit 0, and neither is a comprehensive secret audit. Also search your own tree for names, phone numbers, chat IDs, public IPs, and tailnet hostnames.

## Provenance

All modules in `agent/` were exported from a private prototype. The first export (2026-12-14) was the experimental standalone policy core at baseline `fef5761`; the 2026-12-19 revision adds the Sprint-1 loopback seams from the private integration branch, in scrubbed standalone form (no credentials, no production paths, no household data, no production journals). The prototype is not published, and this repository is meant to stand alone.

## Licence

Code and documentation written by the project owner are licensed under the Apache License 2.0; see `LICENSE` and `NOTICE`. Every Python file in this repository carries an SPDX Apache-2.0 header. Earlier revisions of this repository were published under the MIT licence. Upstream software, open-weight models, and services you connect (Hermes Agent, Tailscale, OpenRouter, llama.cpp, speech providers, model weights) have their own licences and terms. This repository does not relicense them, so review each one before use.
