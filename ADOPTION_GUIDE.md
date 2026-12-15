# Adoption guide (written for an AI agent working for an operator)

Read this if you are an AI coding agent helping a person decide what to build from this repository. Read it, then explain it to them in plain language. Do not paste it at them. Run the interview in section 3 before you build or install anything.

## 1. What this repository is, and is not

It **is** a design (`BLUEPRINT.md`), three small stdlib-only Python modules with offline tests and a synthetic demo (`agent/`, documented in `IMPLEMENTATION.md`), and archived examples of one private deployment's operations files (`ops/`).

It is **not** a personal assistant you can install. Do not tell your operator it is. Specifically it does not provide:

- Hermes middleware or a Hermes plugin, a push-to-talk web app, a Telegram adapter, speech-to-text or text-to-speech integration, or an OS sandbox.
- Production budget accounting. A spend cap at the provider is your only hard limit.
- Any tested real model inference.
- An automatic privacy classifier or a local model route. The router refuses unknown/private/PII flags before outbound work. An authenticated trusted adapter must explicitly approve the full memory/history/input payload as STANDARD before using the cloud route; the starter cannot determine that approval for you.
- An immutable log, or any guarantee about latency, availability, or privacy.
- Privacy from the server administrator, or from a malicious process running as the same user.
- Local OCR, indexing, or the Pulse view (all planned).
- Windows support.
- A turnkey deployment. Several files the `ops/` units refer to are absent; `ops/rebuild/REBUILD.md` lists them.

Roadmap dates in the blueprint, including 15 February 2027, are targets.

### What you can do today

1. **Evaluate and learn (needs no accounts or keys).** Run the tests and the demo:
   ```sh
   env -u PYTHONPATH python3 -m unittest discover -s agent -p 'test_*.py'
   env -u PYTHONPATH python3 agent/demo.py
   ```
2. **Adopt the ideas or modules into the operator's own integration.** Read `IMPLEMENTATION.md`, check each module's source for the real API, and write the integration the operator needs. Say clearly that this is new engineering work, and that the modules' stated limits carry over.
3. **Plan a full assistant.** Use sections 3 and 4 to produce a plan with the operator. The plan is theirs to implement and verify. This repository will not do it for them.

## 2. Design in one picture

This is the intended shape. Only the boxes marked `[in this repo]` exist as code here.

```
 surfaces (operator-built)         outer shell                       model route
 +---------------------+     +-----------------------------+     +--------------------------+
 | voice / web app     |---->| turn state machine          |     | loopback egress proxy    |
 | Telegram (async)    |---->|   [in this repo: turn_shell]|---->|   [in this repo]         |
 | file drop           |     | scoped profile capabilities |     | one pinned ZDR endpoint, |
 +---------------------+     |   [in this repo: profile_   |     | no provider fallback     |
                             |    router]                  |     +--------------------------+
 Authentication happens in   | hash-chained metadata log   |
 the operator's adapter,     |   [in this repo: turn_shell]|     Speech providers are a
 before the router is called +-----------------------------+     separate path, outside ZDR.
```

Principles worth explaining to the operator:

1. **One core, several surfaces.** A separate voice loop beside a separate chat gateway drifted apart in persona, tools, and memory in the reference deployment. One shared core with per-user profiles avoids that.
2. **Deterministic code owns safety.** Consent, isolation, timeouts, and routing rules are enforced in code, not by asking a model to remember a rule.
3. **Private means private to a defined boundary.** Say exactly what that boundary is (section 6).

## 3. The decision interview

Ask each question. Record the answer. Repeat the trade-off back in one sentence. Do not skip to the build.

1. **What is the threat model?** Who must the data be hidden from: other members, the model provider, outsiders on the internet, the operator? The design here protects against some of these and not others (section 6). If the answer includes "the operator," this design does not provide it.
2. **Which surfaces?** Web or voice app on a private network, Telegram, file drop, or text-only. None is provided as code. Each is operator-built work, and Telegram is not end-to-end encrypted and sits outside any private network.
3. **Speech: cloud or local?** Cloud speech is outside the model route's ZDR checks and has its own retention terms. In the owner's bake-off (48 noisy scripted English clips per engine) cloud Nova-3 scored 6.4% word error, local Parakeet TDT 9.1%, local Whisper 19.4%, and none cleared the preregistered gate. That is a small, English-only, dated sample.
4. **Which model route?** Open-weight only, through the egress module's fixed target, with endpoints checked for ZDR metadata and no provider fallback. The operator must verify the licence of each open-weight model, check current provider metadata, and set a hard spend cap on the provider key. ZDR metadata is a label, not proof.
5. **What hosting?** The reference deployment used a small rented VPS joined to a Tailscale network. Hardware sizes and prices change; get current figures yourself. A home machine is a possible alternative. See `ops/compute/README.md` for what is and is not there.
6. **What does "private" mean here?** See section 6, and make the operator say it back.
7. **Who participates, and how is consent handled?** One profile per person. Consent to join is not the same as governance: decide who can change the rules, see logs, and delete data.
8. **Budget.** The design ceiling is $15 per month with a separate $15 one-off for a release evaluation. The October 2026 estimate was $13 per month, not a current bill, and prices change. Write the number down before provisioning anything.
9. **Language.** One or several. Test code-switching explicitly if you need it.
10. **How will changes be evaluated?** Keep a small held-out set of turns and adversarial checks, and run them before changing a prompt, model, or tool. Check that the metric has room to move before optimizing against it.
11. **Backups, retention, deletion.** Decide and write down what is backed up, who holds the key, how long copies live, and how a member's data is deleted, including from backups. Nothing here implements it.

