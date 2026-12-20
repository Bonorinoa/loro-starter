#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Sealed-segment checkpoints for the hash-chained turn journal.

Daily sealing/rotation of the journal, with the final digest checkpointed to a
separate anchor file that can live outside the journal's own directory (for
example in an encrypted off-box backup). Stdlib only:

- ``seal``   verifies the active segment, copies it to a 0400 sealed segment,
             rotates (removes the active file) and appends one hash-chained
             checkpoint record to the anchor file.
- ``verify`` readback: replays the anchor chain and every sealed/active segment
             against it, proving the external anchor matches the local log.
- ``prune``  deletes sealed segments past retention and records the deletion
             in the anchor file (so a legitimately expired segment is not read
             as tampering).
- ``backup`` seal + prune + copy active segments, sealed segments and the
             anchor file into a directory a nightly encrypted backup can bundle.

The anchor file is append-only JSONL, hash-chained like the journal itself.
Pass ``--anchor`` (or set ``LORO_JOURNAL_ANCHOR``): there is no default path.
Sealed segments are retained 14 days by default (``--days`` /
``LORO_JOURNAL_RETENTION_DAYS``); anchor records are one small line per sealed
segment and kept indefinitely.

This is tamper evidence, not root-proof WORM storage. Records appended since
the last seal are not yet anchored; the daily seal bounds that window.
"""
from __future__ import annotations

import argparse
import calendar
import fcntl
import hashlib
import json
import os
import stat
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from turn_shell import EventLog, JournalError

GENESIS = "0" * 64
DEFAULT_RETENTION_DAYS = 14.0
MAX_ANCHOR_LINE = 4096
_STAMP_FORMAT = "%Y%m%dT%H%M%SZ"


class CheckpointError(RuntimeError):
    """Tamper/mismatch or unsafe path; the message never contains record content."""


def _canonical(record) -> bytes:
    return json.dumps(record, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _utc_stamp(now: float) -> str:
    return time.strftime(_STAMP_FORMAT, time.gmtime(now))


def _utc_iso(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).isoformat(
        timespec="seconds").replace("+00:00", "Z")


def sealed_dir_for(log_path, sealed_dir=None) -> Path:
    return Path(sealed_dir) if sealed_dir else Path(log_path).parent / "sealed"


def _fsync_dir(path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _parse_sealed(name: str, stem: str):
    prefix = stem + "-"
    if not name.startswith(prefix) or not name.endswith(".jsonl"):
        return None
    tail = name[len(prefix):-len(".jsonl")]
    stamp, sep, head = tail.partition("-")
    if (not sep or len(stamp) != len(_utc_stamp(0)) or len(head) != 16
            or not all(c in "0123456789abcdef" for c in head)):
        return None
    return stamp, head


def sealed_segments(sealed_dir, stem: str) -> list[Path]:
    d = Path(sealed_dir)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.iterdir()):
        if _parse_sealed(p.name, stem) is not None:
            out.append(p)
    return out


def _verify_chain_readonly(path, genesis: str, error: str = "segment_chain_mismatch") -> dict:
    """Replay one segment from ``genesis`` read-only (sealed files are 0400)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise CheckpointError(error) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise CheckpointError(error)
        return EventLog(path, genesis=genesis)._scan(fd)
    except JournalError:
        raise CheckpointError(error) from None
    finally:
        os.close(fd)


def genesis_for(log_path, sealed_dir=None) -> str:
    """Chain head the active segment must continue from (latest sealed segment)."""
    segs = sealed_segments(sealed_dir_for(log_path, sealed_dir), Path(log_path).name)
    if not segs:
        return GENESIS
    try:
        line = segs[-1].read_bytes().splitlines()[-1]
        head = json.loads(line)["record_hash"]
    except Exception:
        raise CheckpointError("sealed_segment_unreadable") from None
    if not isinstance(head, str) or len(head) != 64:
        raise CheckpointError("sealed_segment_unreadable")
    return head


