# Implementation notes

What `agent/` implements, how the pieces fit together, and what is missing. This is an experimental standalone component, not a unified Hermes runtime. Read `BLUEPRINT.md` for the design and its status.

Where this document and a module's source disagree, the source is right. Report the disagreement.

## Contents

- Scope and requirements
- What the router does with every turn (read before feeding it data)
- `egress_proxy.py`
- `turn_shell.py`
- `profile_router.py`
- Offline assembly example
- Tests and demo
- Mapping from the blueprint to the code
- What is not built

## Scope and requirements

| Module | One line |
|---|---|
| `egress_proxy.py` | Policy gate and loopback HTTP server for model requests, with a fixed OpenRouter transport |
| `turn_shell.py` | Per-turn state machine, generation-based cancellation, watchdogs, hash-chained metadata journal |
| `profile_router.py` | Per-profile capability objects and JSON storage, wired through the shell and the proxy |
| `demo.py` | Synthetic, no-network walk through the three modules |

- Python standard library only. No package installer: put `agent/` on the import path. The modules import each other by bare name (`from egress_proxy import ...`).
- macOS and Linux. `turn_shell.py` imports `fcntl`, so Windows is unsupported. The stated target is Python 3.11 or newer; version coverage is pending verification.
- Nothing runs on import. The only code that reads credentials is `egress_proxy.main()`, and neither the tests nor the demo call it.

## What the router does with every turn

Read this before giving the router any data.

- `ProfileRouter` has **one** model route: the egress proxy, which is a cloud route (OpenRouter). There is no local model path and no local fallback.
- `voice()` and `telegram()` default to `privacy_flag=PrivacyFlag.UNKNOWN`. UNKNOWN, PRIVATE, PII, strings, and invalid flags raise `PermissionError("cloud_privacy_refused")` before metadata, inference, or session writes. Only the enum `PrivacyFlag.STANDARD` admits a turn. The shell itself records flags but is not a content classifier.
- For each explicitly admitted STANDARD turn, the router sends the profile's saved memory (as a system message), stored session history, and new message. The trusted adapter's approval must cover all of that context, not only the latest input.
- This is a caller-attested flag gate, not an automatic content gate. Do not blindly mark all input STANDARD. The integrator must authenticate callers and decide whether the entire stored context and input may leave the host; otherwise leave UNKNOWN and the turn stops. Code running in the same process can bypass these APIs; this is not a sandbox.
- The egress proxy's retention checks use provider metadata and are not proof of provider behavior.

## `egress_proxy.py`

### The policy object

```python
EgressProxy(metadata, forward)
proxy.open(tier, payload)   # returns whatever forward(wire) returns, or raises Refused
```

`metadata(model)` returns two parsed JSON documents: the model's endpoint list and the provider's ZDR endpoint listing. `forward(wire)` sends the request and returns a response object. The injected functions are what make offline tests possible: `OpenRouterTransport(api_key).metadata` and `.forward` are the real ones.

`open()` refuses with `Refused` (a local policy refusal, never a completion) unless all of these hold:

1. `tier` is `"voice"` or `"text"` and `payload["model"]` is in that tier's tuple (`VOICE_MODELS` or `TEXT_MODELS`). A model in one tier is not allowed through the other, and exhausting the voice tier never falls through to the text tier. The model slugs are an inherited allowlist. They are not an availability or endpoint-certification guarantee. Edit them only after checking each model's licence and current metadata.
2. The payload contains only fields on a fixed allowlist (chat parameters such as `messages`, `tools`, `max_tokens`). Any routing field a caller supplies, `provider` included, is refused.
3. The metadata's model id equals the requested model, and endpoint tags are unique.
4. At least one endpoint is eligible. An endpoint is eligible when its status is the integer `0`, its tag matches exactly one row in the ZDR listing, and that row's `safety_retention` field is literally `False`.

If checks pass, the module adds a `provider` object to the request: `only` set to **one** eligible endpoint (the first by sorted tag), `allow_fallbacks: false`, `zdr: true`, `data_collection: "deny"`, and `require_parameters: true`. Any unexpected exception during the checks becomes `Refused("policy_unavailable")`, so the failure path is also closed.

Consequences to understand:

- Selection is deterministic, not load-balanced, and has no retry. If the chosen endpoint is unhealthy when the request is made, the request fails; the module does not try another endpoint or provider.
- Metadata is fetched fresh for each request (two extra HTTPS GETs). There is no cache, so there is no stale-metadata window beyond the time between the check and the forward. The extra latency was not measured.
- The check runs against a provider's published metadata. It does not verify what a provider does with the data.

