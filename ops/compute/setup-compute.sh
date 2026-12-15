#!/usr/bin/env bash
# Loro v2 — Headless Home Compute Spoke Bootstrap (Ubuntu 24.04 LTS)
#
# Purpose:
#   Turn a home desktop/laptop or CPU server into a stateless,
#   zero-secret inference spoke ("tag:compute") reachable ONLY over Tailscale.
#
# Security guarantees enforced by this script:
#   - ZERO API keys, ZERO memory.db, ZERO user transcripts stored on this node.
#   - All inference services bind ONLY to the Tailscale IPv4 address (100.x.y.z).
#   - UFW blocks all non-tailscale0 inbound traffic by default.
#
# Usage:
#   sudo ./setup-compute.sh --mode auto   # auto-detects NVIDIA GPU vs CPU
#   sudo ./setup-compute.sh --mode gpu    # Scenario A / B (NVIDIA CUDA)
#   sudo ./setup-compute.sh --mode cpu    # Scenario C (Capable x86 CPU)
#   sudo ./setup-compute.sh --dry-run     # print actions without changing system

set -euo pipefail

MODE="auto"
DRY_RUN=0
TAILSCALE_AUTHKEY="${TAILSCALE_AUTHKEY:-}"
OLLAMA_PORT="11434"
SPEECH_PORT="8100"

usage() {
  cat <<'EOF'
Usage: sudo ./setup-compute.sh [--mode auto|gpu|cpu] [--dry-run]

Environment variables (optional):
  TAILSCALE_AUTHKEY   Reusable or one-off auth key tagged with tag:compute
                      (if omitted, runs interactive 'tailscale up --advertise-tags=tag:compute')
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode) MODE="${2:?missing mode}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown arg: $1" >&2; usage; exit 2 ;;
  esac
done

run() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] $*"
  else
    echo "[run] $*"
    "$@"
  fi
}

if [[ "$DRY_RUN" -eq 0 && "${EUID}" -ne 0 ]]; then
  echo "Error: run with sudo (or pass --dry-run)." >&2
  exit 1
fi

# 1. Hardware detection
HAS_NVIDIA=0
VRAM_MB=0
if command -v nvidia-smi >/dev/null 2>&1; then
  VRAM_MB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -n1 | tr -d ' ' || echo 0)
  if [[ "${VRAM_MB:-0}" -gt 0 ]]; then
    HAS_NVIDIA=1
  fi
fi
RAM_GB=$(awk '/MemTotal/ {printf "%d", $2/1024/1024}' /proc/meminfo 2>/dev/null || echo 0)
CPU_CORES=$(nproc 2>/dev/null || echo 1)

if [[ "$MODE" == "auto" ]]; then
  if [[ "$HAS_NVIDIA" -eq 1 ]]; then
    MODE="gpu"
  else
    MODE="cpu"
  fi
fi

echo "=== Loro Compute Spoke Hardware Summary ==="
echo "  Detected mode : $MODE (nvidia=$HAS_NVIDIA, vram=${VRAM_MB}MB)"
echo "  CPU / RAM     : ${CPU_CORES} cores / ${RAM_GB} GB RAM"
if [[ "$MODE" == "gpu" && "$VRAM_MB" -ge 16000 ]]; then
  echo "  Scenario fit  : Scenario A (Strong GPU — STT + TTS + Inkling 2 Mini / LFM3-VL)"
elif [[ "$MODE" == "gpu" ]]; then
  echo "  Scenario fit  : Scenario B (Mid/Laptop GPU — STT + TTS + LFM3-1.7B / LFM3-VL + Vela)"
else
  echo "  Scenario fit  : Scenario C (Capable CPU — OCRia-nano-1 + EmbeddingGemma-2 + Phonon + Vela + LFM3-1.7B)"
fi

# 2. Base OS hardening: unattended security updates, disable sleep/suspend
run apt-get update -y
run apt-get install -y curl ca-certificates gnupg ufw unattended-upgrades htop jq

echo "=== Disabling sleep/hibernate targets (always-on spoke) ==="
run systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target

