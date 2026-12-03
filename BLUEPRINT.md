# Loro v2 — Architecture Blueprint & Open-Core Plugin Seams

**Status:** Architectural Blueprint (Pre-Unification Edition — December 2026)  
**Companion repo:** `loro-starter` (MIT, open-core foundation)  
**Truth-in-advertising:** This document draws a hard line between **`[LIVE]`** (deployed and measured in production on the reference build), **`[IN PROGRESS]`** (the December 2026 runtime unification sprint), and **`[PLANNED]`** (the Jan–Mar 2027 build-in-public milestones). Every cost and benchmark cited below is measured unless marked as a target.

---

## 1. Thesis: Sovereign Personal AI Without Subscription Lock-In

Most "personal AI" setups today force an ugly trade-off:
1. **Walled-garden subscriptions** ($20–$200/mo per person) where prompts, voice, and memory live on someone else's servers, tools are locked to one vendor, and access evaporates the day an institutional seat or subscription ends; or
2. **Brittle local-only rigs** that require expensive always-on GPUs, break when a home router drops, or sacrifice too much accuracy on everyday tasks (speech recognition, web verification, tool calling).

Loro's thesis is a **third path — an open-core, consumer-owned personal AI network** running on a single $6.50–$12/mo VPS behind a private WireGuard mesh (Tailscale), built on the **Hermes Agent** harness, using **open-weight models only** behind strict zero-data-retention (ZDR) routing, and designed from day one to migrate incrementally toward local compute as hardware and small models improve.

**Design axioms (non-negotiable locks):**
- **Sovereignty & zero public attack surface:** No public inbound ports on the hub. The private network (tailnet + Tailnet Lock + ACLs) *is* the security perimeter.
- **Open-weight agent path only:** No proprietary models in the runtime that answers users. Any cloud inference must be ZDR-only, provider-allowlisted, and fail closed.
- **Hard budget ceiling:** **≤ $15/month** all-in for a multi-person household hub (VPS + speech + open-weight inference), and **≤ $15 one-off** per release for evaluations.
- **Epistemic honesty over banter:** Verify-then-answer for real-world claims, explicit reason codes (`verified`, `single_source`, `no_source`, `not_in_sources`, `backend_down`), construct-identified evaluation harnesses, and refusal over hallucination.
- **Consent & strict isolation:** One isolated memory store and profile per person. A second user's data or passive audio is never read or collected without that person's own explicit opt-in.

**Open-core posture:** The blueprint, ops scaffolding, evaluation patterns, and modular Hermes plugins are MIT-licensed public goods. Commercial services, turnkey household/small-business deployments, or vertical workflows can be built *on top* of this open core without enclosing the foundation.

---

## 2. The Mental Model: Three-Layer Engineered Agent Architecture

Early prototypes treated the voice assistant as one monolithic LLM loop glued to chat transports. That fails in two predictable ways: (a) transport, state, and safety logic leak into prompts, and (b) every minor surface change (voice vs. text, walking vs. desk) breaks memory or tool parity.

Loro v2 converges on a **three-layer architecture** that wraps a replaceable stochastic core inside deterministic outer guarantees and auditable local pipelines:

