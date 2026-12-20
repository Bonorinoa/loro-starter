# Changelog

Notable changes to this repository, newest first. Dates come from the git history. Test counts are inserted after measurement; no entry below states a count that has not been measured.

## 2026-12-19 — Sprint-1 loopback seams

### Added

- `agent/journal_checkpoint.py`: sealed-segment journal rotation (a segment is sealed to mode 0400), a hash-chained anchor file outside the journal directory, anchored `verify`, retention `prune`, and `backup` bundling. There is no default anchor path; the operator supplies `--anchor` or `LORO_JOURNAL_ANCHOR`.
- `agent/typed_memory.py`: local per-profile SQLite typed-memory store with a single foreground turn lease that authorizes tool calls under the leased session key. It is not encryption and the Hermes plugin wiring is not published.
- `agent/hermes_backend.py`: admission in front of a loopback Hermes profile API — turn shell, typed-memory lease, idempotency replay, conversation mapping, streaming, and a stdlib loopback runner transport. No model loop and no tokens.
- `agent/hermes_api.py`: loopback HTTP admission at `POST /p/<profile>/v1/chat/completions`, where a bearer token confers exactly one `(profile, tier)`. The tests use synthetic tokens only.
- `agent/speech/llama.py` and `agent/speech/__init__.py`: fail-closed STT factory and a local llama-server client for Cohere Transcribe 2.0 Nano (ffmpeg decode to 16 kHz mono PCM, a 30 s bound enforced from decoded samples, energy gate, loopback-only URL). Needs `httpx`, `ffmpeg`, and a llama-server you run. No cloud STT client.
- `agent/surface_handoff.py`: per-profile cross-surface handoff outbox with delivery receipts; a `telegram` target accepts only `standard` classification.
- `agent/README.md`: one-line "what this is / is not" per module and its test file.
- Tests for the new modules: `test_aggregate_budget.py`, `test_hermes_api.py`, `test_hermes_backend.py`, `test_hermes_streaming.py`, `test_journal_checkpoint.py`, `test_llama_stt.py`, `test_surface_handoff.py`, `test_typed_memory.py`. Measured locally on macOS / Python 3.14.9 (with `httpx` via `uv run --no-project --with httpx`): 137 tests in `agent/` pass; 15 tests in `tests/` pass; `agent/demo.py` exits 0.

### Changed

- `agent/egress_proxy.py`: adds the aggregate pre-effect budget ledger (`EgressBudget`), one durable USD-micro ledger keyed by UTC window and shared by model, STT, TTS and background kinds. Reservations happen before the paid effect and fail closed on corrupt state. `main()` now requires `LORO_EGRESS_BUDGET_USD` when configured from the environment.
- `agent/turn_shell.py`: journal records are genesis-aware so a rotated segment continues the chain; journal verification can take an explicit genesis hash.
- `agent/profile_router.py`: passes the proxy's aggregate budget through to the guarded proxy and verifies journals using the segment genesis. `PrivacyFlag.STANDARD` remains an explicit caller attestation, not a classifier.
- `.env.example`: documents the optional budget-ledger, journal-anchor and local-STT variable names with blank values or non-secret loopback defaults. No real credentials.
- `README.md` and `IMPLEMENTATION.md`: list the new modules and limits, and state that every Python file carries an SPDX Apache-2.0 header (the five earlier files without a header now carry one).
- Regression tests in `tests/test_release_boundaries.py`, `tests/test_router_privacy.py`, `agent/test_profile_set.py` construct proxies with an in-memory `EgressBudget`.

### Not included

No live credentials, no production paths, no household data, no production journals, no cloud speech-to-text client, and no Hermes plugin wiring. Tests remain offline with no network and no model calls.

## 2026-12-14 — experimental standalone core and Apache-2.0

### Privacy admission and profile isolation fixes

