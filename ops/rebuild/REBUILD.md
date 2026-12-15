# Rebuild notes for the archived reference deployment

> **This is not an install recipe.** It describes how one private reference deployment was assembled, using configuration files captured from it. Several files those configurations depend on are **not in this repository**, so following these notes will not give you a working assistant. Use them as a checklist of things an operator has to think about.

## What is and is not here

Present as captured examples:

| Path | What it is |
|---|---|
| `systemd/parrot-agent.service`, `.d/limits.conf`, `.d/umask.conf` | Unit for the historical voice agent, with resource limits and umask drop-ins |
| `systemd/parrot-memory-worker.service`, `.d/umask.conf` | Unit for a historical memory worker |
| `systemd/parrot-telegram.service`, `parrot-dashboard.service`, `parrot-backup.service`, `parrot-backup.timer` | Units for the historical Telegram adapter, dashboard, and nightly backup |
| `systemd/parrot-sip-bootstrap.service`, `livekit-server.service`, `caddy/`, `livekit/` | Archived telephony and public web examples; disabled by default (see the last section) |
| `systemd/redis-server.service.d/10-after-docker.conf` | Orders Redis after Docker when Redis also binds the Docker bridge address |
| `systemd-user/hermes-gateway.service` | User unit that runs the upstream Hermes Agent gateway |
| `redis/redis.conf.effective-subset` | Subset of a Redis configuration (loopback plus Docker bridge bind, append-only file, memory cap) |
| `snapshots/` | Firewall rules, Tailscale notes, version listings, a package listing, a crontab note |
| `scan_secrets.sh` | Pattern scanner for `ops/rebuild/` |

**Absent from this repository.** The units above reference these, and none is published here:

- `parrot_agent.py` (voice agent), `memory_worker.py`, `telegram_bot.py`, and `sip_bootstrap.py`. These belong to the historical custom voice loop and adapters, which are intentionally not exported.
- `backup_nightly.sh`, so the backup unit and timer cannot run as shipped, and the backup layout described below is a description, not code.
- The dashboard application (`dashboard/app.py`).
- Any push-to-talk web server. The notes mention one on a loopback port, but no unit or source for it is here.
- The upstream Hermes Agent installation itself, and any Hermes middleware or plugin that would route turns through `agent/egress_proxy.py`, `agent/turn_shell.py`, and `agent/profile_router.py`. The modules in `agent/` are not wired into any unit in this directory.
- The `/usr/local/bin/livekit-server` binary and Docker images used by the telephony examples.

Unit files also contain the historical service-user name and paths of the reference host. Replace them with your own. The units for the voice agent, Telegram adapter, SIP bootstrap, and LiveKit server carry an in-file "archived reference only" header.

## Outline an operator would have to work through

Treat each step as something to research and verify against current upstream documentation. Tailscale, Redis, systemd, UFW, and Hermes behavior may have changed since these files were captured.

1. **Host.** Ubuntu 24.04 LTS was used. Create a non-root service user. Size the machine for what you run; the sizes and prices quoted in earlier drafts of this file were dated estimates and have been removed.
2. **Join Tailscale first.** Install Tailscale from the vendor's documented instructions (review any install script before running it), join with a hostname of your choice, and confirm you can reach the host over its tailnet address before changing the firewall. See `snapshots/tailscale.md`.
3. **Firewall.** `snapshots/ufw-status-numbered.txt` records a policy of denying incoming traffic except on the `tailscale0` interface. Applying it before you have verified tailnet SSH can lock you out; keep the provider's web console as the recovery path. Note what the rule means: every port on the host that has a listener is reachable by every tailnet device that your Tailscale ACLs allow. The firewall does not narrow that to specific ports or users, so bind services to loopback and write ACLs.
4. **Redis (if you use it).** Merge the effective subset into your configuration. It binds loopback and the Docker bridge address, so it is reachable from containers on the host. If you bind the bridge, install the ordering drop-in and test a real reboot. Set a password from your environment file, never from this repository.
5. **Secrets.** Put credentials in a mode-600 environment file owned by the service user, starting from `.env.example` (names only). Never commit values. Set a hard spend cap on every paid API key before the first request.
6. **Hermes Agent.** Install upstream Hermes Agent following its own documentation, and run the gateway unit as a user service with lingering enabled. Configuration option names that earlier drafts listed for redaction, skill editing, and tool restrictions were not re-verified against current upstream and are removed; check upstream. Whether and how to route model traffic through `agent/egress_proxy.py` is an integration you would have to write. See `IMPLEMENTATION.md`.
7. **Serving a web surface over the tailnet.** If you build one, bind it to loopback only and expose it with `tailscale serve`, never `tailscale funnel`. An identity header added by `tailscale serve` is only as trustworthy as your proxying: test with forged and duplicated headers, and make sure the application cannot be reached around the proxy.
8. **Backups.** The reference deployment encrypted nightly backups with `age` to an SSH public key and pulled them off the host. The script is absent. If you build something similar, test a real restore of one file. See the policy note below.
9. **Optional compute node.** See `ops/compute/README.md`, which is also an archived example with no hub-side router.

## What a port check proves

A check that a small set of public TCP ports (for example 22, 80, and 443) is closed from outside the tailnet shows only that those ports did not answer when probed. It does not demonstrate zero attack surface. It does not cover UDP, including the WireGuard transport Tailscale uses; services reachable from the tailnet; the hosting provider's own console; outbound connections; or the software you run. The deployment policy here is that the host exposes no public inbound application ports, with Tailscale as the transport. That is a policy you have to maintain and re-test, not a property the files guarantee.

## Backups, retention, and deletion

A backup bundle in the reference deployment contained application data, environment files, and profile directories. Anyone who can read the host as the service user or as root, or who holds the backup decryption key, can read that data. Before offering this to other people, decide and write down:

- what is backed up, who holds the decryption key, and where the copies live;
- how long backups are kept;
- how a person's data is deleted, including from backups. Deleting a profile folder on the live host does not remove it from existing backups. Whatever your answer is must be stated to members (see `MEMBER_GUIDE.md`).

This repository does not provide a retention or deletion implementation.

## Archived: telephony and public web

The first versions of the reference deployment ran a LiveKit server, a SIP container, a telephony provider, and a public Caddy front end. Those examples remain in `caddy/`, `livekit/`, and the corresponding units for reference only. They require public inbound ports and are not part of the default policy. They are untested here and carry the same missing-file caveats.

## Secret hygiene

Before committing anything under `ops/rebuild/`:

```sh
bash ops/rebuild/scan_secrets.sh
```

It must print nothing and exit 0. It is a pattern scanner. A clean result does not prove the absence of secrets, and it does not scan outside `ops/rebuild/`.