### The fixed transport

`OpenRouterTransport(api_key)` talks only to `https://openrouter.ai/api/v1/` over TLS. It ignores proxy environment variables, never follows redirects, never forwards the caller's own authorization header, and sends the upstream key itself. Timeouts are 10 s for metadata and 30 s for the model request. Metadata responses are capped at 16 MiB. Upstream HTTP errors are reduced to a generic message and the upstream body is not exposed.

### The loopback server

`make_server(core, tokens, port=8643)` returns an HTTP server bound to `127.0.0.1`. It exposes `POST /voice/v1/chat/completions` and `POST /text/v1/chat/completions`.

- `tokens` must be exactly two distinct strings, one per tier, each at least 32 printable ASCII characters. A token selects a tier; it does not identify a person or a profile. Any local process that holds a token can use that tier.
- Requests must carry exactly one bearer authorization header and a single `Content-Length` (at most 2 MiB), `Content-Type: application/json`, no transfer encoding, and no content encoding. JSON with duplicate keys or non-finite numbers is rejected.
- Policy refusals return HTTP 403 with a generic code. Upstream failures return 502. Responses stream through unbuffered. A mid-stream failure closes the connection and does not invent a completed response.
- Request logging is suppressed entirely: no paths, bodies, headers, tokens, or exception text.

`main()` reads `OPENROUTER_API_KEY`, `LORO_EGRESS_VOICE_TOKEN`, and `LORO_EGRESS_TEXT_TOKEN` from the environment and serves on loopback. This is the CLI startup path that reads credentials. Calling `OpenRouterTransport` methods directly also reaches the network; the offline demo never uses that transport. Set a hard spend limit on the provider key first. See `.env.example` for the variable names.

### Not in the proxy

No retry, rate limiting, spend accounting, request persistence, availability or endpoint certification, speech routing, or per-person authorization.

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

`EventLog(path)` is an append-only JSON-lines file with a SHA-256 hash chain: each record carries the previous record's hash and its own. Appends take an exclusive lock, open without following symlinks, create mode 0600, `fsync` after each write, and refuse anything that is not a regular file, any record over 4096 bytes, and any journal whose chain does not verify. A journal failure puts the turn in `failed` and stops further effects.

Records are **metadata only**: event type, turn id, generation, surface, state from/to, privacy flag, a reason code, a sensitive marker, and timestamps. The public `emit()` accepts only the `BACKEND` event and **discards any fields the caller passes**. There is no free-text path to disk.

`verify()` returns `{"records": n, "last_hash": ...}` or raises `JournalError`.

What the journal is not:

- It is **tamper-evident, not immutable.** The check detects edits to the middle of a chain. It cannot detect deletion of the tail, or replacement of the whole file by a rewritten valid chain. For that, record `last_hash` and the record count somewhere the log writer cannot modify, and compare later.
- It is not write-once storage. Anyone with the same file permissions, or root, can alter it.
- Every append rescans the whole file to find the chain tail, so cost grows with file length. There is no rotation.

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

**Authentication is not in this module.** `router.context(surface, principal)` trusts that your adapter has already authenticated the principal. A profile name, or a header a client supplies, is never authentication. Building an authenticated ingress (a web app, a Telegram adapter) is outside this repository.

### What a profile context can do

`router.context(surface, principal)` returns an opaque in-process capability object. Its methods are `read_memory`, `remember`, `read_session`, `read_events`, `call_tool`, and `read_shared_memory` (always refuses). An optional `profile=` argument exists only to be checked: naming any profile other than your own raises `PermissionError`. Contexts are not deserialized from user input.

Storage lives under `root/<profile>/` as `memory.json`, `sessions.json`, and `events.jsonl`. The router requires directories and files owned by the current user with no group or other permissions, rejects symlinks and hard-linked files, verifies the directory identity on each access, and caps files at 2 MiB and each text at 32,768 characters. Writes go to a temporary file, `fsync`, and an atomic rename.

### Turns

`router.voice(principal, text, session="default", privacy_flag=PrivacyFlag.UNKNOWN)` and `router.telegram(principal, text, session="default", privacy_flag=PrivacyFlag.UNKNOWN)` each run one turn through a `TurnShell` and the proxy: `voice` uses the voice tier and the first entry of `VOICE_MODELS`; `telegram` uses the text tier and the first entry of `TEXT_MODELS`. "Voice" here is a routing and state-machine label. No audio is handled.

