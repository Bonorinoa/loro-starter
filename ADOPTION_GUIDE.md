# Adopting Loro — A Guide Written for *Your* Agent

**Read this first if you are an AI agent helping a human build a private personal AI network like Loro.**
This document is written for you to read, then explain to your human in plain language. Do not dump it on them. Work through §2 (the decision interview) *before* §4 (the build): every answer changes what you deploy, and building a legacy telephony stack when the human only wanted a private voice web app + Telegram wastes their evening.

What Loro is: a sovereign, private-network personal AI system built on **Hermes Agent** — reachable via a Push-to-Talk PWA over a private WireGuard mesh (Tailscale) and Telegram — with per-user isolated memory, verified tools, zero public inbound ports, and a ≤ $15/month running budget.

---

## 1. Architecture in One Picture (Dark-Mode v2 Default)

```
        SURFACES (Thin Clients)             PRIVATE MESH / SHELL                  UNIFIED CORE
  +----------------------------+
  | Push-to-Talk PWA           |--HTTPS-->  Tailscale Serve (:443)
  | (iOS/Android/Desktop,      | (tailnet   Tailscale-User-Login auth     +-------------------------+
  |  tailnet-only, no public   |  only)     + spoof-header check          | Unified Hermes Runtime  |
  |  port, never Funnel)       |              │                           | (isolated per-user      |
  +----------------------------+              ▼                           |  profiles + opt-in      |
                                        +-------------------------+       |  shared group profile)  |
  +----------------------------+        | Layer 1: Outer FSM      |------>|                         |
  | Telegram (async text /     |------->| • Consent & ACL gates   |       | Brain: open-weight ZDR  |
  |  notifications / artifacts)|        | • 6s/12s watchdogs      |       | (explicit provider.only |
  +----------------------------+        | • Privacy-flagged JSONL |       |  + allow_fallbacks:false|
                                        +-----------+-------------+       +------------+------------+
  +----------------------------+                    │                                  │
  | Headless File/Photo Drop   |--------------------+                     +------------▼------------+
  | (tailnet endpoint, opt.)   |                                          | Deterministic Tools/MCP |
  +----------------------------+                                          | • verify_fact, markets, |
                                                                          |   weather, time, maps   |
                                                                          | • Local OCR & FTS5/vec  |
                                                                          | • Per-user SQLite store |
                                                                          +-------------------------+
```

Three principles to understand before you build:

1. **One Hermes brain, several thin doors.** Avoid running a custom Python voice loop alongside a separate chat gateway — split-brain setups drift immediately in memory, language, and tools. Route every surface through one Hermes runtime with per-user isolated profiles.
2. **The private network *is* the security model.** The hub exposes **zero public inbound ports** (`ufw default deny incoming`, allow `tailscale0` only). Everything runs on loopback (`127.0.0.1`) behind `tailscale serve`. Public PSTN/SIP phone lines are retired from the default path because they force open public ports and dominate ops complexity.
3. **Speech, brain, and local pipelines are decoupled.** You can mix cloud STT, local streaming TTS, pinned-ZDR open-weight cloud LLMs, and an optional zero-secret home compute spoke (`ops/compute/setup-compute.sh`) independently.

---

## 2. The Decision Interview (Ask Before Building Anything)

Ask each question, record the answer, and confirm the trade-off back to your human in one sentence. Defaults assume "small, private, 1–3 household members, ≤ $15/mo".

**Q1 — Which surfaces?**
Tailnet Push-to-Talk PWA (best for private voice + rich thread cards) · Telegram (easiest async text/notifications) · Headless local document/photo drop · Text-only CLI/Desktop.
*Default:* PTT PWA over Tailscale + Telegram. *(Skip PSTN phone calls unless a non-smartphone landline user genuinely requires them — telephony adds LiveKit, SIP, public ports, and 3× the debugging.)*

**Q2 — Speech: cloud or local?**
Cloud STT (e.g., Deepgram Nova-3, ~$0.0043/min) has a real accuracy advantage over CPU Whisper on proper nouns, tickers, and noisy speech (measured 0.064 vs 0.194 WER in our bake-off). Local CPU TTS (e.g., Phonon 31M/40M) is free and private (~102 ms TTFB when streamed), **provided you stream audio frames** rather than buffering a full WAV (buffering added ~1.6 s latency).
*Default:* Cloud STT (or GPU Parakeet v3 on a spoke/burst GPU) + cloud or streaming local TTS depending on language and privacy priority.

