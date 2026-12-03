# Tailscale Notes (Dark-Mode Hub Reference)

No auth keys, node keys, or real tailnet addresses are stored here.

- **Hostname:** `loro-hub` (tailnet IPv4 `100.x.y.z`, assigned on join).
- **Zero public ports:** Once Tailscale is active and verified, lock UFW to `tailscale0` only and move SSH exclusively to the Tailscale IPv4 address (keep your VPS provider console as break-glass).
- **Serving private web surfaces:** Expose loopback services over HTTPS to your tailnet only via `tailscale serve` (never `tailscale funnel`):
  - Push-to-Talk PWA: `sudo tailscale serve --bg --https=443 http://127.0.0.1:8095`
  - Private pulse/observability (optional): `sudo tailscale serve --bg --https=8443 http://127.0.0.1:8090`
- **Hardening:**
  1. Enable passkey or hardware 2FA on the identity provider backing your tailnet.
  2. Enable **Tailnet Lock** in person so no new node can join without a trusted device signature.
  3. Onboard non-technical household members via **node-sharing** (or a locked `tag:member` ACL) allowing access *only* to the hub's HTTPS ports — never SSH and never other members' personal devices.
- **Rebuild:** `curl -fsSL https://tailscale.com/install.sh | sh`, then `sudo tailscale up --hostname=loro-hub` and approve interactively in the admin console.