# -- anchor file -------------------------------------------------------------

def _anchor_open(path, flags: int, mode: int = 0o600):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode)


def _anchor_records(fd) -> list[dict]:
    """Read and verify the whole anchor chain; returns records including anchor_hash."""
    os.lseek(fd, 0, os.SEEK_SET)
    records = []
    previous = GENESIS
    with os.fdopen(os.dup(fd), "rb") as stream:
        while line := stream.readline(MAX_ANCHOR_LINE + 1):
            if len(line) > MAX_ANCHOR_LINE or not line.endswith(b"\n"):
                raise CheckpointError("anchor_incomplete_line")
            try:
                record = json.loads(line)
                digest = record.pop("anchor_hash")
            except Exception:
                raise CheckpointError("anchor_record_invalid") from None
            if (not isinstance(digest, str) or record.get("prev_anchor_hash") != previous
                    or digest != _sha256(_canonical(record))):
                raise CheckpointError("anchor_chain_mismatch")
            record["anchor_hash"] = digest
            previous = digest
            records.append(record)
    return records


def _anchor_append(anchor_path, kind: str, fields: dict, now: float) -> dict:
    anchor_path = Path(anchor_path)
    try:
        anchor_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = _anchor_open(anchor_path, os.O_RDWR | os.O_CREAT | os.O_APPEND)
    except OSError:
        raise CheckpointError("anchor_unavailable") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise CheckpointError("anchor_not_regular")
        fcntl.flock(fd, fcntl.LOCK_EX)
        records = _anchor_records(fd)
        previous = records[-1]["anchor_hash"] if records else GENESIS
        rec = dict(fields, schema=1, kind=kind, ts_utc=_utc_iso(now),
                   prev_anchor_hash=previous)
        rec["anchor_hash"] = _sha256(_canonical(rec))
        data = _canonical(rec) + b"\n"
        os.lseek(fd, 0, os.SEEK_END)
        while data:
            written = os.write(fd, data)
            if written <= 0:
                raise CheckpointError("anchor_write_failed")
            data = data[written:]
        os.fsync(fd)
        return rec
    finally:
        os.close(fd)


# -- seal / rotate -----------------------------------------------------------