During a turn the router offers the model the profile's allowed read-only tools. A model-requested tool is checked against the profile's scope, and a call that names another profile is refused. At most one backend request per profile can be outstanding, including after a timeout, so a new turn that needs the backend during that window fails. The answer and the user message are committed to `sessions.json` only if the turn is still current at the commit point. Any failure after input validation surfaces as `BackendUnavailable` with no provider text; invalid input raises `ValueError` or `PermissionError` before any request is made.

### What isolation means here

- Capabilities and storage checks prevent one profile's context from reading another profile's data through this API.
- This is **in-process**. Code running as the same operating-system user, a debugger, or root is not stopped. It is not a sandbox.
- It gives **no privacy from the server administrator**, who can read the files.
- The prompt for each turn contains that profile's memory and session history, which leave the host for the model route (see above).

## Offline assembly example

This runs without a network or any key. Every model-shaped value is an injected synthetic double. Run it from the repository root with `agent/` on the path.

```python
import io, json, sys, tempfile
from pathlib import Path
sys.path.insert(0, "agent")

from egress_proxy import EgressProxy, TEXT_MODELS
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
        proxy=EgressProxy(metadata, forward),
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

To use the real transport you would build `EgressProxy(transport.metadata, transport.forward)` from `OpenRouterTransport(api_key)`, which makes network calls billed to your provider account. This repository has not tested that path with real inference. Run it only after setting a spend limit, and treat the result as your own integration test.

## Tests and demo

```sh
env -u PYTHONPATH python3 -m unittest discover -s agent -p 'test_*.py'
env -u PYTHONPATH python3 agent/demo.py
```

Measured locally on macOS / Python 3.14.9: **63 core tests and 15 publishing/privacy/documentation/boundary regression tests pass**. CI also runs macOS/Linux on Python 3.11 and 3.14; check the current workflow result rather than assuming those jobs passed.

What the tests cover, by file:

- `test_egress_proxy.py`: the policy checks above, with fixture metadata. A class of HTTP tests starts the server on loopback with an ephemeral port and drives it with a local client; there are no outbound connections. A transport class checks the final serialized request, error handling, and no redirects.
- `test_turn_shell.py`: transitions, deadlines, generation fencing, journal chaining, failure handling, symlink refusal, and the tool-hop limit.
- `test_profile_router.py` and `test_profile_set.py`: surface convergence on one profile, cross-profile refusal, scoped tools, storage safety, timeout behavior, and profile-set validation.

What they do not cover: real provider responses, real latency, an authenticated ingress, multiple processes, or hostile same-user code.

`demo.py` uses two synthetic users. It replaces `urllib.request.urlopen` and `socket.socket.connect` with functions that raise, so a stray network call would fail loudly. It prints a JSON report that labels every model-shaped value as a synthetic double, shows cross-profile reads refused, verifies the journal chain, and shows that a copy with an altered hash is detected. This exercises the policy code. It says nothing about model quality, latency, or privacy in production.

## Mapping from the blueprint to the code

| Blueprint step | Code |
|---|---|
| IDLE, CAPTURE | `idle`, `recording`, `received`, `transcribing` |
| GATE | `gated` (the state exists; the decision logic does not) |
| EXECUTE | `admitted`, `thinking`, `tool_wait` |
| VERIFY | `verifying` (no typed checks are shipped) |
| RESPOND | `speaking` (voice only; no audio is produced) |
| Append record | `logged` (journal append happens on every transition) |
| Abort and cancellation | `timed_out`, `cancelled`, generation bump |

## What is not built

- Hermes middleware or plugin, and any integration with a Hermes runtime or its native tools.
- A push-to-talk app, a Telegram adapter, an authenticated ingress, or speech.
- Automatic content classification or a local model route. The router checks explicit privacy flags, not semantic sensitivity. No cloud-to-local failover exists; private, PII, and unknown content stop rather than going to cloud.
- Consent, confirmation, and authorization-at-effect logic.
- An OS or process sandbox, or any defence against the server administrator.
- Production budget accounting. A provider-side spend cap is the only limit.
- An external checkpoint for the journal, journal rotation, or shared family memory.
- Local OCR, indexing, retrieval, or the Pulse view.
- Any measurement of real inference, availability, or latency.
- Windows support.