```
┌────────────────────────────────────────────────────────────────────────────┐
│ LAYER 1 (OUTER SHELL): DETERMINISTIC STATE MACHINE                         │
│ Tailscale Identity & ACLs · Explicit Consent & Confirmation Gates          │
│ Turn FSM (IDLE→REC→STT→GATED→THINK→SPEAK→LOG) · Watchdogs (6s / 12s)       │
│ Spoke Health & Failover (≤ 1.5s) · Immutable Privacy-Flagged JSONL Log     │
├────────────────────────────────────────────────────────────────────────────┤
│ LAYER 2 (GLUE): SYSTEM-ONE DECISION GATES                                  │
│ Deterministic Regex + Calibrated Lightweight Local Classifier              │
│  [G1] Addressed to agent?            [G2] Private / PII → Local-Only?      │
│  [G3] Deterministic tool vs Agent?   [G4] Durable fact / High-risk action? │
├───────────────────────────────────┬────────────────────────────────────────┤
│ LAYER 3A: STOCHASTIC INNER CORE   │ LAYER 3B: DETERMINISTIC INNER CORE     │
│ Unified Hermes Harness (EN + ES)  │ Auditable Pipelines & Verified Stack   │
│ • Strictly isolated per-user      │ • Local Doc/OCR: OCRia-nano-1 (8.1M)   │
│   profiles + explicit opt-in      │ • Local Memory Index: EmbeddingGemma-2 │
│   shared group profile            │   + SQLite FTS5 / vector store         │
│ • Cloud Brain (ZDR, pinned):      │ • Speech: Deepgram Nova-3 / Aura-2     │
│   DeepSeek V4.1-Flash (low effort)│   (incumbent) or local Phonon TTS /    │
│ • Local Brain Target (distilled): │   Parakeet v3 STT (GPU/burst)          │
│   Inkling 2 Mini (26.4B / 3.4B    │ • Verified Tools: typed contracts,     │
│   active MoE, Apache 2.0)         │   per-tool timeouts, verify_fact       │
│                                   │ • Pinned deps, allowlists & evals      │
└───────────────────────────────────┴────────────────────────────────────────┘
```

**Why this separation matters:**
1. **Determinism owns safety and reliability.** Authentication, profile isolation, timeouts, failover, and PII exclusion never depend on the LLM "remembering" a system-prompt rule.
2. **One brain, multiple doors.** Surfaces (Push-to-Talk PWA, Telegram, desktop, future wearables) are thin adapters over one unified Hermes runtime; they differ only in transport and response-length budget (short spoken answer vs. rich persistent thread card).
3. **Models become swappable commodities.** Because Layer 1 logs clean, replay-verified trajectories (excluding turns flagged `private/pii`), you are never married to one cloud model or API vendor.

---

## 3. Honest Status Ledger: What Is Live vs. Being Built

| Component | Status | Reference Build Reality / Target |
|---|---|---|
| **Private Hub (Dark Mode)** | **`[LIVE]`** | Hetzner CX23 (2 vCPU, 4 GB RAM, €5.49 / ~$6.49/mo), ~2.85 GB free RAM after retiring PSTN/LiveKit/Caddy. Zero public UFW ports; SSH tailnet-only. |
| **Push-to-Talk PWA Surface** | **`[LIVE]`** | Tailnet-only HTTPS PWA via `tailscale serve` (never Funnel), `Tailscale-User-Login` auth with duplicate-header spoof rejection, walking/desk contexts. Current p50 release→first-audio: **3.7 s**. |
| **Telegram Secondary Surface** | **`[LIVE]`** | Served by VPS `hermes-gateway` with per-user isolated profiles and scoped tool plugins. |
| **Verified Tool Layer (`verify_fact` + 9 tools)** | **`[LIVE]`** | Typed argument validation, per-tool timeouts, fail-closed contracts, distinct verification reason codes. Stress suite (n=34): content 1.0000, full 0.9926; adversarial false-verify rate reduced to 0/15. |
| **Construct-Identified Eval Harness** | **`[LIVE]`** | 47 golden turns + partial-identification bounds (`CONSTRUCTS.md`) + live self-test; total v1.0 release eval spend: **$0.89**. |
| **Unified Hermes Runtime (Retiring Split-Brain)** | **`[IN PROGRESS]`** | December sprint: collapse legacy `agent/loop.py` + separate Telegram gateway onto one unified Hermes-backed runtime, cut PTT p50 from **3.7 s → ≤ 2.0 s**, seamless bilingual EN/ES, rich PWA thread cards, cross-surface PTT↔Telegram handoff. |
| **Layer-1 Outer FSM & Trajectory Logger** | **`[IN PROGRESS]`** | Explicit turn state machine, 6s/12s watchdogs, privacy-flagged immutable JSONL event/trajectory schema. |
| **Pinned ZDR Brain Upgrade (`DeepSeek V4.1-Flash`)** | **`[IN PROGRESS]`** | Replacing incumbent `Gemma 4 31B` with `deepseek/deepseek-v4.1-flash-20261017` (`reasoning.effort=low`) under explicit `provider.only` ZDR allowlist. |
| **Layer-3B Local Doc & Embedding Pipelines** | **`[PLANNED]`** | Jan–Feb 2027: 100% local `OCRia-nano-1` (CPU ~426 ms/page) + `EmbeddingGemma-2` + SQLite FTS5/vec for zero-token document indexing. |
| **Lightweight Pulse Observability** | **`[PLANNED]`** | Jan–Feb 2027: glanceable tailnet-only pulse UI (uptime, latency, tool ok-rate, spend cap) replacing heavy legacy dashboard code. |
| **Layer-2 System-One Gates & Group PTT** | **`[PLANNED]`** | Feb–Mar 2027: lightweight local classifier gates (`G1`–`G4`), opt-in shared group room with wake/addressed escalation. |
| **Cloud-to-Local Distillation (`Inkling 2 Mini`)** | **`[PLANNED]`** | Feb–Mar 2027: fine-tune `Inkling 2 Mini` (26.4B MoE, 3.4B active, Apache 2.0) via Unsloth/Tinker once 500–2,000 clean Layer-1 trajectories accumulate. |

