# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Per-profile cross-surface handoff outbox with delivery receipts.

One append-only JSONL log per profile home, colocated with that profile's typed
memory (``data/typed_memory.sqlite3``) and hash-chained turn journal
(``data/events.jsonl``). Both surfaces (a private push-to-talk surface and a
Telegram surface) read and write the same per-profile store, so a same-user
artifact handed off on one surface can be delivered on the other. A store is
bound to exactly one profile home and principal; there is no cross-profile read
or write API.

A record carries the bounded, standard-classified content (or a link) of the
turn that produced it plus a reference (``ptt-turn:<id>`` / ``telegram-turn:<id>``)
that ``resolve()`` maps back to the record and its delivery receipt. A
``telegram`` target refuses any classification other than ``standard``, so
private/PII/unknown content can never be queued for Telegram. Delivery is an
explicit ``receive`` action that appends a receipt and is idempotent under
replay.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

ORIGINS = ("ptt", "telegram")
TARGETS = ORIGINS
PTT = "ptt"
KINDS = ("artifact", "summary")
CLASSIFICATIONS = ("standard", "private", "pii", "unknown")
STANDARD = "standard"
TELEGRAM = "telegram"
MAX_SUMMARY = 4096
MAX_REF = 200
MAX_LOG_BYTES = 4 * 1024 * 1024
_ID = re.compile(r"[a-f0-9]{32}")


class HandoffRefused(PermissionError):
    """Unsafe storage or an out-of-policy handoff; no path or text in the error."""


def bounded_summary(text, limit=MAX_SUMMARY):
    """Bound handoff content to the store's summary limit (one ellipsis if cut)."""
    if not isinstance(text, str) or "\x00" in text:
        raise HandoffRefused("text_refused")
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "\u2026"


class HandoffStore:
    def __init__(self, home, principal):
        self.home = Path(home).absolute()
        if self.home.resolve() != self.home or not isinstance(principal, str) or not principal:
            raise HandoffRefused("invalid_scope")
        self.principal = principal
        self.path = self.home / "data" / "handoff.jsonl"
        self._check(self.home, directory=True)
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        self._check(self.path.parent, directory=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise HandoffRefused("unsafe_storage") from None
        os.close(fd)
        self._check(self.path)

    @staticmethod
    def _check(path, *, directory=False):
        info = path.lstat()
        if (info.st_uid != os.getuid() or info.st_mode & 0o077
                or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
                or not directory and info.st_nlink != 1):
            raise HandoffRefused("unsafe_storage")

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _text(value, maximum):
        if not isinstance(value, str) or not 0 < len(value) <= maximum or "\x00" in value:
            raise HandoffRefused("text_refused")

    def _records(self):
        self._check(self.home, directory=True)
        self._check(self.path.parent, directory=True)
        self._check(self.path)
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            raise HandoffRefused("unsafe_storage") from None
        try:
            raw = os.read(fd, MAX_LOG_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > MAX_LOG_BYTES:
            raise HandoffRefused("log_limit")
        records = []
        for line in raw.decode("utf-8").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                raise HandoffRefused("corrupt_log") from None
            if not isinstance(record, dict):
                raise HandoffRefused("corrupt_log")
            records.append(record)
        return records

    def _append(self, record):
        self._check(self.home, directory=True)
        self._check(self.path.parent, directory=True)
        raw = (json.dumps(record, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n").encode()
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
        try:
            fd = os.open(self.path, flags, 0o600)
        except OSError:
            raise HandoffRefused("unsafe_storage") from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            opened = os.fstat(fd)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or opened.st_mode & 0o077):
                raise HandoffRefused("unsafe_storage")
            os.fchmod(fd, 0o600)
            if opened.st_size + len(raw) > MAX_LOG_BYTES:
                raise HandoffRefused("log_limit")
            view = memoryview(raw)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)

    def offer(self, *, origin, target, kind, classification, summary, ref=None):
        """Queue one same-user handoff; returns its opaque id."""
        if origin not in ORIGINS or target not in TARGETS or origin == target:
            raise HandoffRefused("route_refused")
        if kind not in KINDS:
            raise HandoffRefused("kind_refused")
        if classification not in CLASSIFICATIONS:
            raise HandoffRefused("classification_refused")
        if target == TELEGRAM and classification != STANDARD:
            raise HandoffRefused("telegram_requires_standard")
        self._text(summary, MAX_SUMMARY)
        if ref is not None:
            self._text(ref, MAX_REF)
        record = {"v": 1, "type": "offer", "id": uuid.uuid4().hex, "origin": origin,
                  "target": target, "kind": kind, "classification": classification,
                  "summary": summary, "ref": ref, "created_at": self._now()}
        self._append(record)
        return record["id"]

    def pending(self, target):
        """Undelivered offers for one target surface, in submission order."""
        if target not in TARGETS:
            raise HandoffRefused("target_refused")
        records = self._records()
        delivered = {r["id"] for r in records if r.get("type") == "receipt"}
        return [r for r in records
                if r.get("type") == "offer" and r.get("target") == target
                and r.get("id") not in delivered]

    def resolve(self, ref):
        """Resolve a reference queued in this profile's store to content + receipt state.

        Only this store's own records are searched (bound to one home/principal);
        unknown or malformed references raise ``HandoffRefused``. The latest offer
        with the same reference wins.
        """
        if not isinstance(ref, str) or not 0 < len(ref) <= MAX_REF or "\x00" in ref:
            raise HandoffRefused("ref_refused")
        records = self._records()
        offers = [r for r in records if r.get("type") == "offer" and r.get("ref") == ref]
        if not offers:
            raise HandoffRefused("unknown_ref")
        offer = offers[-1]
        receipt = next((r for r in records if r.get("type") == "receipt"
                        and r.get("id") == offer.get("id")), None)
        return {"ref": ref, "handoff_id": offer.get("id"), "origin": offer.get("origin"),
                "target": offer.get("target"), "kind": offer.get("kind"),
                "classification": offer.get("classification"),
                "summary": offer.get("summary"), "created_at": offer.get("created_at"),
                "delivered": receipt is not None,
                "delivered_at": receipt.get("delivered_at") if receipt else None}

    def receive(self, handoff_id):
        """Record explicit delivery of one offer; idempotent under replay."""
        if not isinstance(handoff_id, str) or _ID.fullmatch(handoff_id) is None:
            raise HandoffRefused("handoff_refused")
        records = self._records()
        for record in records:
            if record.get("type") == "receipt" and record.get("id") == handoff_id:
                return record
        if not any(record.get("type") == "offer" and record.get("id") == handoff_id
                   for record in records):
            raise HandoffRefused("unknown_handoff")
        receipt = {"v": 1, "type": "receipt", "id": handoff_id, "delivered_at": self._now()}
        self._append(receipt)
        return receipt
