# Loro v2 — Stateless Home Compute Spoke (`tag:compute`)

Optional zero-secret inference spoke bootstrap for home desktop, laptop, or CPU hardware (Scenarios A–C in `BLUEPRINT.md`).

## Contract
- **Zero secrets on disk:** No model API keys, no speech API keys, no Telegram tokens, no `memory.db`, and no user transcripts live on the spoke.
- **Tailnet-only binding:** UFW drops all non-`tailscale0` inbound traffic. Ollama binds strictly to `OLLAMA_HOST=<tailscale-ip>:11434` (never `0.0.0.0`).
- **Tailscale ACL:** Tag this node `tag:compute`. Allow inbound connections *only* from `tag:hub` (ports `11434`, `8100`) and owner admin SSH (port `22`).
- **Failover:** The hub probes `/api/tags` (or `/health`) with a **≤ 1.5 s** timeout; unplugging or sleeping this machine silently falls back to hub CPU + pinned Cloud ZDR without breaking a turn.

## Quick Run (Ubuntu 24.04 LTS)
```bash
# Preview actions first
bash ops/compute/setup-compute.sh --mode auto --dry-run

# Apply (auto-detects NVIDIA GPU vs CPU)
sudo bash ops/compute/setup-compute.sh --mode auto
```

If running on a laptop, cap battery charging at 80% in BIOS/vendor utilities and keep airflow unobstructed.