---

## 4. Security & Privacy Architecture

A private network is not magic; it only removes *unauthenticated strangers reaching open ports*. Loro treats security as a four-rung stack:

```
  1. Identity Root      (GitHub/IdP login with Passkey / hardware 2FA + Tailnet Lock)
         │
  2. Mesh & ACLs        (WireGuard via Tailscale; default-deny ACLs; node-sharing for family)
         │
  3. Service Auth       (Tailscale-User-Login verified at proxy + spoof-header rejection)
         │
  4. Data & Egress      (Per-user SQLite/Hermes profiles; explicit ZDR provider allowlist)
```

**Concrete hardening rules:**
1. **Zero public ports:** Public web reverse proxies, PSTN/SIP ports, and public SSH are retired. Everything (PTT PWA, observability UI, SSH) binds `127.0.0.1` and is exposed only via `tailscale serve` (never `tailscale funnel`).
2. **Identity-header spoof check:** Any service trusting `Tailscale-User-Login` must reject requests with missing or duplicate identity headers, and must be tested end-to-end against forged client headers.
3. **Node-sharing for non-technical members:** Family or friends join via Tailscale node-sharing (or a locked-down `tag:member` ACL) reaching **only** the hub's HTTPS PTT port — never SSH, never the owner's laptop, never other members' profiles.
4. **Never trust bare `zdr: true`:** After documented canary leaks among nominally ZDR endpoints, cloud calls must combine `zdr: true` with an explicit `provider.only` allowlist and `allow_fallbacks: false` (fail closed rather than silently routing to a logging provider).
5. **Opt-in consent boundary:** Per-user profiles cannot read each other. Shared group contexts read only an explicit `group_shared` bucket, never private 1:1 memory.

---

## 5. Topology & Economics (Hub + Optional Zero-Secret Compute Spoke)

The default production topology is **Scenario D (Thin Hub + Thin Clients)** — no fragile 24/7 home server required:

- **Hub (`loro-hub`):** Hetzner EU CX23 (2 vCPU, 4 GB RAM, €5.49 / ~$6.49/mo) with ~2.85 GB free RAM. Upgrade path when local CPU models grow: Hetzner ARM **CAX21** (4 vCPU, 8 GB RAM, €10.49 / ~$12/mo) — still inside the $15/mo cap.
- **Clients:** Any phone/laptop on Tailscale using the PTT PWA (installed via Add-to-Home-Screen; zero App Store / PushKit friction, zero maintenance for non-technical users) plus Telegram for async text/notifications.
- **Burst GPU Lane (Optional):** Serverless per-second GPU (e.g., Modal L4 at ~$0.00022/s, scale-to-zero) for private GPU bursts (batch evals, heavy VLM/STT, or local-model testing) without paying $200+/mo for idle 24/7 GPU rental.
- **Home Compute Spoke (Optional Extension):** If a builder *does* have a home GPU or desktop box, it joins Tailscale as `tag:compute` using a **zero-secret contract**:
  - Stores **zero** API keys and **zero** user `memory.db` files.
  - Accepts inference requests strictly from the hub's Tailscale IP.
  - Hub watchdogs fail over to hub/cloud in **≤ 1.5 s** if the home machine sleeps or loses power.

