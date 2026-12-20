# Implementation notes

What `agent/` implements, how the pieces fit together, and what is missing. These are experimental standalone
seams, not a unified Hermes runtime or a personal assistant. Read `BLUEPRINT.md` for the design and its status.

Where this document and a module's source disagree, the source is right. Report the disagreement.

## Contents

- Scope and requirements
- What the router does with every turn (read before feeding it data)
- `egress_proxy.py` and the aggregate budget ledger
- `turn_shell.py`
- `journal_checkpoint.py`
- `profile_router.py`
- `typed_memory.py`
- `hermes_backend.py` and `hermes_api.py`
- `speech/` (local llama-server STT client)
- `surface_handoff.py`
- Offline assembly example
- Tests and demo
- Mapping from the blueprint to the code
- What is not built

## Scope and requirements

| Module | One line |
|---|---|
| `egress_proxy.py` | Policy gate and loopback HTTP server for model requests, with a fixed OpenRouter transport and one aggregate pre-effect budget ledger |
| `turn_shell.py` | Per-turn state machine, generation-based cancellation, watchdogs, hash-chained metadata journal (segment genesis aware) |
| `journal_checkpoint.py` | Sealed-segment journal rotation, hash-chained anchor file, anchored readback, retention and backup bundling |
| `profile_router.py` | Per-profile capability objects and JSON storage, wired through the shell and the proxy |
| `typed_memory.py` | Local SQLite typed-memory store with a per-principal single-turn lease |
| `hermes_backend.py` | Authenticated admission in front of a loopback Hermes profile API: shell, lease, idempotency, streaming |
| `hermes_api.py` | Loopback HTTP admission with per-profile, per-tier bearer tokens |
| `speech/llama.py` | Local llama-server STT client (Cohere Transcribe 2.0 Nano) with ffmpeg decode, length bound and energy gate |
| `surface_handoff.py` | Per-profile cross-surface handoff outbox with delivery receipts |
| `demo.py` | Synthetic, no-network walk through the core modules |

- Mostly Python standard library. `speech/llama.py` imports `httpx` (the only third-party dependency). There is
  no package installer: put `agent/` on the import path. The modules import each other by bare name
  (`from egress_proxy import ...`).
- macOS and Linux. `turn_shell.py` imports `fcntl`, so Windows is unsupported. The stated target is Python 3.11
  or newer; the CI workflow runs macOS and Linux on 3.11 and 3.14.
- Nothing runs on import. The only code that reads credentials is `egress_proxy.main()` and the `HermesRunnerTransport`
  caller; neither the tests nor the demo call them. No module contains a credential, a password, a token or a
  personal identifier.

## What the router does with every turn

Read this before giving the router any data.

- `ProfileRouter` has **one** model route: the egress proxy, which is a cloud route (OpenRouter). There is no local model path and no local fallback.
- `voice()` and `telegram()` default to `privacy_flag=PrivacyFlag.UNKNOWN`. UNKNOWN, PRIVATE, PII, strings, and invalid flags raise `PermissionError("cloud_privacy_refused")` before metadata, inference, or session writes. Only the enum `PrivacyFlag.STANDARD` admits a turn. The shell itself records flags but is not a content classifier.
- For each explicitly admitted STANDARD turn, the router sends the profile's saved memory (as a system message), stored session history, and new message. The trusted adapter's approval must cover all of that context, not only the latest input.
- This is a caller-attested flag gate, not an automatic content gate. Do not blindly mark all input STANDARD. The integrator must authenticate callers and decide whether the entire stored context and input may leave the host; otherwise leave UNKNOWN and the turn stops. Code running in the same process can bypass these APIs; this is not a sandbox.
- The egress proxy's retention checks use provider metadata and are not proof of provider behavior.

## `egress_proxy.py` and the aggregate budget ledger

### The policy object

```python
EgressProxy(metadata, forward, budget)
proxy.open(tier, payload)   # returns whatever forward(wire) returns, or raises Refused
```

`metadata(model)` returns two parsed JSON documents: the model's endpoint list and the provider's ZDR endpoint listing. `forward(wire)` sends the request and returns a response object. `budget` must be an `EgressBudget`. The injected functions are what make offline tests possible: `OpenRouterTransport(api_key).metadata` and `.forward` are the real ones.

