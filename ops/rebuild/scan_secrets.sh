#!/bin/bash
# Backward-compatible entry point. Scan the entire checkout by default.
# Reports file names and reason codes only, never matching credential values.
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
exec python3 "$ROOT/scripts/scan_public.py" "${1:-$ROOT}"