def seal(log_path, *, anchor_path, sealed_dir=None, now: float | None = None) -> dict:
    """Seal the active segment at rotation and append its checkpoint to the anchor."""
    log_path = Path(log_path)
    now = time.time() if now is None else float(now)
    sdir = sealed_dir_for(log_path, sealed_dir)
    try:
        st = os.stat(log_path, follow_symlinks=False)
    except FileNotFoundError:
        return {"sealed": False, "reason": "no_active_segment", "log": str(log_path)}
    if not stat.S_ISREG(st.st_mode):
        raise CheckpointError("active_not_regular")
    if st.st_size == 0:
        return {"sealed": False, "reason": "empty_segment", "log": str(log_path)}

    genesis = genesis_for(log_path, sealed_dir)
    verifier = EventLog(log_path, genesis=genesis)
    try:
        fd = verifier._open()
    except OSError:
        raise CheckpointError("active_unreadable") from None
    try:
        try:
            tail = verifier._scan(fd)
        except JournalError:
            raise CheckpointError("active_segment_chain_mismatch") from None
        if tail["records"] == 0:
            return {"sealed": False, "reason": "empty_segment", "log": str(log_path)}
        os.lseek(fd, 0, os.SEEK_SET)
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read()

        name = f"{log_path.name}-{_utc_stamp(now)}-{tail['last_hash'][:16]}.jsonl"
        try:
            sdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            raise CheckpointError("sealed_dir_unavailable") from None
        sealed_path = sdir / name
        if sealed_path.exists():
            raise CheckpointError("sealed_segment_exists")
        tmp = sdir / f".{name}.{uuid.uuid4().hex}.tmp"
        try:
            tfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                view = memoryview(raw)
                while view:
                    written = os.write(tfd, view)
                    if written <= 0:
                        raise CheckpointError("sealed_write_failed")
                    view = view[written:]
                os.fsync(tfd)
                os.fchmod(tfd, 0o400)
            finally:
                os.close(tfd)
            os.rename(tmp, sealed_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        _fsync_dir(sdir)
        try:
            rec = _anchor_append(anchor_path, "journal.checkpoint", {
                "log": str(log_path.resolve()),
                "sealed": name,
                "records": tail["records"],
                "chain_head": tail["last_hash"],
                "segment_sha256": _sha256(raw),
            }, now)
        except BaseException:
            # Anchor failure never rotates: restore the prior state.
            try:
                os.unlink(sealed_path)
                _fsync_dir(sdir)
            except OSError:
                pass
            raise
        # Rotate under the active-file lock held since verification.
        os.unlink(log_path)
        _fsync_dir(log_path.parent)
        return {"sealed": True, "log": str(log_path), "sealed_path": str(sealed_path),
                "anchor": str(anchor_path), "record": rec}
    finally:
        os.close(fd)


def prune(log_path, *, anchor_path, sealed_dir=None, days=None,
          now: float | None = None) -> list[str]:
    """Delete sealed segments older than retention and record each deletion."""
    log_path = Path(log_path)
    now = time.time() if now is None else float(now)
    days = DEFAULT_RETENTION_DAYS if days is None else float(days)
    sdir = sealed_dir_for(log_path, sealed_dir)
    removed = []
    for seg in sealed_segments(sdir, log_path.name):
        stamp, _ = _parse_sealed(seg.name, log_path.name)
        age = now - calendar.timegm(time.strptime(stamp, _STAMP_FORMAT))
        if age <= days * 86400:
            continue
        try:
            os.unlink(seg)
        except FileNotFoundError:
            continue
        _anchor_append(anchor_path, "journal.pruned", {
            "log": str(log_path.resolve()),
            "sealed": seg.name,
            "retention_days": days,
        }, now)
        removed.append(seg.name)
    if removed:
        _fsync_dir(sdir)
    return removed


# -- anchored readback -------------------------------------------------------

def verify(log_paths, *, anchor_path, sealed_dir=None, now: float | None = None) -> dict:
    """Prove the external anchor matches the local sealed and active segments."""
    anchor_path = Path(anchor_path)
    try:
        fd = _anchor_open(anchor_path, os.O_RDONLY)
    except OSError:
        raise CheckpointError("anchor_missing") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise CheckpointError("anchor_not_regular")
        records = _anchor_records(fd)
    finally:
        os.close(fd)

    groups: dict[str, list[dict]] = {}
    for rec in records:
        log = rec.get("log")
        if not isinstance(log, str) or not log.startswith("/"):
            raise CheckpointError("anchor_record_invalid")
        groups.setdefault(log, []).append(rec)

    logs: list[str] = []
    for p in log_paths:
        key = str(Path(p).resolve())
        if key not in logs:
            logs.append(key)
    for key in groups:
        if key not in logs:
            logs.append(key)

    report = {}
    for key in logs:
        log = Path(key)
        sdir = (Path(sealed_dir) if (sealed_dir and len(logs) == 1)
                else log.parent / "sealed")
        recs = groups.get(key, [])
        checkpoints = [r for r in recs if r.get("kind") == "journal.checkpoint"]
        pruned = {r.get("sealed") for r in recs if r.get("kind") == "journal.pruned"
                  and isinstance(r.get("sealed"), str)}
        expected_genesis = GENESIS
        anchored = set()
        anchored_records = 0
        for cp in checkpoints:
            name = cp.get("sealed")
            if (cp.get("schema") != 1 or not isinstance(name, str)
                    or not isinstance(cp.get("segment_sha256"), str)
                    or not isinstance(cp.get("chain_head"), str)
                    or not isinstance(cp.get("records"), int)):
                raise CheckpointError("anchor_record_invalid")
            sealed_path = sdir / name
            if sealed_path.exists():
                try:
                    sfd = os.open(sealed_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                except OSError:
                    raise CheckpointError("sealed_segment_unreadable") from None
                try:
                    if not stat.S_ISREG(os.fstat(sfd).st_mode):
                        raise CheckpointError("sealed_segment_unreadable")
                    with os.fdopen(os.dup(sfd), "rb") as stream:
                        raw = stream.read()
                finally:
                    os.close(sfd)
                if _sha256(raw) != cp["segment_sha256"]:
                    raise CheckpointError("sealed_segment_digest_mismatch")
                tail = _verify_chain_readonly(sealed_path, expected_genesis,
                                              "sealed_segment_chain_mismatch")
                if tail["records"] != cp["records"] or tail["last_hash"] != cp["chain_head"]:
                    raise CheckpointError("sealed_segment_head_mismatch")
                anchored.add(name)
            elif name not in pruned:
                raise CheckpointError("sealed_segment_missing")
            expected_genesis = cp["chain_head"]
            anchored_records += cp["records"]

        for seg in sealed_segments(sdir, log.name):
            if seg.name not in anchored and seg.name not in pruned:
                raise CheckpointError("unreferenced_sealed_segment")

        active = {"present": False, "records": 0, "last_hash": expected_genesis}
        if log.exists():
            tail = _verify_chain_readonly(log, expected_genesis,
                                          "active_segment_chain_mismatch")
            active = {"present": True, "records": tail["records"],
                      "last_hash": tail["last_hash"]}
        report[key] = {
            "checkpoints": len(checkpoints),
            "anchored_records": anchored_records,
            "anchor_head": reported_head(recs),
            "active": active,
        }
    return {"ok": True, "anchor": str(anchor_path), "anchor_records": len(records),
            "logs": report}


def reported_head(recs: list[dict]):
    checkpoints = [r for r in recs if r.get("kind") == "journal.checkpoint"]
    if checkpoints:
        return checkpoints[-1]["chain_head"]
    return recs[-1]["anchor_hash"] if recs else None


# -- nightly backup bundle ---------------------------------------------------

def is_chained_journal(path) -> bool:
    """True only for hash-chained EventLog segments (legacy call logs skipped)."""
    p = Path(path)
    if not p.is_file():
        return False
    try:
        with open(p, "rb") as fh:
            line = fh.readline(4097)
        rec = json.loads(line)
    except Exception:
        return False
    return isinstance(rec, dict) and "record_hash" in rec and "prev_hash" in rec


def _journal_paths(dirs, log_paths) -> list[Path]:
    found = []
    for d in dirs:
        d = Path(d)
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.name.endswith(".jsonl") and p.is_file() and is_chained_journal(p):
                found.append(p)
    for p in log_paths:
        p = Path(p)
        if p.is_file() and is_chained_journal(p):
            found.append(p)
    uniq = []
    for p in found:
        if p.resolve() not in {q.resolve() for q in uniq}:
            uniq.append(p)
    return uniq


def _copy_regular(src, dst, mode: int) -> None:
    sfd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(sfd).st_mode):
            raise CheckpointError("copy_not_regular")
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.dup(sfd), "rb") as stream, \
                open(dst, "wb") as out:
            while chunk := stream.read(65536):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(dst, mode)
    finally:
        os.close(sfd)