### Measured Reference Budget

| Line Item | Cost (USD/mo) | Notes |
|---|---|---|
| Hetzner CX23 VPS (4 GB) | ~$6.49 | Always-on hub (CAX21 8 GB upgrade = ~$12.00) |
| Open-weight ZDR Brain (OpenRouter) | ~$2.00–$4.70 | Measured $4.70/mo on Gemma 4 31B; DeepSeek V4.1-Flash ($0.18/$0.72 per 1M) is cheaper |
| Speech (Deepgram Nova-3 / Aura-2) | ~$1.00–$2.00 | Active usage (~$0.0043/min STT, $0.030/1k chars TTS); zero when replaced by local TTS |
| Tailscale (Personal) | $0.00 | Free up to 6 users; node-sharing consumes 0 seats |
| **Total Running Cost** | **~$10–$13/mo** | Comfortably below the **$15/mo** household cap (PSTN/Twilio retired) |

---

## 6. Seven Tailnet Interaction Modes

Designing for these seven modes up front keeps the unified Hermes core general without overbuilding any single UI:

| Mode | Privacy & Scope | Trigger / Layer-2 Gate |
|---|---|---|
| **1. Private 1:1 Voice (PTT)** | Per-user isolated profile & memory; zero cross-talk | Direct PTT turn; `G2` forces local-only when PII-flagged |
| **2. Shared Group Room** | Explicit `group_shared` bucket only (never reads 1:1 memory) | Wake-word or explicit `@mention` in shared room |
| **3. Group PTT → Thread Escalation** | Ephemeral RAM-only context buffer (opt-in only); addressed turns create persistent thread cards | `G1` (`is_addressed`) + rolling last-N transcript buffer |
| **4. Cross-Surface Handoff** | Same user: <35-word spoken reply on phone/glasses; full markdown/links dropped in PWA thread or Telegram | Output length & active-surface policy in Layer-1 FSM |
| **5. Mediated Human Relay** | "Send [member] this link/summary" crosses profiles cleanly without exposing private memory | Mandatory explicit user confirmation gate in Layer 1 |
| **6. Scoped Async Watchers** | Per-user bounded cron jobs (price alerts, research queues) | Deterministic scheduler / Redis queue |
| **7. Headless Document Drop** | Receipt/PDF/photo dropped into tailnet endpoint → 100% local OCR + embedding index (0 cloud tokens) | Folder/webhook ingress → Layer 3B directly |

---

## 7. Learning-Loop Decoupling & The Cloud-to-Local Distillation Flywheel

Running autonomous training-data collection alongside Hermes's persistent memory and self-authored skills creates three nested loops operating at different timescales. If they are not explicitly decoupled, volatile facts or noisy self-edits poison model weights:

| Learning Loop | Timescale | What It Owns | Decoupling Guardrail |
|---|---|---|---|
| **1. Fast: Memory & RAG** (`USER.md`, SQLite, embeddings) | Seconds → Days | Mutable state (trips, prices, receipts, preferences) | Never distill mutable facts into weights. Train local models to faithfully follow injected RAG/memory context. |
| **2. Medium: Skills** (`SKILL.md`) | Days → Weeks | Human-readable workflows & formatting | Version-stamp every trace (`skills_hash`, `prompt_ver`). Keep autonomous skill edits review-gated / disabled on non-owner and group profiles. |
| **3. Slow: Weight Distillation** (`Inkling 2 Mini`) | Weeks → Months | Stable reflexes: tool schemas, spoken brevity (<35 words), EN/ES switching, honest refusals | Export only `export_allowed=true` & verifier-passing traces; promote weights only after a ≥ 95% shadow-mode parity gate. |

