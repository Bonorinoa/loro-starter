#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Conservative tip-of-tree publishing check, not a comprehensive secret audit.

Scans tracked and non-ignored untracked files throughout a Git checkout.
Diagnostics contain relative file names and reason codes, never matching text.
Ignored local credentials are not opened; force-tracked sensitive files fail.
"""
import os
from pathlib import Path
import re
import subprocess
import sys

MAX_BYTES = 1024 * 1024
PATTERNS = tuple(re.compile(pattern.encode()) for pattern in (
    r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----",
    r"(?<![A-Za-z0-9])sk[-_][A-Za-z0-9_-]{20,}",
    r"gh[pousr]_[A-Za-z0-9_]{30,}",
    r"github_pat_[A-Za-z0-9_]{30,}",
    r"AKIA[0-9A-Z]{16}",
    r"AIza[0-9A-Za-z_-]{35}",
    r"xox[baprs]-[A-Za-z0-9-]{20,}",
    r"eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}",
    r"[A-Za-z0-9-]+\.tail[A-Za-z0-9-]+\.ts\.net",
    r"AC[0-9a-fA-F]{32}",
))
FORBIDDEN_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".age",
                      ".wav", ".mp3", ".gguf", ".safetensors"}


def scan(root):
    try:
        root = Path(root).resolve(strict=True)
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                             check=True, capture_output=True, text=True).stdout.strip()
        if Path(top).resolve() != root:
            raise ValueError("checkout_root_required")
        result = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached",
                                 "--others", "--exclude-standard"],
                                check=True, capture_output=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        print("scan_error: checkout_unavailable", file=sys.stderr)
        return 2
    hits = []
    for raw in sorted(set(result.stdout.split(b"\0")) - {b""}):
        relative = Path(os.fsdecode(raw))
        path = root / relative
        reason = None
        try:
            if relative.is_absolute() or ".." in relative.parts:
                reason = "unsafe_path"
            elif path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent != root):
                reason = "symlink"
            elif (relative.name == ".env" or relative.name.startswith(".env.")
                  and relative.name != ".env.example" or relative.suffix in FORBIDDEN_SUFFIXES):
                reason = "private_artifact"
            elif path.stat().st_size > MAX_BYTES:
                reason = "oversized_file"
            elif any(pattern.search(path.read_bytes()) for pattern in PATTERNS):
                reason = "credential_pattern"
        except OSError:
            reason = "unreadable_file"
        if reason:
            hits.append((relative.as_posix(), reason))
    for name, reason in hits:
        print(f"{name!r}: {reason}")
    return int(bool(hits))


if __name__ == "__main__":
    sys.exit(scan(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]))