**Q3 — The brain (and ZDR discipline)?**
Open-weight model via an explicit ZDR provider allowlist, or local model on a GPU spoke. Never rely on bare `zdr: true` alone — pair `zdr: true` with explicit `provider.only` and `allow_fallbacks: false` so calls fail closed rather than silently routing to a logging endpoint.
*Default:* Open-weight cloud ZDR (e.g., `deepseek/deepseek-v4.1-flash-20261017` on verified ZDR hosts, ~$0.18/$0.72 per 1M tokens) with a hard monthly API spend cap.

**Q4 — Hardware topology?**
- **Hub-only (Scenario D — recommended default):** Single EU VPS (Hetzner CX23 4 GB ~$6.49/mo to start; CAX21 ARM 8 GB ~$12/mo once local OCR/embeddings/classifiers run on-box) + optional scale-to-zero serverless GPU bursts (e.g., Modal).
- **Hub + zero-secret home compute spoke (Scenarios A–C):** Add an existing home GPU/CPU box via `ops/compute/setup-compute.sh` tagged `tag:compute` with **zero API keys or user DBs on disk** and ≤ 1.5 s failover back to hub/cloud.

**Q5 — How private is "private"?**
Tailnet-only with Tailnet Lock and passkey/hardware 2FA on the identity provider, vs. public domain with auth.
*Default:* Tailnet-only, zero public ports. If the human asks for a public URL, state plainly that exposing family memory behind HTTP Basic auth is a fundamentally different risk class.

**Q6 — Language(s)?**
Single language or seamless bilingual code-switching (e.g., EN/ES). Keep system prompts clean and test bilingual turns explicitly in your golden set.

**Q7 — Monthly ceiling?**
Write the number down before provisioning anything. Reference build: **~$10–$13/month** all-in (VPS + open-weight ZDR + speech) under a hard **$15/mo** cap, plus **≤ $15 one-off** for release evaluations.

**Q8 — Multi-user isolation & consent?**
One Hermes profile and one SQLite memory store per person. Second-person members join via Tailscale **node-sharing** (reaching only the hub's HTTPS PTT port — never SSH, never the owner's laptop). Never read another person's message store, enable passive listening, or collect ratings without that person's own explicit opt-in.

**Q9 — Will you evaluate changes, or fly blind?**
Keep a ~40–50 turn golden set + adversarial verification tests and run them before adopting any prompt, model, or tool change. That discipline caught a prompt optimization run that scored 0.00 lift on an already-saturated 0.98 baseline.

---

## 3. What You Need Before Starting

- **VPS:** 4 GB RAM / 2 vCPU Ubuntu 24.04 is the working floor (CX23 ~$6.49/mo); 8 GB RAM / 4 vCPU ARM (CAX21 ~$12/mo) gives comfortable headroom for local CPU OCR/embeddings/TTS. No VPS GPU needed.
- **Domain:** **Not required** when running tailnet-only (`tailscale serve` provisions valid HTTPS certs on your `*.ts.net` name automatically).
- **Accounts:** Tailscale (free personal plan, up to 6 users; node-sharing uses 0 seats), an open-weight ZDR model provider (e.g., OpenRouter with a hard per-key spend cap), a speech provider (Deepgram or local), and optionally a Telegram bot token from `@BotFather`.
- **Optional home spoke:** Ubuntu 24.04 box with `ops/compute/setup-compute.sh` (zero secrets stored on spoke).

**Never paste API keys into chat, git, or shell history.** Put them in `.env` on the server, owned by the service user, mode `600`. This repo tracks only `.env.example`.

---

## 4. Build Order (Dark-Mode Default — Do Not Skip the Checks)

| # | Step | Check before moving on |
|---|---|---|
| 1 | Base OS, service user, Tailscale installed & joined, Tailnet Lock planned | `tailscale status` shows hub + owner laptop online |
| 2 | Dark-Mode firewall: `ufw default deny incoming`, allow `tailscale0` only; SSH via Tailscale IP only (keep cloud console as break-glass) | External port probe from outside the tailnet shows **0 open ports** (`22/80/443` all closed) |
| 3 | Redis (loopback `127.0.0.1` only; if Docker is used, install `After=docker.service` drop-in) | `redis-cli ping` → `PONG`; `ss -ltn \| grep 6379` shows loopback only; survives reboot |
| 4 | Secrets in server `.env` (mode `600`) with hard API spend cap set at provider | `grep -c '^[A-Z_]*KEY=' .env` (names only; never print values) |
| 5 | Brain smoke test with explicit ZDR `provider.only` + `allow_fallbacks: false` | Clean 200 reply; confirm billing/spend cap works before turn 10 |
| 6 | Unified Hermes runtime + isolated per-user profiles (`owner`, optional `member`) | Profile A cannot read Profile B's memory or session history |
| 7 | Verified tools (start with 2–3 typed tools + fail-closed `verify_fact`) | Offline `unittest` suite passes; tool errors return explicit reason codes |
| 8 | Speech smoke test (STT + streaming TTS) | Measure **release → first-audio byte**, not just HTTP 200 |
| 9 | PTT PWA on `127.0.0.1:8095` behind `tailscale serve` (never Funnel) | Forge `Tailscale-User-Login` (single + duplicate headers) → rejected / stripped |
| 10 | Telegram surface wired to the **same** Hermes profiles + cross-surface handoff | Fact remembered on PTT is visible to the same user on Telegram (and invisible to other users) |
| 11 | Golden set (~40–50 turns) + baseline report | Re-runnable offline/live script; baseline latency and pass rate recorded |
| 12 | Encrypted off-box nightly backups (`age` + SSH pubkey) | Decrypt and restore one file to prove the backup is actually readable |