`open()` refuses with `Refused` (a local policy refusal, never a completion) unless all of these hold:

1. `tier` is `"voice"` or `"text"` and `payload["model"]` is in that tier's tuple (`VOICE_MODELS` or `TEXT_MODELS`). A model in one tier is not allowed through the other, and exhausting the voice tier never falls through to the text tier. The model slugs are an inherited allowlist. They are not an availability or endpoint-certification guarantee. Edit them only after checking each model's licence and current metadata.
2. The payload contains only fields on a fixed allowlist (chat parameters such as `messages`, `tools`, `max_tokens`). Any routing field a caller supplies, `provider` included, is refused.
3. The request fits the budget ledger's per-request bounds and the reservation is granted (see below).
4. The metadata's model id equals the requested model, and endpoint tags are unique.
5. At least one endpoint is eligible. An endpoint is eligible when its status is the integer `0`, its tag matches exactly one row in the ZDR listing, and that row's `safety_retention` field is literally `False`.

If checks pass, the module adds a `provider` object to the request: `only` set to **one** eligible endpoint (the first by sorted tag), `allow_fallbacks: false`, `zdr: true`, `data_collection: "deny"`, and `require_parameters: true`. Any unexpected exception during the checks becomes `Refused("policy_unavailable")`, so the failure path is also closed. A local policy refusal releases the reservation; a forward that raises keeps it (fail closed).

Consequences to understand:

- Selection is deterministic, not load-balanced, and has no retry. If the chosen endpoint is unhealthy when the request is made, the request fails; the module does not try another endpoint or provider.
- Metadata is fetched fresh for each request (two extra HTTPS GETs). There is no cache, so there is no stale-metadata window beyond the time between the check and the forward. The extra latency was not measured.
- The check runs against a provider's published metadata. It does not verify what a provider does with the data.

### The aggregate budget ledger

`EgressBudget(cap_micros, window="month", path=None, clock=time.time, ...)` is one durable USD-micro ledger shared by every paid effect. Kinds are `model`, `stt`, `tts`, and `background`; all share one cap and one ledger file.

- **Reserve before the effect.** `reserve(micros, kind)` charges first and raises `Refused("budget_exhausted")` when the charge would pass the cap. `estimate(payload)` computes the worst-case model reservation from the serialized prompt and the output bound; `stt_micros(seconds)` and `tts_micros(chars)` do the same for speech. Per-request input and output token bounds (`max_input_tokens`, `max_output_tokens`) are enforced before any upstream call; a missing `max_tokens` is bounded in the forwarded wire.
- **Release or settle afterwards.** `release(reservation)` refunds a reservation for a local refusal that never reached the provider. `settle(reservation, actual_micros)` refunds the unused part of a worst-case reservation once the actual is known; an actual at or above the reservation, or an invalid one, changes nothing.
- **Durability.** With `path` set, the ledger is a small JSON state file (mode 0600, atomic replace with fsync, `flock` across processes, a thread lock in-process) keyed by the UTC calendar window (`hour`, `day`, or `month`). With `path=None` it is an in-memory ledger. Restart preserves state; a new window starts at zero spend.
- **Fail closed.** Corrupt state, an unreachable ledger, a stored cap that differs from the configured cap, a clock that moves backwards, and a `by_kind` breakdown that does not sum to the total all raise `Refused` (`budget_unavailable` or `budget_cap_mismatch`).
- **Configuration.** `EgressBudget.from_env(env)` reads `LORO_EGRESS_BUDGET_USD` (required), `LORO_EGRESS_BUDGET_WINDOW`, `LORO_EGRESS_BUDGET_LEDGER`, `LORO_EGRESS_PRICE_IN_USD_PER_M`, `LORO_EGRESS_PRICE_OUT_USD_PER_M`, `LORO_EGRESS_STT_USD_PER_MIN`, `LORO_EGRESS_TTS_USD_PER_CHAR`, `LORO_EGRESS_MAX_INPUT_TOKENS`, `LORO_EGRESS_MAX_OUTPUT_TOKENS`. Missing or malformed values raise `ValueError`; `main()` calls `preflight()` and refuses to start. `from_env_or_default(env)` returns a bounded in-memory default when no cap is configured, for library and test construction.