**Honest autonomy count:** zero autonomous self-improvement loops, and one autonomous data-collection loop. No weight or behavioral policy changes without a human-reviewed export and a shadow-mode parity gate.

**System-One confidence bands (regex first):** Always benchmark Layer-2 gates against a one-line regex first. Where lightweight classifiers (`Vela-2.0-0.3B` / `LFM3 Decision`, 25–100 ms single forward pass) outperform regex:
- **$p \ge 0.85$:** act automatically (e.g., hard-lock PII off Cloud ZDR).
- **$0.35 < p < 0.85$:** fail closed safely (block Cloud ZDR, set `export_allowed=false`).
- **$p \le 0.35$:** pass through or ignore (e.g., unaddressed group speech stays in ephemeral RAM buffer).

### Six-Stage Telemetry-to-Distillation Pipeline

1. **Run a strong, cheap ZDR open-weight teacher** (`DeepSeek V4.1-Flash`, low reasoning effort, strict provider allowlist) in daily use.
2. **Capture verified trajectories in Layer 1:** Every turn appends an immutable base record to `turns.jsonl` (`{turn_id, ts, user_hash, mode, model_slug, provider, skills_hash, prompt_ver, p_pii, export_allowed, tool_calls, verifier_status, latency_ms}`); delayed behavioral or review signals append to `feedback.jsonl`.
3. **Fail-closed privacy filter:** Whenever Gate `G2` scores $p_{\text{pii}} > 0.35$ (on input *or* tool output), Layer 1 sets `export_allowed=false` at write time; clean exports strip/pseudonymize user IDs before leaving the curation desk.
4. **Zero-fatigue feedback signals:** Objective Layer-3B verifier exit codes + implicit behavioral cues (immediate retry/cancel within 20 s) + optional weekly 5-minute review of ~15 uncertain turns.
5. **SFT + verifiable-reward RL:** Once 500–2,000 clean trajectories accumulate, run SFT (for form/schemas/brevity) and verifiable-reward RL (GRPO / Tinker RL where Layer 3B supplies a deterministic grader) on an Apache-2.0 sparse looped MoE (**Inkling 2 Mini**, 26.4B total / 3.4B active, fits Unsloth QLoRA in ~21–22 GB VRAM).
6. **Shadow-mode promotion:** Run distilled weights silently beside the cloud teacher on 100 live non-PII turns per task class; promote only once parity reaches **≥ 95%**.

---

## 8. What We Measured and Rejected (Hard-Won Negative Results)

Half the value of a blueprint is knowing which dead ends to skip:

1. **Twilio PSTN + LiveKit SIP retired:** Calling a phone number was the highest ops-complexity, highest attack-surface piece (forced public SIP/RTP ports and Caddy exposure) and the lowest daily utility compared to a tailnet PTT PWA.
2. **Local CPU STT rejected (C5 bake-off):** On real noisy household clips, `faster-whisper base.en` scored **0.194 WER** vs Deepgram Nova-3's **0.064 WER** (bad on tickers and proper nouns). Keep cloud STT or GPU Parakeet v3; don't force CPU Whisper.
3. **Buffered local TTS latency trap (C5):** Local CPU TTS (`Phonon 31M`) works cleanly for English, but buffering a full WAV before streaming moved time-to-first-audio from ~0.10 s to ~1.7 s. Local TTS *must* stream frames.
4. **Premature prompt optimization rejected (C7 GEPA):** Running automated prompt optimization against a baseline already scoring **0.98** on the golden set spent $0.34 and produced zero measurable lift — the eval ceiling, not the prompt, was saturated. Always verify metric resolution before optimizing.
5. **Split-brain surfaces don't scale:** Running a custom Python voice loop (`agent/loop.py`) alongside a separate Hermes Telegram gateway caused immediate drift in persona, language, memory, and tools. Unify behind one Hermes runtime early.
6. **Health endpoints bind `0.0.0.0` by default:** Multiple voice/agent frameworks silently bind all interfaces. Always verify loopback binding (`127.0.0.1`) with `ss -tuln`, never rely on firewall rules alone.

