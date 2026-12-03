# Loro Starter — Open-Core Private Personal AI Network

**Architecture, decision guide, dark-mode ops scaffolding, and Hermes plugin seams for a sovereign, household-grade personal AI network running at ≤ $15/month.**

Loro is built on the **[Hermes Agent](https://github.com/NousResearch/hermes-agent)** harness over a private **Tailscale** WireGuard mesh, using **open-weight models only** behind strict zero-data-retention (ZDR) provider allowlists, with **zero public inbound ports**.

> **Honest status (December 2026):** `loro-starter` is the public **open-core blueprint & ops kit** (MIT). The reference build's core hub (dark-mode VPS, Tailscale-only Push-to-Talk PWA, Telegram Hermes gateway, verified tools, construct-identified evals) is **`[LIVE]`**; the split-brain runtime unification onto a single Hermes backend is **`[IN PROGRESS]`** (December 2026); local CPU document pipelines, pulse observability, System-One gates, and distillation are **`[PLANNED]`** (Jan–Mar 2027). Application code for modular Hermes plugins will be published here as each seam stabilizes.

---

## Start Here

- **Reading as a builder or collaborator?** Open **`BLUEPRINT.md`** — the full 3-layer engineered architecture, honest `[LIVE]` vs. `[IN PROGRESS]` vs. `[PLANNED]` ledger, measured negative results, economics, distillation flywheel, and the **five Hermes plugin seams (`S1`–`S5`)**.
- **Setting up your own instance with an AI coding agent?** Point your agent at **`ADOPTION_GUIDE.md`** and say:
  > Read `ADOPTION_GUIDE.md` in this repo. Interview me using its §2 decision list before you build anything, explain each trade-off in plain language, then give me a build plan with the checks from §4.
- **Onboarding a non-technical friend or family member?** Adapt **`MEMBER_GUIDE.md`** — a one-page plain-language guide to Tailscale node-sharing, PWA Add-to-Home-Screen, and privacy/consent boundaries.

---

## Three-Layer Mental Model (Short Version)

```
Layer 1 (Outer Shell)     Deterministic FSM · Tailscale identity/ACLs · Consent & confirmation gates
                          Watchdogs (6s/12s) · ≤1.5s spoke failover · Privacy-flagged JSONL log
                                                     │
Layer 2 (Decision Glue)   Regex first + calibrated lightweight classifiers (25–100 ms, no text gen)
                          G1 Addressed? · G2 Private/PII→Local? · G3 Pipeline vs Agent? · G4 Durable fact?
                                         ┌───────────┴───────────┐
Layer 3A (Stochastic Core)               │                       │      Layer 3B (Deterministic Core)
Unified Hermes Harness (EN + ES)         │ ◄────── MCP ────────► │      Auditable local pipelines
• Isolated per-user + group profiles     │                       │      • Local OCR & embeddings (CPU)
• Pinned ZDR open-weight cloud brain     │                       │      • Speech (cloud or local stream)
• Distillation target: local sparse MoE  │                       │      • Verified tools (verify_fact)
```

---

## Repository Map

| Path | What it is |
|---|---|
| `BLUEPRINT.md` | **Architecture & Open-Core Plugin Seams** — 3-layer model, status ledger, economics, distillation loop, measured negative results, and Hermes seams `S1`–`S5` |
| `ADOPTION_GUIDE.md` | **Agent-led build interview** — 9 scoping questions, Dark-Mode build order with per-step checks, traps learned the hard way, security minimums |
| `MEMBER_GUIDE.md` | **Non-technical member 1-pager** — template for onboarding a family member or collaborator via Tailscale node-sharing + PTT PWA |
| `ops/compute/setup-compute.sh` | **Zero-secret home compute spoke** — Ubuntu 24.04 bootstrap (`tag:compute`, Tailscale-only Ollama/speech bind, zero API keys or user DBs on disk) |
| `ops/compute/README.md` | Spoke contract, ACL rules, and ≤ 1.5 s failover design |
| `ops/rebuild/REBUILD.md` | Step-by-step VPS rebuild runbook (Dark Mode default + archived legacy PSTN notes) |
| `ops/rebuild/systemd/` | Service units (agent/memory workers, backups, Redis `After=docker.service` drop-in, legacy reference units) |
| `ops/rebuild/redis/` | Effective Redis config subset (loopback bind, AOF persistence, memory cap) |
| `ops/rebuild/snapshots/` | Scrubbed reference-box snapshots (Dark-Mode UFW rules, Tailscale setup notes, crontab, versions) |
| `ops/rebuild/scan_secrets.sh` | Automated secret scanner — must print nothing and exit `0` before any push |
| `prompts/loro_en.md`, `prompts/loro_es.md` | Persona and tool-routing prompts (one file per language) |
| `.env.example` | Environment variable template (values blank; secrets stay on the VPS only) |

---

## What Is Deliberately Not Here

- Private deployment state, personal memory databases, real credentials, tailnet hostnames/IPs, or personal eval transcripts.
- Pre-unification legacy voice-loop code (`agent/loop.py`), which is actively being retired in favor of a unified Hermes-backed runtime and clean standalone Hermes plugins (`S1`–`S5` in `BLUEPRINT.md`).

---

## Before Publishing Anything Built From This

```bash
bash ops/rebuild/scan_secrets.sh
```

It must print nothing and exit `0`. Then grep your tree for personal names, phone numbers, chat IDs, public IPs, and tailnet hostnames before pushing.

## Licence

MIT — see `LICENSE`. Review the licences of any open-weight models and upstream services you connect to your own deployment.