What the ledger is not: a billing system. Prices are configuration, not provider invoices; the ledger bounds worst-case spend before the fact and does not reconcile with a provider statement. It does not meter TTS or STT by itself; callers (the speech server, the background extractor) call `reserve`/`settle` with the same budget object or the same ledger path.

### The fixed transport

`OpenRouterTransport(api_key)` talks only to `https://openrouter.ai/api/v1/` over TLS. It ignores proxy environment variables, never follows redirects, never forwards the caller's own authorization header, and sends the upstream key itself. Timeouts are 10 s for metadata and 30 s for the model request. Metadata responses are capped at 16 MiB. Upstream HTTP errors are reduced to a generic message and the upstream body is not exposed.

### The loopback server

`make_server(core, tokens, port=8643)` returns an HTTP server bound to `127.0.0.1`. It exposes `POST /voice/v1/chat/completions` and `POST /text/v1/chat/completions`.

- `tokens` must be exactly two distinct strings, one per tier, each at least 32 printable ASCII characters. A token selects a tier; it does not identify a person or a profile. Any local process that holds a token can use that tier.
- Requests must carry exactly one bearer authorization header and a single `Content-Length` (at most 2 MiB), `Content-Type: application/json`, no transfer encoding, and no content encoding. JSON with duplicate keys or non-finite numbers is rejected.
- Policy refusals (including budget exhaustion) return HTTP 403 with a generic code. Upstream failures return 502. Responses stream through unbuffered. A mid-stream failure closes the connection and does not invent a completed response.
- Request logging is suppressed entirely: no paths, bodies, headers, tokens, or exception text.

`main()` reads `OPENROUTER_API_KEY`, `LORO_EGRESS_VOICE_TOKEN`, `LORO_EGRESS_TEXT_TOKEN`, and the budget variables from the environment and serves on loopback. This is the CLI startup path that reads credentials. Calling `OpenRouterTransport` methods directly also reaches the network; the offline demo never uses that transport. Set a hard spend limit on the provider key first. See `.env.example` for the variable names.

### Not in the proxy

No retry, rate limiting, request persistence, availability or endpoint certification, speech routing, or per-person authorization.

## `turn_shell.py`

### Lifecycle

`TurnShell(log)` runs one turn at a time through these states (`State`): `idle`, `recording`, `received`, `transcribing`, `gated`, `admitted`, `thinking`, `tool_wait`, `verifying`, `speaking`, then `logged` and back to `idle` via `reset()`. Failure states are `denied`, `failed`, `cancelled`, and `timed_out`; any active state may move to them, and each is followed by `logged`.

Nominal text path: `received`, `gated`, `admitted`, `thinking`, `verifying`, `logged`. Voice adds `recording`, `transcribing`, and `speaking`. The shell enforces the allowed transitions only; deciding when a turn is gated or admitted is the caller's job.

```python
shell = TurnShell(EventLog(path))
gen = shell.start_turn(Surface.TEXT, privacy_flag=PrivacyFlag.UNKNOWN)   # -> generation token
shell.transition(State.GATED, gen)   # ... ADMITTED, THINKING
shell.guard(gen)                     # call before accepting output or starting an effect
shell.end_turn(gen)                  # -> LOGGED; then shell.reset()
shell.close()                        # cancels any active turn and stops timers
```

`Surface` is `TEXT` or `VOICE`. `PrivacyFlag` is `STANDARD`, `PRIVATE`, `PII`, or `UNKNOWN`; the default is `UNKNOWN`. The shell records the flag. It does not act on it.

### Cancellation and watchdogs

- Each turn has a **generation** integer. Entering a failure state bumps it, so a late callback holding an old token raises `StaleTurn`. `shell.cancelled` is a `threading.Event` set at the same time.
- Cancellation is **cooperative**. The shell cannot stop a thread or abort a blocking call. A worker can only be stopped by checking `guard()` or `cancelled`. An adapter must carry the generation to its own commit point. `guard()` is a liveness check, not authentication, tool authorization, or an atomic external write.
- Built-in deadlines, measured from the start of the turn: a **progress notice** at 6 s (the shell journals a `still_working` event, and the turn continues) and a **hard limit** of 12 s (the turn moves to `timed_out`). A voice recording has an 8 s limit. These values are design parameters from the prototype, not measured optima.
- `arm_watchdog(seconds, gen)` sets an optional stage deadline that can only be **shorter** than the built-in limits. Built-in limits cannot be disarmed.
- A timer thread runs the checks automatically; deterministic tests drive them with an injected clock.
- A turn may make at most four tool hops (`thinking` to `tool_wait`), then fails with `LimitExceeded`.