---

## 9. Hermes Plugin & Contribution Seams (Open Core)

The unified v2 architecture is deliberately factored into **five modular seams** so components can be built, tested, and published as standalone **Hermes plugins / skills / MCP tools** rather than a monolithic fork:

| # | Seam / Proposed Plugin | Responsibility | Clean Contract / Interface | Status |
|---|---|---|---|---|
| **S1** | **`hermes-ptt-surface`** (Surface Plugin + PWA) | Tailnet-authenticated Push-to-Talk PWA + loopback bridge into Hermes per-user profiles; streaming audio out + rich markdown thread cards. | `POST /api/turn` (audio/text + `Tailscale-User-Login` + surface context `walking\|desk`) → streamed audio + structured thread card JSON. | Refactoring in Dec sprint |
| **S2** | **`hermes-outer-fsm`** (Deterministic Shell & Provenance Log) | Explicit turn FSM, hard timeouts, permission/confirmation gates (`ask-before-cross-profile` / high-risk actions), and privacy-flagged immutable JSONL trajectory logging. | Middleware / hook around Hermes turns emitting validated JSONL records with PII redaction + replay verification. | Spec'd; building Dec–Jan |
| **S3** | **`hermes-verify-grounding`** (Epistemic Verification Tool/Skill) | Reason-coded factual verification (`verified`, `single_source`, `no_source`, `not_in_sources`, `backend_down`) with claim-level (not entity-level) sentence grounding and adversarial test suite. | Deterministic tool contract + offline adversarial unit suite (0/15 false verifies on reference tests). | Live in private repo; ready to extract |
| **S4** | **`hermes-local-docdrop`** (Layer-3B Local Pipeline Plugin) | Zero-cloud-token local ingestion: image/PDF → `OCRia-nano-1` → `EmbeddingGemma-2` → per-user SQLite FTS5/vec store callable by Hermes tools. | Local HTTP/MCP ingest endpoint + read-only semantic/FTS query tool scoped to user profile. | Planned Jan–Feb |
| **S5** | **`hermes-compute-spoke`** (Zero-Secret Spoke Adapter) | Health-checked inference router from a thin VPS hub to an optional home GPU/CPU node (or Modal serverless GPU) over Tailscale with **≤ 1.5 s** automatic failover. | OpenAI-compatible / speech proxy interface + `/healthz` watchdog; strict zero-secret guarantee on spoke. | Bootstrap script exists; router planned |

*A sixth seam — **`hermes-pulse`** (glanceable tailnet observability widget: health, latency percentiles, tool ok-rate, monthly spend guard) — is explicitly parked for Sprint 2 (Jan–Feb 2027) so core unification stays focused.*

---

## 10. Roadmap & Two-Edition Handoff

This blueprint is **Edition 1 (Architecture & Seams)** — published before the December code refactor so collaborators can critique the mental model and spot plugin synergies *before* interfaces freeze.

- **Sprint 0 (Early Dec 2026):** Refresh public `loro-starter` docs (this Blueprint + updated Dark-Mode `ADOPTION_GUIDE.md` + non-technical Member Guide); run graph-backed dead-code audit of retired PSTN/LiveKit paths.
- **Sprint 1 (Dec 2026 — Unification Cleanup):** Retire split-brain runtime onto unified Hermes profiles, hit `≤ 2.0 s` p50 PTT latency with bilingual EN/ES + rich thread UI, Telegram parity/handoff, non-technical household member onboarding, independent verification. **→ Triggers Blueprint Edition 2 + first clean core/plugin code release.**
- **Sprint 2 (Jan 15 – Feb 15, 2027 — Build in Public, Wave 1):** Layer-1 FSM + trajectory log, Layer-3B local document/embedding pipeline, lightweight Pulse observability.
- **Sprint 3 (Feb 15 – Mar 15, 2027 — Build in Public, Wave 2):** Layer-2 System-One gates, opt-in group PTT room, `Inkling 2 Mini` distillation test on collected trajectories, public Hermes plugin packaging.