# 3. Install & join Tailscale (stateless tag:compute)
if ! command -v tailscale >/dev/null 2>&1; then
  echo "=== Installing Tailscale ==="
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] curl -fsSL https://tailscale.com/install.sh | sh"
  else
    curl -fsSL https://tailscale.com/install.sh | sh
  fi
fi
run systemctl enable --now tailscaled

if [[ -n "$TAILSCALE_AUTHKEY" ]]; then
  run tailscale up --authkey="$TAILSCALE_AUTHKEY" --advertise-tags=tag:compute --ssh=false
else
  echo "=== Joining Tailscale interactively (approve in browser / Tailnet Lock) ==="
  run tailscale up --advertise-tags=tag:compute --ssh=false
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  TS_IP="100.x.y.z"
else
  TS_IP=$(tailscale ip -4 | head -n1)
  if [[ -z "$TS_IP" ]]; then
    echo "Error: could not obtain Tailscale IPv4 address." >&2
    exit 1
  fi
fi
echo "  Tailscale IP  : $TS_IP"

# 4. Firewall: deny all public inbound, allow ONLY tailscale0
echo "=== Locking UFW to tailscale0 only ==="
run ufw default deny incoming
run ufw default allow outgoing
run ufw allow in on tailscale0 to any port 22 proto tcp comment "SSH tailnet-only"
run ufw allow in on tailscale0 to any port "$OLLAMA_PORT" proto tcp comment "Ollama tailnet-only"
run ufw allow in on tailscale0 to any port "$SPEECH_PORT" proto tcp comment "Loro speech/OCR tailnet-only"
run ufw --force enable

# 5. Install Ollama and bind STRICTLY to Tailscale IP (never 0.0.0.0)
if ! command -v ollama >/dev/null 2>&1; then
  echo "=== Installing Ollama ==="
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] curl -fsSL https://ollama.com/install.sh | sh"
  else
    curl -fsSL https://ollama.com/install.sh | sh
  fi
fi

echo "=== Pinning Ollama listener to ${TS_IP}:${OLLAMA_PORT} ==="
run mkdir -p /etc/systemd/system/ollama.service.d
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] write /etc/systemd/system/ollama.service.d/10-tailscale-only.conf (OLLAMA_HOST=${TS_IP}:${OLLAMA_PORT})"
else
  cat > /etc/systemd/system/ollama.service.d/10-tailscale-only.conf <<EOF
[Service]
Environment="OLLAMA_HOST=${TS_IP}:${OLLAMA_PORT}"
Environment="OLLAMA_KEEP_ALIVE=15m"
EOF
fi
run systemctl daemon-reload
run systemctl enable --now ollama

# 6. Create stateless local service workspace (no secrets)
run mkdir -p /opt/loro-compute
if [[ "$DRY_RUN" -eq 0 ]]; then
  cat > /opt/loro-compute/SPOKE_INFO.txt <<EOF
role=loro-compute-spoke
mode=${MODE}
tailscale_ip=${TS_IP}
vram_mb=${VRAM_MB}
ram_gb=${RAM_GB}
cpu_cores=${CPU_CORES}
ollama_url=http://${TS_IP}:${OLLAMA_PORT}
speech_url=http://${TS_IP}:${SPEECH_PORT}
secrets_policy=ZERO_SECRETS_ON_DISK
EOF
fi

# 7. Final self-check
echo ""
echo "=== Spoke Bootstrap Complete ==="
if [[ "$DRY_RUN" -eq 0 ]]; then
  echo "Tailscale IP : $TS_IP"
  echo "UFW status   :"
  ufw status | sed 's/^/  /'
  echo "Ollama check : curl -sf http://${TS_IP}:${OLLAMA_PORT}/api/tags"
  curl -sf "http://${TS_IP}:${OLLAMA_PORT}/api/tags" >/dev/null && echo "  OK — Ollama responding on tailnet IP only" || echo "  WARN — Ollama still starting; re-check in 5s"
  echo "Next step    : On your hub, set COMPUTE_SPOKE_URL=http://${TS_IP}:${OLLAMA_PORT} (hub router not included; never fall back to cloud for private/PII/unknown content)."
fi