### The journal

`EventLog(path, genesis=None)` is an append-only JSON-lines file with a SHA-256 hash chain: each record carries the previous record's hash and its own. Appends take an exclusive lock, open without following symlinks, create mode 0600, `fsync` after each write, and refuse anything that is not a regular file, any record over 4096 bytes, and any journal whose chain does not verify. After a rotation (`journal_checkpoint.seal`), pass the sealed head as `genesis` (normally via `journal_checkpoint.genesis_for(path)`) so the new segment continues the chain. The opener re-checks the path inode after locking, so a writer never appends to a segment that was sealed and unlinked underneath it. A journal failure puts the turn in `failed` and stops further effects.

Records are **metadata only**: event type, turn id, generation, surface, state from/to, privacy flag, a reason code, a sensitive marker, and timestamps. The public `emit()` accepts only the `BACKEND` event and **discards any fields the caller passes**. There is no free-text path to disk.

`verify()` returns `{"records": n, "last_hash": ...}` or raises `JournalError`.

What the journal is not:

- It is **tamper-evident, not immutable.** The check detects edits to the middle of a chain. It cannot detect deletion of the tail, or replacement of the whole file by a rewritten valid chain. For that, record `last_hash` and the record count somewhere the log writer cannot modify, and compare later - `journal_checkpoint.py` is that mechanism.
- It is not write-once storage. Anyone with the same file permissions, or root, can alter it.
- Every append rescans the whole file to find the chain tail, so cost grows with file length. Rotation bounds that cost; see below.

## `journal_checkpoint.py`

Sealed-segment checkpoints that let an external anchor detect tail deletion or wholesale rewriting of the journal.

```python
seal(log_path, anchor_path=..., sealed_dir=None, now=None)   # verify, copy to 0400 segment, rotate, anchor
verify(log_paths, anchor_path=..., sealed_dir=None)          # replay anchor + segments, prove they match
prune(log_path, anchor_path=..., days=14.0, now=None)        # delete expired sealed segments, anchor the deletion
backup(dest, anchor_path=..., dirs=(), log_paths=(), days=None)  # seal + prune + bundle a copy
genesis_for(log_path, sealed_dir=None)                       # chain head the active segment continues from
```

- `seal` verifies the active segment against its genesis, writes a copy to `<log dir>/sealed/<name>-<UTC stamp>-<head16>.jsonl` with mode 0400 and fsyncs it, appends a hash-chained `journal.checkpoint` record to the anchor file (log path, sealed name, record count, chain head, segment SHA-256), and only then unlinks the active file. An anchor failure restores the prior state; a tampered active segment is refused and left alone.
- `verify` replays the anchor chain, checks each anchored sealed segment's SHA-256, record count and chain head, flags unreferenced sealed segments and missing anchored segments (unless a `journal.pruned` record explains them), and replays the active segment from the last anchored head. Any mismatch raises `CheckpointError`.
- The anchor file is append-only JSONL hash-chained like the journal (`prev_anchor_hash`, `anchor_hash`). Pass `anchor_path` explicitly; the CLI requires `--anchor` or `LORO_JOURNAL_ANCHOR`. Keep it outside the journal's directory (for example in an encrypted off-box backup) so a writer that can rewrite the log cannot rewrite the anchor too.
- CLI: `python3 agent/journal_checkpoint.py seal|prune|verify|backup --anchor <path> [--log ...] [--dir ...] [--sealed-dir ...] [--days ...] [--now ...]`. It prints one JSON object; `--now` makes tests deterministic.

What this is not: root-proof write-once storage. Records appended since the last seal are not yet anchored, so the seal interval (the design target is daily) bounds the unanchored window. It does not encrypt anything.

## `profile_router.py`

### Profiles and identities

```python
ProfileRouter(root, *, proxy, identities, shared_family_enabled=False,
              tool_scopes=None, profiles=None)
```