## 4. Build order for an operator-built system

Ship text before voice; voice multiplies failure modes. The third column says what this repository gives you.

| # | Step | Provided here | Check before moving on |
|---|---|---|---|
| 1 | Host, service user, private-network join | Archived notes only | You can reach the host over the private network and still have a console fallback |
| 2 | Firewall: no public inbound application ports | Archived example rule | Probe from outside; remember this proves only that those ports did not answer (section 6) |
| 3 | Secrets in a mode-600 environment file; hard spend cap at the provider | `.env.example` (names only) | You can name each variable without printing values |
| 4 | Egress proxy on loopback with distinct per-tier tokens | `agent/egress_proxy.py` | Offline tests pass; one live call, made by the operator, returns a clean completion and shows up against the spend cap |
| 5 | Authenticated ingress adapter | **Absent** | A forged or duplicated identity header is rejected, and the app cannot be reached around its proxy |
| 6 | Per-person profiles and storage | `agent/profile_router.py` | Profile A cannot read profile B's memory, sessions, or events |
| 7 | Turn state machine and journal | `agent/turn_shell.py` | A stale turn's late result is discarded; the journal verifies; you keep an external checkpoint of its last hash |
| 8 | Real agent runtime (Hermes) integration | **Absent** | Operator-defined; see `IMPLEMENTATION.md` for what has to be carried across |
| 9 | Speech | **Absent** | Measure release to first audio, not just a 200 response |
| 10 | Telegram | **Absent** | Same profiles as other surfaces; sensitive content never routed to it |
| 11 | Backups with a tested restore | **Absent** (script not shipped) | Restore one file from an encrypted copy |
| 12 | Held-out evaluation set | **Absent** | Re-runnable; baseline recorded |

## 5. Lessons reported from the reference deployment

These came from one deployment. They are not benchmarks.

- Split surfaces drift. One core, several doors.
- A bare ZDR flag is not enough. Pin an explicit endpoint, forbid fallback, and refuse when nothing qualifies. The egress module does this per request; it does not certify the provider.
- Several voice and agent frameworks bind to all interfaces by default. Bind to loopback and verify with a listing of listening sockets. Do not rely on the firewall alone.
- `tailscale serve` is private to the tailnet; `tailscale funnel` is public. Check `tailscale serve status`.
- An identity header is only as trustworthy as the proxy that sets it. Test with forged, missing, and duplicated headers.
- A silent tool failure makes the model look wrong. Return explicit reason codes and log them.
- If you stream local text-to-speech, stream frames. In one test, buffering a whole file changed time to first audio from about 0.1 s to about 1.7 s.
- Buffer-by-default and first-byte numbers from isolated runs do not describe full-turn latency.

## 6. Security minimums, and what they do not do

1. No public inbound application ports on the host. This is a policy you maintain, not a proven property. A check of a few TCP ports (for example 22, 80, 443) shows only that they did not answer. It does not cover UDP (including the WireGuard transport Tailscale uses), services reachable from the tailnet, the provider console, or outbound traffic.
2. Tailscale carries the traffic. It limits who can reach the host on the network. ACLs are allow rules between devices or tags. They do not authenticate application users, and they do not hide data from the operator or from anyone with root on the host. Review current Tailscale documentation for plan limits and for features such as Tailnet Lock. This repository does not verify them.
3. Strong sign-in (passkey or hardware key) on the identity provider behind the tailnet.
4. Secrets only in mode-600 environment files on the host, never in git, prompts, chats, or shell history.
5. One profile and memory store per person, with no cross-profile reads without that person's consent. In `profile_router.py` this is enforced in-process only; it is not an OS boundary.
6. Private, PII-flagged, or unknown content must not reach a cloud route, including as a result of a failover. The router enforces the flag boundary by refusing anything except explicit STANDARD. It does not classify content and has no local route: unknown means stop. The integrator must decide sensitivity across saved memory, history, and input before attesting STANDARD.
7. Encrypted off-box backups with a tested restore, plus a written retention and deletion policy.

## 7. Claims you must not make to the operator

- That this is a complete personal assistant, or that it is installed or ready to install.
- That the journal is immutable. It is tamper-evident at the application level.
- That privacy, latency, or availability is guaranteed or measured in production.
- That ZDR means the provider keeps nothing, or that ZDR covers speech.
- That an automated classifier decides what is private.
- That it protects against the server administrator or against same-user malicious code.
- That zero open ports means zero attack surface.
- That Telegram is private.
- Any cost, benchmark, or plan limit as current, unless you checked it yourself today.

## 8. Where to look

| Need | File |
|---|---|
| Design, locks, dated evidence, roadmap target | `BLUEPRINT.md` |
| What the code does, how to assemble it, what is missing | `IMPLEMENTATION.md` |
| Member-facing explanation template | `MEMBER_GUIDE.md` |
| Optional compute node bootstrap (archived) | `ops/compute/` |
| Archived deployment notes, file inventory, absent files | `ops/rebuild/REBUILD.md` |
| Persona and tool-routing prompts | `prompts/loro_en.md`, `prompts/loro_es.md` |
| Environment variable names | `.env.example` |
| Pre-publish checks | `ops/rebuild/scan_secrets.sh`, `scripts/scan_public.py` |
