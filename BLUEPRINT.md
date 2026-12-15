# Loro Blueprint

Technical design for a household-scale personal AI. Revised 14 December 2026.

This document separates three things and labels each: what a dated record says was **deployed** in the owner's reference deployment, what exists as **prototype code** in this repository, and what is only **planned**. Dates matter: every number below is a past measurement or a past estimate, not a current guarantee. For what the shipped code does, read `IMPLEMENTATION.md`.

## 1. Thesis and locks

Loro is a personal assistant sized for one household, with a running-cost ceiling of $15 per month and a separate $15 one-off cap for a release evaluation. The $13 per month figure from October 2026 is an estimate, not a current bill.

Four locks constrain every design choice:

1. **No proprietary model in the answering path.** Answers come from open-weight models.
2. **ZDR-pinned and fail closed.** A request goes to an endpoint whose metadata passes the ZDR checks, with no provider fallback. If no endpoint qualifies, the request is refused. See the caveat in section 2: ZDR is a target, not a certification.
3. **Per-person isolation and opt-in.** One person's memory and audio are not read for another person without that person's opt-in.
4. **Sensitive content stays on the private tailnet.** Private or unknown content never falls back to a cloud route or to Telegram.

### Status at a glance

| Item | Status | Basis |
|---|---|---|
| Private-network push-to-talk (PTT) on a custom voice loop with cloud speech | Deployed in the reference deployment | Record of 24 November 2026; not reproducible from this repository |
| Separate Hermes Telegram gateway, asynchronous and non-sensitive | Deployed in the reference deployment | Same record |
| Public TCP exposure | 0 of 5 probed ports reachable | A limited probe, not a measure of attack surface |
| Local router, egress proxy, turn shell | Prototype code in `agent/` | Offline synthetic tests only (see `IMPLEMENTATION.md`). The router has no local route or classifier. Unknown/private/PII flags are refused; a trusted adapter must explicitly approve the complete payload as STANDARD for cloud egress |
| One real shared Hermes core with per-user state | Planned | Target date 15 February 2027, a goal and not a promise |
| Local OCR, index, retrieval, Pulse observability | Planned, not implemented | |
| Learned decision gates (Layer 2) | Proposed, not implemented | |

An earlier private prototype record (2 December 2026) counted 58 offline synthetic tests, with zero socket attempts, covering the local router, egress proxy, and shell only. It did not cover real runtime integration, production memory migration, provider isolation, or OS isolation. That count belongs to the private prototype's suite. The measured count for this repository's suite is in `IMPLEMENTATION.md`. The same record measured an isolated no-op local HTTP call at 1.797 ms p50 and 2.620 ms p90, excluding authentication. That is a floor for one local hop, not a turn latency.

## 2. Evidence that constrains the design

All figures below come from the owner's reference deployment and bench runs in the dates shown. Re-measure before relying on any of them.

- **PTT latency, 23 October 2026.** Release to first audio: 3.673 s p50 and 6.081 s p90. 11 of 12 attempts completed; one produced no audio. A proposed admission gate for a replacement is at most 2 s p50 and at most 6 s p90 over at least 30 bilingual synthetic full turns, then a consented smoke test, measured to first substantive audio with failures reported. No replacement has met this gate.
- **Speech bake-off.** 48 noisy scripted English clips per engine. Word error rate: cloud Nova-3 6.4%, local Parakeet TDT 9.1%, local Whisper 19.4%. None cleared the preregistered fidelity gate. Text-to-speech time to first byte, isolated, 10 lines: 102 ms local versus 468 ms cloud. Local synthesis was not adopted. Small, scripted, English-only samples do not generalize to household speech.
- **Split surfaces drift.** A separate voice loop and Telegram gateway diverged on persona, tools, and memory. This is the reason for one shared core.
- **ZDR is a target, not a certification.** It requires an explicit endpoint allowlist and no provider fallback. It does not cover speech, and it does not prove what a provider retains.

## 3. Layer 1: a deterministic outer state machine

Plain code, not a prompt, owns the principal and surface, consent, resource bounds, cancellation, authorization at effects, audit, and safe terminal branches. The nominal path is:

```
IDLE -> CAPTURE -> GATE -> EXECUTE -> VERIFY -> RESPOND -> append record -> IDLE
```

Guard branches the model cannot bypass:

- **GATE to drop or hold:** an unaddressed or unconsented turn.
- **GATE to local-or-stop:** a privacy escalation blocks the cloud route. The turn re-enters EXECUTE locally or ends. Private, PII, or unknown content never falls back to cloud or to Telegram.
- **EXECUTE to abort:** a watchdog or a failover. Cancellation bumps a generation counter so late results are discarded. The 6 s and 12 s limits are design parameters, not measured optima.
- **VERIFY to refusal:** a typed check fails.

Whether a speech disclosure is permitted is decided before any audio leaves the device. Logging is metadata only. The journal is append-only at the application level and hash-chained: tamper-evident, not write-once storage. Replay and training capture are off by default.

`turn_shell.py` implements the state machine, generation fencing, watchdogs, and journal. It records the privacy flag but does not act on it. Consent, ingress authentication, and content classification remain the integrator's responsibility. The router separately enforces a fail-closed flag check: only explicit STANDARD permits cloud egress; all other flags stop. No local route exists. See `IMPLEMENTATION.md`.

## 4. Layer 2: typed decision glue (proposed)

Between GATE and EXECUTE, each decision is atomic: a state and a question go in, and a typed result comes out (a yes/no probability or a categorical route). A decision never generates prose or arguments. Candidate gates are: addressed to the agent, privacy escalation, agent versus pipeline, and durable fact.

A rules or regex baseline must always exist, and a calibrated model has to beat it. Outputs are advisory inside policy: they may tighten (escalate, route local, refuse) but never lower privacy or grant permission. Status: proposed. No gate is implemented here, there are no production thresholds, and no benchmark is claimed.

## 5. Layer 3 and two contrast cases

- **3A, stochastic reasoning** by a Hermes-style agent. Implementation is shared; data is not. Each person has separate state and surface capabilities.
- **3B, auditable local pipelines** (OCR, index, retrieval, typed verified tools), verified by software. Not implemented here, and no blanket correctness guarantee is claimed.

**Contrast A: external speech versus a local document.** A voice turn uses cloud speech-to-text and text-to-speech, which sit outside ZDR. Layer 1 settles disclosure before audio leaves. If the content is private or unknown, the only branches are local or stop. A dropped receipt would take the agent-versus-pipeline route to 3B: OCR, a per-person index, and retrieval with zero cloud calls and zero tokens. That route is planned, not built.

**Contrast B: user authority versus routing.** A request such as "send this summary to someone" may be routed to a relay pipeline, but routing is not authority. Authorization happens at the effect, with the principal confirming the payload. A high "addressed" score grants nothing, and a low privacy score cannot lift a Layer 1 lock.

## 6. Learning and fine-tuning limits

Three timescales, kept apart:

1. Mutable facts live in memory and retrieval, never in model weights.
2. Reviewed skills.
3. Late, narrow supervised training or teacher distillation, compared against the rules baseline and against a stock small model.

Synthetic data comes first. Real examples need consent and review, and there is no default transcript export. Evaluation gates are blinded and held out (correctness, refusals, leakage, latency and cost), followed by shadow mode without effects, then human promotion with rollback. The current assessment is that rules plus a stock model may be enough for several gates. Fine-tuning has to justify itself on measured error.

External inference is optional and limited to approved open-weight routes. A no-secret compute node exists only as an archived bootstrap script (`ops/compute/`); no hub-side router for it is implemented, and it is neither deployed nor required. Telegram is neither a privacy channel nor part of the tailnet.

## 7. Target of 15 February 2027, and open questions

This is a goal, not a delivery promise. The measurable form:

- One real shared Hermes core with per-user state and surface capabilities, behind cutover gates: first the latency admission measure in section 2, then the consented smoke test.
- Local OCR, index, and retrieval with zero cloud calls and tokens, scoped per person.
- A private Pulse view of health, latency, tool success, and spend. "Readable at a glance" is a design aim, not a refresh-rate commitment.
- Use the existing hub first, and upgrade hardware only on measured need.

Training, shared rooms, and calibrated gates follow, conditional and unpromised.

Open questions:

1. Which privacy claim is credible today.
2. Data placement.
3. Compute placement.
4. Participation and governance. Consent is not governance.
5. The architecture boundary.
6. Whether a first narrow fine-tune beats rules or a stock model.
7. Efficiency.

The evidence supports a bounded architecture. It does not yet support privacy or latency claims beyond the records above.