- `identities` is a mapping `(surface, principal) -> profile name`, for example `("voice", "alice@example.com") -> "alice"` and `("telegram", "alice.chat@example.com") -> "alice"`. Surfaces are strings your adapter uses; the router builds contexts only for pairs in this map.
- The profile set is the set of values in `identities`, or an explicit `profiles` collection that must include all of them (it may add profiles that have no identity yet). It is not a fixed roster. One profile or many is fine.
- Profile names are validated before any directory is created: 1 to 64 ASCII letters, digits, underscores, or hyphens. Empty maps, empty sets, non-collections, traversal sequences, separators, non-ASCII, non-strings, and case-folding aliases such as `alice`/`ALICE` raise `ValueError` before storage. This avoids cross-profile directory collisions on case-insensitive filesystems.
- `proxy` must be an `EgressProxy`. `shared_family_enabled` must be `False`; any other value raises `NotImplementedError`. There is no shared or family memory.
- `tool_scopes`, if given, must name exactly the resolved profiles. Allowed tools are `memory_read` and `session_read` only; the default gives each profile `memory_read`.

**Authentication is not in this module.** `router.context(surface, principal)` trusts that your adapter has already authenticated the principal. A profile name, or a header a client supplies, is never authentication. Building an authenticated ingress (a web app, a Telegram adapter) is outside this repository; `hermes_api.py` is the loopback HTTP seam for a Hermes runner, not a public ingress.

### What a profile context can do

`router.context(surface, principal)` returns an opaque in-process capability object. Its methods are `read_memory`, `remember`, `read_session`, `read_events`, `call_tool`, and `read_shared_memory` (always refuses). An optional `profile=` argument exists only to be checked: naming any profile other than your own raises `PermissionError`. Contexts are not deserialized from user input. `read_events` verifies the journal chain from its current genesis (`journal_checkpoint.genesis_for`).

Storage lives under `root/<profile>/` as `memory.json`, `sessions.json`, and `events.jsonl` (plus `sealed/` after a rotation). The router requires directories and files owned by the current user with no group or other permissions, rejects symlinks and hard-linked files, verifies the directory identity on each access, and caps files at 2 MiB and each text at 32,768 characters. Writes go to a temporary file, `fsync`, and an atomic rename.

### Turns

`router.voice(principal, text, session="default", privacy_flag=PrivacyFlag.UNKNOWN)` and `router.telegram(principal, text, session="default", privacy_flag=PrivacyFlag.UNKNOWN)` each run one turn through a `TurnShell` and the proxy: `voice` uses the voice tier and the first entry of `VOICE_MODELS`; `telegram` uses the text tier and the first entry of `TEXT_MODELS`. "Voice" here is a routing and state-machine label. No audio is handled.

During a turn the router offers the model the profile's allowed read-only tools. A model-requested tool is checked against the profile's scope, and a call that names another profile is refused. The guarded proxy re-checks the turn generation around metadata and before the forward, and the original proxy's budget is passed through so every routed turn reserves from the same ledger. At most one backend request per profile can be outstanding, including after a timeout, so a new turn that needs the backend during that window fails. The answer and the user message are committed to `sessions.json` only if the turn is still current at the commit point. Any failure after input validation surfaces as `BackendUnavailable` with no provider text; invalid input raises `ValueError` or `PermissionError` before any request is made.

### What isolation means here

- Capabilities and storage checks prevent one profile's context from reading another profile's data through this API.
- This is **in-process**. Code running as the same operating-system user, a debugger, or root is not stopped. It is not a sandbox.
- It gives **no privacy from the server administrator**, who can read the files.
- The prompt for each turn contains that profile's memory and session history, which leave the host for the model route (see above).

## `typed_memory.py`

`TypedMemory(home, principal)` is the SQLite store behind the admission seam: `data/typed_memory.sqlite3` under one profile home, bound to one opaque principal id. It refuses symlinks, hard links, unsafe ownership or modes, and loose permissions (`MemoryRefused`).