def backup(dest, *, anchor_path, dirs=(), log_paths=(), days=None,
           now: float | None = None, sealed_dir=None) -> dict:
    """Seal + prune every chained journal, then copy segments and anchor to ``dest``."""
    now = time.time() if now is None else float(now)
    dest = Path(dest)
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    sealed_now, pruned, copied = [], [], []
    journals = _journal_paths(dirs, log_paths)
    # Sealed segments whose active file was already rotated away still need
    # pruning and bundling: recover their stems from the sealed file names.
    known = {p.resolve() for p in journals}
    for d in dirs:
        sdir = Path(sealed_dir) if sealed_dir else Path(d) / "sealed"
        if sdir.is_dir():
            for p in sorted(sdir.iterdir()):
                if ".jsonl-" in p.name and p.name.endswith(".jsonl"):
                    stem = Path(d) / p.name[:p.name.index(".jsonl-") + len(".jsonl")]
                    if stem.resolve() not in known:
                        known.add(stem.resolve())
                        journals.append(stem)
    for idx, log in enumerate(journals):
        sdir = sealed_dir_for(log, sealed_dir)
        if log.is_file() and is_chained_journal(log):
            out = seal(log, anchor_path=anchor_path, sealed_dir=sealed_dir, now=now)
            if out.get("sealed"):
                sealed_now.append(out["record"]["sealed"])
        pruned.extend(prune(log, anchor_path=anchor_path, sealed_dir=sealed_dir,
                            days=days, now=now))
        label = f"{idx:02d}-{log.parent.parent.name}-{log.parent.name}".replace("/", "_")
        if log.exists():
            target = dest / label / log.name
            _copy_regular(log, target, 0o600)
            copied.append(str(target.relative_to(dest)))
        for seg in sealed_segments(sdir, log.name):
            target = dest / label / "sealed" / seg.name
            _copy_regular(seg, target, 0o400)
            copied.append(str(target.relative_to(dest)))
    anchor = Path(anchor_path)
    if anchor.exists():
        _copy_regular(anchor, dest / anchor.name, 0o600)
        copied.append(anchor.name)
    return {"dest": str(dest), "anchor": str(anchor_path), "journals": [str(p) for p in journals],
            "sealed": sealed_now, "pruned": pruned, "files": copied}