- Router turns now default to UNKNOWN and refuse before any outbound work. Only a trusted adapter's explicit `PrivacyFlag.STANDARD` permits the cloud route. This declaration covers memory, session history, and input; it is not a privacy classifier. PRIVATE, PII, UNKNOWN, and invalid flags are denied. The regression test first failed on the exported prototype and passes with the fix.
- Case-folding aliases such as `alice`/`ALICE` are rejected before storage to avoid cross-profile directory collisions on case-insensitive filesystems.
- Added whole-checkout publishing checks, filename-only diagnostics, scanner regression tests, and pinned GitHub Actions verification on macOS/Linux with Python 3.11/3.14.


### Licence

- The owner relicensed the project from MIT to Apache-2.0. Earlier revisions of this repository were published under MIT. See `LICENSE` and `NOTICE`. Upstream software, models, and services keep their own licences.

### Added

- `agent/egress_proxy.py`: a loopback HTTP boundary for model requests. It targets one fixed TLS OpenRouter destination, fetches endpoint metadata fresh for each request, and sends the request with an explicit single-endpoint `only` selection and `allow_fallbacks` set to false. It performs no provider fallback and does not certify availability.
- `agent/turn_shell.py`: a per-turn state machine with a generation counter for cancellation, cooperative watchdogs, and a hash-chained, metadata-only journal.
- `agent/profile_router.py`: in-process scoped per-profile capabilities and JSON storage, generalized from the prototype's two fixed profiles to a validated, caller-supplied mapping of trusted identities to profiles.
- `agent/demo.py`: an explicit no-network, synthetic two-user demonstration.
- Unit tests for the modules. Run `env -u PYTHONPATH python3 -m unittest discover -s agent -p 'test_*.py'`. Measured locally on macOS / Python 3.14.9: 63 core tests pass; 15 publishing/privacy/documentation/boundary regression tests also pass (`python3 -m unittest discover -s tests`).
- `IMPLEMENTATION.md`: API summary, assembly notes, and an explicit list of what is not built.
- `CHANGELOG.md` (this file).

The modules derive from a private prototype at baseline commit `fef5761`. The prototype itself is not published.

### Changed

- `README.md`, `BLUEPRINT.md`, `ADOPTION_GUIDE.md`, `MEMBER_GUIDE.md`, `ops/compute/README.md`, and `ops/rebuild/REBUILD.md` were rewritten as technical documentation. Live source and verified facts replaced earlier speculative text. The documents now state limits prominently: no production integration, no real inference tested, and no turnkey install.
- The blueprint is shortened and now follows a dated record. Earlier benchmarks and costs are presented as dated estimates, not guarantees. The 15 February 2027 goal is stated as a target.
- `MEMBER_GUIDE.md` is an operator-completed template. It now states that operators and root users can access files and backups, that cloud speech is outside the model route's retention checks, that Telegram is not end-to-end encrypted, and that deletion and backup policy must be answered by the operator.
- `ops/compute/README.md` states that the node script installs no speech or OCR service and downloads no model, that nothing connects the node to a hub, and that a failover must never send private, PII, or unknown-sensitivity data to a cloud route.
- `ops/rebuild/REBUILD.md` is an outline of an archived example, with a list of files referenced by the systemd units that are absent from this repository.

### Removed from the documentation

- Exact third-party plan limits, seat counts, and pricing that were not verified.
- Hosting-size price tables, named model recommendations, and distillation-pipeline thresholds that had no measured basis in this repository.
- The claim of zero attack surface based on a port probe. The deployment policy of no public inbound application ports is retained, with an explanation of what a probe does and does not show.
- The description of the event log as immutable. It is tamper-evident at the application level.
- A silent cloud fallback for a failed local compute node.
- Plugin seams and seven interaction modes that were never implemented. Roadmap items remain in `BLUEPRINT.md` as targets.

### Not included

No Hermes middleware or plugin, push-to-talk app, Telegram adapter, speech integration, OS sandbox, production budget accounting, local OCR or indexing, or Pulse view. No real inference has been tested through these modules. The earlier custom push-to-talk loop is intentionally not exported. Windows is not supported.

## 2026-12-02 (commit `c0d9c61`)

- v2 blueprint: dark-mode tailnet architecture, Hermes plugin seams, member guide, compute spoke, and personal-information scrub. Published under MIT.

## 2026-10-22 (commit `46f5b35`)

- Initial public starter: architecture, decision interview, and ops scaffolding. Published under MIT.