- `admit(turn_id, session_key, deadline)` takes the principal's single foreground lease inside `BEGIN IMMEDIATE`; a second live lease raises `MemoryRefused("turn_in_flight")`. `has_active_turn()` is a read-only probe, `revoke(turn_id)` releases the lease.
- `call(name, arguments, *, session_key, operation_id=None)` runs one tool call under a live lease: `recall`, `remember` (with optional `supersedes`), `forget`, `place_alias` (`get`/`set`/`delete`). Mutations are idempotent per `(principal, turn, operation_id)`; a replayed operation with a different digest is refused. `tool_schemas()` describes the four tools as JSON Schema.

What it is not: the Hermes plugin entrypoint is not published here (no plugin wiring, no Hermes import). It does not encrypt at rest; it relies on file permissions.

## `hermes_backend.py` and `hermes_api.py`

The loopback seam between a trusted surface adapter and an unmodified Hermes profile API.

- `HermesBackend(stores, *, send, cloud_consent, send_stream=None)`. `stores` is `{profile: store}` where a store is a `TypedMemory` (or anything with the same `home`, `principal`, `connect`, `has_active_turn`, `admit`, `revoke` surface). `send(profile, wire, headers) -> (completion, effective_session)` is the injected one-shot transport; `send_stream(profile, wire, headers)` optionally yields `{"type": "delta", "text": ...}` events and one `{"type": "done", "finish": ..., "session": ..., "usage": ...}`.
  - `turn(profile, tier, payload, idempotency_key)` and `turn_stream(...)` accept only `{messages: [one user message], privacy_flag: "standard", conversation_id?, stream?}` with a 32-hex idempotency key and `cloud_consent[profile] is True`; anything else raises `BackendRefused` with a status and code.
  - The turn runs the real `TurnShell`/`EventLog` (with `genesis_for`), takes the store's lease (`admit`, 12 s deadline), records one `requests` row per idempotency key and replays it without a second transport call, maps conversations to the runner's effective session id, and revokes the lease on exit. One in-flight foreground turn per principal; two profiles overlap.
- `HermesRunnerTransport(*, base_url, api_key, model="hermes-agent", timeout=120.0, opener=None)` is the stdlib transport to a loopback Hermes profile API: `http` and `127.0.0.1`/`localhost`/`::1` only, path `/p/<profile>/v1/chat/completions`, no environment proxy, no redirects, no response text in exceptions. `send` returns `(completion, effective_session)`; `stream` reads SSE frames and yields the delta/done contract, falling back to one JSON envelope.
- `hermes_api.make_server(backend, tokens, port=8644)` binds IPv4 loopback only. `tokens` is `{profile: {tier: token}}` covering exactly `set(backend.stores)`; every token is at least 32 printable ASCII characters and all are distinct. A bearer token confers exactly one `(profile, tier)`; a wrong-profile token is 401 before any store write. Framing checks mirror `egress_proxy.make_server`; `Idempotency-Key` is required; `stream: true` relays `turn_stream` as close-delimited HTTP/1.0 SSE.

What this is not: an ingress for the public internet, model selection, tool execution or a model call. It ships no tokens; the caller generates them. `HermesRunnerTransport` talks to a Hermes profile API you run - this repository does not install Hermes.

## `speech/` (local llama-server STT client)

`speech/__init__.py` defines `STTBackend` (`transcribe(audio, mime) -> (text, meta)`), `TTSBackend`, and a fail-closed factory: `STT_BACKEND=<name>` resolves `speech.<name>.make_stt(env)`; unknown or malformed names raise `ValueError`. The default and only published backend is `llama`.

`speech/llama.py` is a client for a loopback `llama-server` running Cohere Transcribe 2.0 Nano:

- Config: `STT_LLAMA_URL` (default `http://127.0.0.1:8181`; must be a literal loopback origin with no path, query or userinfo), `STT_LLAMA_FFMPEG` (default `ffmpeg`, must resolve to an installed executable), `STT_LLAMA_TIMEOUT_S` (finite, in (0, 180]). Invalid settings raise `ValueError` at construction.
- Every clip is decoded by ffmpeg to 16 kHz mono 16-bit PCM WAV with `-protocol_whitelist pipe` (stdin/stdout only; a container cannot read local files or URLs), bounded at 30 s plus one sample. Longer input is rejected (`clip_too_long`), never silently truncated. MIME is advisory: bytes are decoded regardless of the label.
- `has_speech_energy(wav)` is a conservative silence gate: at least three 20 ms frames above -55 dBFS AC RMS (DC offset ignored). It rejects silence and clicks, not arbitrary background noise; it is not a learned speech classifier. A rejected clip returns `("", {..., "reason": "no_speech"})` with no HTTP call.
- `LlamaSTT(client=...)` accepts an injected async client; the default is `httpx.AsyncClient(http2=False, trust_env=False, follow_redirects=False)`. It posts multipart `file` (clip.wav) with `model=cohere-transcribe-2.0-nano` to `/v1/audio/transcriptions`, requires a JSON object with a string `text`, and raises on non-200. No paid fallback exists.