# -- CLI ---------------------------------------------------------------------

def _expand_dirs(dirs) -> list[Path]:
    out = []
    for d in dirs:
        out.extend(_journal_paths([d], []))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    anchor_default = os.getenv("LORO_JOURNAL_ANCHOR") or None
    days_default = os.getenv("LORO_JOURNAL_RETENTION_DAYS")
    for name in ("seal", "prune", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--anchor", default=anchor_default)
        p.add_argument("--sealed-dir", default=None)
        p.add_argument("--log", action="append", default=[])
        p.add_argument("--dir", action="append", default=[])
        if name in ("seal", "prune"):
            p.add_argument("--now", type=float, default=None)
        if name == "prune":
            p.add_argument("--days", type=float,
                           default=float(days_default) if days_default else DEFAULT_RETENTION_DAYS)
    b = sub.add_parser("backup")
    b.add_argument("--dest", required=True)
    b.add_argument("--anchor", default=anchor_default)
    b.add_argument("--sealed-dir", default=None)
    b.add_argument("--dir", action="append", default=[])
    b.add_argument("--log", action="append", default=[])
    b.add_argument("--days", type=float,
                   default=float(days_default) if days_default else DEFAULT_RETENTION_DAYS)
    b.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)
    if not args.anchor:
        ap.error("--anchor or LORO_JOURNAL_ANCHOR is required")

    try:
        logs = [Path(p) for p in args.log] + _expand_dirs(args.dir)
        if args.command == "seal":
            result = [seal(p, anchor_path=args.anchor, sealed_dir=args.sealed_dir,
                           now=args.now) for p in logs]
        elif args.command == "prune":
            result = {str(p): prune(p, anchor_path=args.anchor, sealed_dir=args.sealed_dir,
                                    days=args.days, now=args.now) for p in logs}
        elif args.command == "verify":
            result = verify(logs, anchor_path=args.anchor, sealed_dir=args.sealed_dir)
        else:
            result = backup(args.dest, anchor_path=args.anchor, dirs=args.dir,
                            log_paths=args.log, days=args.days, now=args.now,
                            sealed_dir=args.sealed_dir)
    except (CheckpointError, JournalError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, "result": result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
