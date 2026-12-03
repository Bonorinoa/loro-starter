# REBUILD — Loro Dark-Mode VPS from Git + Encrypted Backup

Captured from the reference deployment (Ubuntu 24.04 LTS; 2 vCPU / 4 GB RAM CX23 floor, or 4 vCPU / 8 GB RAM ARM CAX21 recommended for local CPU OCR/embeddings/TTS). Secrets are replaced by `${PLACEHOLDER}` tokens; real values live only in your encrypted `age` backup bundle and mode-`600` `.env` files on the VPS.

> **Dark-Mode Default (Nov 2026+):** Public PSTN/LiveKit SIP and public Caddy web endpoints are **retired** from the default build. The hub exposes **zero public inbound ports** — all surfaces (`parrot-ptt`, observability, SSH) are reached exclusively over Tailscale. Legacy LiveKit/SIP/Caddy configs remain in `ops/rebuild/{caddy,livekit}/` strictly as archived reference for builders who explicitly require a PSTN phone line.

---

## What You Need Before Starting

1. A fresh Ubuntu 24.04 VPS with a non-root service user (e.g. `parrot`) and your `ssh-ed25519` owner key first in `~parrot/.ssh/authorized_keys` (if using the `age` SSH-key backup script, the first `ssh-ed25519` line is the backup recipient).
2. Your latest encrypted `parrot-backup-*.tar.gz.age` bundle (if restoring) and your private SSH key (`age -d -i ~/.ssh/<owner-key>`).
3. A Tailscale account with passkey/hardware 2FA enabled on your identity provider, ready to join the hub and enable **Tailnet Lock**.
4. A hard monthly spend cap set on your open-weight ZDR API key before turn 1.

---

## What the Encrypted Backup Bundle Holds

- Top level: `memory.db`, `dot-env` (`/home/parrot/parrot/.env`), `redis-dump.rdb`, `telemetry.jsonl`.
- Hermes profiles: `hermes/` (`~/.hermes`) and any isolated per-member profiles (`~/.hermes/profiles/<member>/`): `config.yaml`, `SOUL.md`, `profile.yaml`, `.env`, `state.db`, `memories/`, `skills/`, `plugins/`, `cron/`.
- Excluded on purpose: caches, logs, venvs, upstream `hermes-agent/` checkout.

---

## Dark-Mode Rebuild Steps (In Order — Do Not Skip Checks)

1. **Base packages.**
   `sudo apt-get update && sudo apt-get install -y redis-server age python3-venv ufw sqlite3 curl git ffmpeg ripgrep`
   *(Install `docker.io` only if you plan to run sandboxed containers or legacy SIP.)*
2. **Join Tailscale first.**
   Follow `snapshots/tailscale.md` (`curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up --hostname=loro-hub`). Approve in the Tailscale console and confirm SSH works over the Tailscale IP (`100.x.y.z`) before closing public port 22.
3. **Lock the firewall to Dark Mode (zero public ports).**
   Apply `snapshots/ufw-status-numbered.txt`:
   ```bash
   sudo ufw default deny incoming
   sudo ufw default allow outgoing
   sudo ufw allow in on tailscale0
   sudo ufw --force enable
   ```
   Keep your VPS provider's web console as the break-glass path. *Check:* from an external machine off the tailnet, probing TCP `{22, 80, 443}` must show **all closed**.
4. **Decrypt and unpack backup (if restoring).**
   `umask 077 && age -d -i ~/.ssh/<owner-key> parrot-backup-<stamp>.tar.gz.age | tar -xz -C /home/parrot/restore`
   Delete `/home/parrot/restore` once copied.
5. **Secrets & environment.**
   Populate `/home/parrot/parrot/.env` from `.env.example` (mode `600`). Never copy secrets back to your laptop or commit them.
6. **Redis (loopback only).**
   Merge `redis/redis.conf.effective-subset` into `/etc/redis/redis.conf` (`bind 127.0.0.1`, `appendonly yes`, `maxmemory 256mb`, `requirepass` from `.env`). If you also bind a Docker bridge IP, install `systemd/redis-server.service.d/10-after-docker.conf` (`After=docker.service`) so Redis survives reboots. *Check:* `redis-cli -a "$REDIS_PASSWORD" --no-auth-warning ping` → `PONG`; `ss -ltn | grep 6379` shows loopback only.
7. **Unified Hermes Agent (user unit, linger on).**
   `sudo loginctl enable-linger parrot`. Install upstream `NousResearch/hermes-agent` into `~/.hermes/hermes-agent` with its own virtualenv. Configure isolated per-user profiles (`~/.hermes/profiles/<user>/`), enable `redact_secrets` and `redact_pii`, disable autonomous `skill_manage` and host shell tools on shared/voice profiles, and pin your ZDR `provider.only` allowlist with `allow_fallbacks: false`. Install `systemd-user/hermes-gateway.service` → `~/.config/systemd/user/` and enable it. *Check:* `systemctl --user is-active hermes-gateway`.
8. **Push-to-Talk PWA + Tailscale Serve (never Funnel).**
   Bind the PTT server strictly to `127.0.0.1:8095` (`MemoryMax=400M`) and expose it over the tailnet only:
   `sudo tailscale serve --bg --https=443 http://127.0.0.1:8095`
   *Check:* `tailscale serve status` shows tailnet-only (no Funnel); a forged `Tailscale-User-Login` header is stripped/rejected.
9. **Backup timer & off-box encrypted pull.**
   Install `systemd/parrot-backup.service` and `systemd/parrot-backup.timer` (09:00 UTC daily, 7 kept). *Check:* run a dry-run and decrypt one test file to prove recoverability.
10. **Optional zero-secret compute spoke.**
    If adding a home GPU/CPU machine, run `ops/compute/setup-compute.sh` on that box and point `COMPUTE_SPOKE_URL` on the hub to its Tailscale IP with a ≤ 1.5 s failover timeout.

---

## Archived Reference: Legacy PSTN / LiveKit / Caddy

The original v1.0 / v2.0.1 build also ran `livekit-server`, a pinned `livekit/sip` Docker container, Twilio Elastic SIP, and public `caddy`. Those configs are preserved in `ops/rebuild/{caddy,livekit,systemd}/` solely for reference. They require opening public ports (`80/443/7881/3478/5060/10000-20000/50000-60000`) and are **disabled by default** in Dark-Mode v2.

---

## Secret Hygiene

Before any commit under `ops/`:
```bash
bash ops/rebuild/scan_secrets.sh
```
It must print nothing and exit `0`.