What it is not: a model downloader, a process manager, a health prober, or a cloud STT client. It requires `ffmpeg` and `httpx`, and a running llama-server you provide.

## `surface_handoff.py`

`HandoffStore(home, principal)` is a per-profile append-only JSONL outbox at `data/handoff.jsonl`, bound to one profile home and principal.

- `offer(origin, target, kind, classification, summary, ref=None)` queues a handoff between the `ptt` and `telegram` surfaces: `origin != target`, `kind` is `artifact` or `summary`, `classification` is one of `standard`, `private`, `pii`, `unknown`, `summary` is bounded (4096 chars, one ellipsis if cut) and `ref` is bounded (200 chars). A `telegram` target refuses any classification other than `standard`.
- `pending(target)` lists undelivered offers in submission order; `receive(handoff_id)` appends a receipt, idempotent under replay; `resolve(ref)` returns the latest offer with that reference, its content and its receipt state, for this store only.
- Storage checks mirror the other stores: owned by the current user, no group/other permissions, no symlinks, single-link regular file, 4 MiB log cap, `flock` + `fsync` on append.

What it is not: a delivery mechanism. It records intent and receipt; the adapters on each surface still have to deliver and call `receive`.

## Offline assembly example

This runs without a network or any key. Every model-shaped value is an injected synthetic double. Run it from the repository root with `agent/` on the path.

```python
import io, json, sys, tempfile
from pathlib import Path
sys.path.insert(0, "agent")

from egress_proxy import EgressBudget, EgressProxy, TEXT_MODELS
from profile_router import ProfileRouter
from turn_shell import PrivacyFlag

def metadata(model):  # synthetic stand-in for the two metadata documents
    return (
        {"data": {"id": model, "endpoints": [{"tag": "fixture", "status": 0}]}},
        {"data": [{"model_id": model, "tag": "fixture", "safety_retention": False}]},
    )

class Response(io.BytesIO):
    status = 200

def forward(wire):  # synthetic double: not a model, no network
    body = {"choices": [{"message": {"role": "assistant", "content": "synthetic answer"}}]}
    return Response(json.dumps(body).encode())

with tempfile.TemporaryDirectory() as tmp:
    router = ProfileRouter(
        Path(tmp).resolve() / "profiles",
        proxy=EgressProxy(metadata, forward, EgressBudget(cap_micros=1_000_000)),
        identities={
            ("voice", "alice@example.com"): "alice",
            ("telegram", "alice.chat@example.com"): "alice",
            ("voice", "bob@example.com"): "bob",
        },
    )
    print(router.telegram("alice.chat@example.com", "hello", privacy_flag=PrivacyFlag.STANDARD))   # synthetic answer
    alice = router.context("voice", "alice@example.com")
    try:
        alice.read_memory(profile="bob")
    except PermissionError as error:
        print("refused:", error)                                # refused: profile_refused
```

To use the real transport you would build `EgressProxy(transport.metadata, transport.forward, budget)` from `OpenRouterTransport(api_key)` and an `EgressBudget.from_env(os.environ)`, which makes network calls billed to your provider account. This repository has not tested that path with real inference. Run it only after setting a spend limit, and treat the result as your own integration test.

## Tests and demo

```sh
env -u PYTHONPATH python3 -m unittest discover -s agent -p 'test_*.py'   # needs httpx: uv run --no-project --with httpx ...
env -u PYTHONPATH python3 -m unittest discover -s tests
env -u PYTHONPATH python3 agent/demo.py
```

Test counts are recorded in `CHANGELOG.md` once measured; read the current CI workflow result rather than assuming. `agent/README.md` lists each module's test file and its "what this is / is not".

