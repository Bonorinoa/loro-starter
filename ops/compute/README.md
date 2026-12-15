# Optional compute node (archived example)

`setup-compute.sh` is a bootstrap script from the owner's reference deployment for an always-on Ubuntu machine that offers local model inference over Tailscale. It is an archived example. Nothing in this repository calls the node, and no hub-side router for it exists.

## What the script does

Run with `--dry-run` first to see every command. On Ubuntu 24.04 it:

1. Detects an NVIDIA GPU (`nvidia-smi`) or falls back to CPU mode, and prints a hardware summary. The "scenario" text it prints names models it does not install.
2. Installs a few base packages, enables unattended upgrades, and masks sleep, suspend, and hibernate targets.
3. Installs Tailscale with the vendor's install script piped to a shell, then joins the tailnet advertising `tag:compute` with SSH handling disabled. An optional `TAILSCALE_AUTHKEY` environment variable skips the interactive join.
4. Sets UFW to deny incoming and allow only the `tailscale0` interface on TCP 22, 11434, and 8100.
5. Installs Ollama (also by a piped vendor script) and binds it to the node's Tailscale IPv4 address on port 11434 through a systemd drop-in.

## What it does not do

- It does not install or start any speech or OCR service. Port 8100 is opened in the firewall, but nothing listens there.
- It does not download any model. You choose and pull models, and you check each one's licence yourself.
- It does not connect the node to a hub. No code here probes the node's health, routes requests to it, or sets timeouts.
- It does not make the node secret-free. It avoids placing model-provider keys, Telegram tokens, and user databases on the node, but Tailscale itself keeps a node identity key on disk, and a `TAILSCALE_AUTHKEY` you pass is a secret you must handle.

## Network exposure to check yourself

- UFW rules here are per-interface and per-port, not per-source. Any tailnet device that your Tailscale ACLs allow to reach this node can reach ports 22, 11434, and 8100. Tailscale ACLs are what restrict sources, so write them: for example, allow the hub's tag to reach 11434 and your own admin device to reach 22. Review the rules against current Tailscale documentation, because this repository does not verify ACL syntax or behavior.
- The Ollama HTTP API has no authentication of its own here. Anyone permitted by the ACLs can run inference on the node.
- ACLs restrict network reach between tailnet devices. They do not authenticate application users, and they do not limit what a permitted client can do once connected.
- Anyone with root on the node, or administrative control of your tailnet, can see traffic and files on it.

## Failover policy (design requirement; not implemented)

If you build a router that uses this node, the following is a requirement, not behavior this repository provides.

- A health probe should use a short timeout and treat any failure as "node down".
- When the node is down, **private, PII-flagged, or unknown-sensitivity turns must not be sent to a cloud route.** They run on another local path or the turn stops with an error.
- Only turns that the caller has explicitly classified as non-sensitive may use the pinned open-weight ZDR cloud route (`agent/egress_proxy.py`), which itself fails closed.
- Do not describe a failover as "silent" to the user. Record it in the journal, and tell the user when a turn failed instead of being served.

Earlier drafts of this file stated a 1.5 second failover target and silent fallback to cloud. Neither was measured or implemented, and the silent fallback conflicted with the rule above.

## Running it

```sh
# Review every command first
bash ops/compute/setup-compute.sh --mode auto --dry-run

# Apply only after reading the script and deciding you accept its vendor install scripts
sudo bash ops/compute/setup-compute.sh --mode auto
```

On a laptop, also check the vendor's battery-charge-limit settings and keep ventilation clear, because the script disables sleep.