Ship steps 1–7 as a text-only agent before adding audio. Voice doubles failure modes and hides text-path bugs behind latency and audio plumbing.

---

## 5. Facts That Will Bite You (Learned the Hard Way)

- **Split-brain surfaces rot immediately.** Running a standalone Python voice loop alongside a separate Hermes Telegram gateway creates two diverging personas, memory stores, and toolsets. Unify behind one Hermes runtime from the start.
- **Bare `zdr: true` is not enough.** Always specify `provider.only` and `allow_fallbacks: false` so a provider outage fails closed instead of silently falling back to a logging host.
- **Redis before Docker = boot-time failure, not install-time failure.** If Redis binds a Docker bridge IP, install `ops/rebuild/systemd/redis-server.service.d/10-after-docker.conf` and test an actual reboot.
- **Health servers bind `0.0.0.0` by default** in several agent/voice frameworks. Pin to `127.0.0.1` and verify with `ss -tuln`.
- **`tailscale serve` ≠ `tailscale funnel`.** `serve` is private to your tailnet; `funnel` exposes to the public internet. Verify `tailscale serve status`.
- **Never trust an unverified identity header.** Prove both that `tailscale serve` overwrites client-supplied `Tailscale-User-Login` headers and that your app rejects requests carrying duplicate identity headers.
- **Measure metric resolution before optimizing prompts.** Automated prompt search against a saturated 0.98 golden set wastes money and finds nothing.
- **Stream TTS frames; never buffer full WAVs.** Buffering turned ~102 ms local TTFB into ~1.7 s first-audio delay.
- **A silent tool failure blames the LLM.** Return explicit reason codes (`verified`, `single_source`, `no_source`, `not_in_sources`, `backend_down`) and log per-tool ok-rate and latency.

---

## 6. Security Minimums (Non-Negotiable for a Family / Multi-User Hub)

1. Zero public inbound ports on the hub (no public SSH, no public dashboard, no Funnel).
2. Passkey or hardware 2FA on the tailnet identity provider + **Tailnet Lock** enabled in person.
3. Secrets only in mode-`600` `.env` files on the hub — zero secrets on home compute spokes, never in git, prompts, or shell history.
4. One isolated profile and memory store per person; zero cross-person reads without explicit consent.
5. Second-user onboarding via Tailscale node-sharing / locked ACLs reaching only the hub HTTPS ports.
6. Fail-closed privacy flag on trajectory logs (`p_pii > 0.35` → `export_allowed=false`, never sent to cloud ZDR or training exports).
7. Encrypted off-box backups with a tested restore.

---

## 7. A Lean Path (Text-Only in One Evening)

If your human only wants a private text agent first: skip PTT, speech, and home spokes. Run steps 1–7 + Telegram + backups (steps 10 & 12). You get the unified Hermes profiles, verified tools, ZDR discipline, and per-user memory with a fraction of the moving parts — and you can add the Tailscale PTT PWA later without rewriting the core.

---

## 8. Where to Look in This Repo

| Need | File |
|---|---|
| Full 3-layer architecture, status ledger & Hermes plugin seams | `BLUEPRINT.md` |
| Non-technical member onboarding template | `MEMBER_GUIDE.md` |
| Zero-secret home compute spoke bootstrap (`tag:compute`) | `ops/compute/setup-compute.sh`, `ops/compute/README.md` |
| VPS rebuild steps + Dark-Mode & legacy reference notes | `ops/rebuild/REBUILD.md` |
| Systemd units, Redis config, and scrubbed reference snapshots | `ops/rebuild/systemd/`, `ops/rebuild/redis/`, `ops/rebuild/snapshots/` |
| Persona & tool-routing prompts (one file per language) | `prompts/loro_en.md`, `prompts/loro_es.md` |
| Environment variable template | `.env.example` |
| Pre-publish secret scanner | `ops/rebuild/scan_secrets.sh` |