What the tests cover, by file:

- `test_egress_proxy.py`: policy checks with fixture metadata (allowlist, ZDR/retention, endpoint pinning, routing-field refusal), loopback HTTP framing, the fixed transport, and the model budget reservation path (worst-case estimate, 601-request refusal, release on refusal, keep on error, persistence, window reset, concurrency, corrupt-ledger refusals, startup refusal, HTTP 403 on exhaustion).
- `test_aggregate_budget.py`: one ledger shared by model, STT, TTS and background kinds; worst-case STT reservation settled to measured duration; release; persistence and window reset; cap mismatch; cross-instance concurrency; env configuration; a shared file ledger charging model and speech against one cap.
- `test_turn_shell.py`: transitions, deadlines, generation fencing, journal chaining, failure handling, symlink refusal, and the tool-hop limit.
- `test_journal_checkpoint.py`: seal/rotation to 0400, anchor chaining, readback, retention pruning, tamper detection (sealed segment, anchor file, rewritten active segment, unreferenced segment), and backup bundling.
- `test_profile_router.py` and `test_profile_set.py`: surface convergence on one profile, cross-profile refusal, scoped tools, storage safety, timeout behavior, and profile-set validation.
- `test_typed_memory.py`: scoped remember/recall, operation replay, owner predicates on both link ends, place aliases, and revoked/expired leases.
- `test_hermes_backend.py`, `test_hermes_api.py`, `test_hermes_streaming.py`: shell admission, lease single-flight per principal, idempotency replay, cross-profile refusal, token selection and rejection, route/framing errors, SSE streaming and close-early lease release, and the loopback runner transport.
- `test_llama_stt.py`: factory fail-closed config, real ffmpeg decode of WebM/Opus and MP4/AAC to 16 kHz mono PCM, length bound, corrupt input, the energy gate, and the loopback request contract (via an injected httpx mock transport).
- `test_surface_handoff.py`: offer/pending/receipt roundtrip, Telegram standard-only rule, bounds, cross-profile isolation, resolve, and storage permission checks.

What they do not cover: real provider responses, real latency, an authenticated public ingress, multiple processes beyond the ledger flock tests, or hostile same-user code.

`demo.py` uses two synthetic users. It replaces `urllib.request.urlopen` and `socket.socket.connect` with functions that raise, so a stray network call would fail loudly. It prints a JSON report that labels every model-shaped value as a synthetic double, shows cross-profile reads refused, verifies the journal chain, and shows that a copy with an altered hash is detected. This exercises the policy code. It says nothing about model quality, latency, or privacy in production.

## Mapping from the blueprint to the code

| Blueprint step | Code |
|---|---|
| IDLE, CAPTURE | `idle`, `recording`, `received`, `transcribing` |
| GATE | `gated` (the state exists; the decision logic is the caller's privacy flag) |
| EXECUTE | `admitted`, `thinking`, `tool_wait` |
| VERIFY | `verifying` (no typed checks are shipped) |
| RESPOND | `speaking` (voice only; no audio is produced) |
| Append record | `logged` (journal append happens on every transition) |
| Abort and cancellation | `timed_out`, `cancelled`, generation bump |
| Seal and checkpoint | `journal_checkpoint.seal` / `verify` / `prune` |
| Bound spend | `egress_proxy.EgressBudget` |

## What is not built

- An installed Hermes runtime, middleware or plugin, and any integration with Hermes native tools or profiles. `hermes_backend`/`hermes_api` are the loopback seam in front of one, not the runtime.
- A push-to-talk app, a Telegram adapter, a public authenticated ingress, a speech server, or audio synthesis.
- Automatic content classification or a local model route. The router checks explicit privacy flags, not semantic sensitivity. No cloud-to-local failover exists; private, PII, and unknown content stop rather than going to cloud.
- Consent, confirmation, and authorization-at-effect logic beyond the explicit flags and the handoff standard-only rule.
- An OS or process sandbox, or any defence against the server administrator.
- A billing reconciliation system: the budget ledger bounds committed spend, it does not read provider invoices.
- Encryption at rest, shared family memory, local OCR, indexing, retrieval, or the Pulse view.
- Any measurement of real inference, availability, or latency.
- Windows support.
