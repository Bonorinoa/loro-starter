# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Local, per-profile typed-memory store (SQLite). No model-selected identity or path.

Each store is bound to one profile home and one opaque principal id. The
foreground turn lease (`admit`/`revoke`) authorizes tool calls made under the
leased session key; memories, operations and place aliases are scoped by the
principal inside the store. Standalone module: the Hermes plugin wiring is not
published here.
"""
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import time
import uuid


class MemoryRefused(PermissionError):
    pass


class TypedMemory:
    def __init__(self, home, principal):
        self.home = Path(home).absolute()
        if self.home.resolve() != self.home or not isinstance(principal, str) or not principal:
            raise MemoryRefused("invalid_scope")
        self.principal = principal
        self.path = self.home / "data" / "typed_memory.sqlite3"
        self._check(self.home, directory=True)
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        self._check(self.path.parent, directory=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS users(principal TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS facts(
                    id TEXT PRIMARY KEY, principal TEXT NOT NULL REFERENCES users(principal),
                    kind TEXT NOT NULL, content TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    superseded_by TEXT REFERENCES facts(id));
                CREATE TABLE IF NOT EXISTS turns(
                    turn_id TEXT PRIMARY KEY, principal TEXT NOT NULL REFERENCES users(principal),
                    session_key TEXT UNIQUE NOT NULL, deadline REAL NOT NULL, active INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS operations(
                    principal TEXT NOT NULL, turn_id TEXT NOT NULL, operation_id TEXT NOT NULL,
                    digest TEXT NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY(principal,turn_id,operation_id));
                CREATE TABLE IF NOT EXISTS place_aliases(
                    principal TEXT NOT NULL REFERENCES users(principal), alias_norm TEXT NOT NULL,
                    latitude REAL NOT NULL, longitude REAL NOT NULL,
                    PRIMARY KEY(principal,alias_norm));
            ''')
            db.execute("INSERT OR IGNORE INTO users VALUES (?)", (principal,))

    @staticmethod
    def _check(path, *, directory=False):
        info = path.lstat()
        if (info.st_uid != os.getuid() or info.st_mode & 0o077
                or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
                or not directory and info.st_nlink != 1):
            raise MemoryRefused("unsafe_storage")

    @contextmanager
    def connect(self):
        # Same-UID arbitrary code is outside this application boundary. Never
        # enable shell/file tools for these profiles. Refuse aliases, don't chmod
        # inherited unsafe files into apparently acceptable state.
        for path in (self.home, self.path.parent):
            self._check(path, directory=True)
        for path in (self.path, Path(str(self.path) + "-wal"), Path(str(self.path) + "-shm")):
            if path.exists() or path.is_symlink():
                self._check(path)
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA busy_timeout=2000")
            with db:
                yield db
        finally:
            db.close()

    def admit(self, turn_id, session_key, deadline):
        """Take this principal's single foreground lease.

        At most one non-expired active turn exists per principal, so a second
        foreground turn is refused rather than silently serialized.
        """
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM turns WHERE principal=? AND active=1 AND deadline>?",
                          (self.principal, time.monotonic())).fetchone():
                raise MemoryRefused("turn_in_flight")
            db.execute("INSERT INTO turns VALUES (?,?,?,?,1)",
                       (turn_id, self.principal, session_key, deadline))

    def has_active_turn(self):
        """Read-only probe so admission refuses a concurrent foreground turn early."""
        with self.connect() as db:
            return db.execute("SELECT 1 FROM turns WHERE principal=? AND active=1 AND deadline>?",
                              (self.principal, time.monotonic())).fetchone() is not None

    def revoke(self, turn_id):
        with self.connect() as db:
            db.execute("UPDATE turns SET active=0 WHERE turn_id=? AND principal=?", (turn_id, self.principal))

    def call(self, name, arguments, *, session_key, operation_id=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            turn = db.execute("SELECT * FROM turns WHERE principal=? AND session_key=? AND active=1 AND deadline>?",
                              (self.principal, session_key, time.monotonic())).fetchone()
            if turn is None:
                raise MemoryRefused("turn_refused")
            if not isinstance(arguments, dict):
                raise MemoryRefused("arguments_refused")
            if name == "place_alias" and arguments.get("action") == "get":
                alias = self._alias(arguments, {"action", "alias"})
                row = db.execute("SELECT alias_norm,latitude,longitude FROM place_aliases WHERE principal=? AND alias_norm=?",
                                 (self.principal, alias)).fetchone()
                return dict(row) if row else None
            if name == "recall":
                if set(arguments) - {"query", "limit"}:
                    raise MemoryRefused("arguments_refused")
                limit = arguments.get("limit", 20)
                if type(limit) is not int or not 1 <= limit <= 20:
                    raise MemoryRefused("arguments_refused")
                query = arguments.get("query", "")
                if not isinstance(query, str) or len(query) > 512:
                    raise MemoryRefused("arguments_refused")
                return [dict(row) for row in db.execute(
                    "SELECT id,kind,content,created_at FROM facts WHERE principal=? AND superseded_by IS NULL AND instr(lower(content),lower(?))>0 LIMIT ?",
                    (self.principal, arguments.get("query", ""), limit))]
            if not isinstance(operation_id, str) or not operation_id:
                raise MemoryRefused("operation_required")
            digest = hashlib.sha256(json.dumps([name, arguments], sort_keys=True, allow_nan=False).encode()).hexdigest()
            key = (self.principal, turn["turn_id"], operation_id)
            prior = db.execute("SELECT * FROM operations WHERE principal=? AND turn_id=? AND operation_id=?", key).fetchone()
            if prior:
                if prior["digest"] != digest:
                    raise MemoryRefused("operation_conflict")
                return json.loads(prior["result"])
            result = self._mutate(db, name, arguments)
            db.execute("INSERT INTO operations VALUES (?,?,?,?,?)", (*key, digest, json.dumps(result)))
            if time.monotonic() >= turn["deadline"]:
                raise MemoryRefused("expired_turn")
            return result

    def _owned_fact(self, db, fact_id):
        row = db.execute("SELECT * FROM facts WHERE id=? AND principal=?", (fact_id, self.principal)).fetchone()
        if row is None:
            raise MemoryRefused("fact_missing")
        if row["superseded_by"] is not None:
            successor = db.execute("SELECT id FROM facts WHERE id=? AND principal=?",
                                   (row["superseded_by"], self.principal)).fetchone()
            if successor is None:
                raise MemoryRefused("fact_missing")
        return row

    @staticmethod
    def _text(value, maximum=4096):
        if not isinstance(value, str) or not 0 < len(value) <= maximum or "\x00" in value:
            raise MemoryRefused("arguments_refused")

    def _mutate(self, db, name, args):
        if name == "place_alias":
            action = args.get("action")
            if action == "set":
                alias = self._alias(args, {"action", "alias", "latitude", "longitude"})
                lat, lon = args["latitude"], args["longitude"]
                for value, bound in ((lat, 90), (lon, 180)):
                    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > bound:
                        raise MemoryRefused("arguments_refused")
                db.execute("INSERT INTO place_aliases VALUES (?,?,?,?) ON CONFLICT(principal,alias_norm) DO UPDATE SET latitude=excluded.latitude,longitude=excluded.longitude",
                           (self.principal, alias, lat, lon))
                return {"saved": True}
            if action == "delete":
                alias = self._alias(args, {"action", "alias"})
                db.execute("DELETE FROM place_aliases WHERE principal=? AND alias_norm=?", (self.principal, alias))
                return {"deleted": True}
            raise MemoryRefused("arguments_refused")
        if name == "remember":
            if set(args) - {"kind", "content", "supersedes"} or not {"kind", "content"} <= set(args):
                raise MemoryRefused("arguments_refused")
            self._text(args["kind"], 64)
            self._text(args["content"])
            old = args.get("supersedes")
            if old is not None:
                self._text(old, 64)
                if self._owned_fact(db, old)["superseded_by"] is not None:
                    raise MemoryRefused("stale_fact")
            fact_id = uuid.uuid4().hex
            db.execute("INSERT INTO facts(id,principal,kind,content) VALUES (?,?,?,?)",
                       (fact_id, self.principal, args["kind"], args["content"]))
            if old is not None:
                # Both target and successor are explicitly owner-constrained.
                db.execute("UPDATE facts SET superseded_by=? WHERE id=? AND principal=? AND EXISTS(SELECT 1 FROM facts WHERE id=? AND principal=?)",
                           (fact_id, old, self.principal, fact_id, self.principal))
            return {"id": fact_id}
        if name == "forget":
            if set(args) != {"fact_id"}:
                raise MemoryRefused("arguments_refused")
            self._text(args["fact_id"], 64)
            row = self._owned_fact(db, args["fact_id"])
            if db.execute("SELECT 1 FROM facts WHERE superseded_by=? AND principal!=?",
                          (row["id"], self.principal)).fetchone():
                raise MemoryRefused("fact_missing")
            db.execute("UPDATE facts SET superseded_by=? WHERE principal=? AND superseded_by=?",
                       (row["superseded_by"], self.principal, row["id"]))
            db.execute("DELETE FROM facts WHERE id=? AND principal=?", (row["id"], self.principal))
            return {"forgotten": True}
        raise MemoryRefused("tool_refused")

    def _alias(self, args, fields):
        if set(args) != fields:
            raise MemoryRefused("arguments_refused")
        self._text(args["alias"], 100)
        alias = " ".join(args["alias"].casefold().split())
        if not alias:
            raise MemoryRefused("arguments_refused")
        return alias


def tool_schemas():
    text = {"type": "string", "minLength": 1, "maxLength": 4096}
    definitions = {
        "recall": ({"query": {"type": "string", "maxLength": 512},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20}}, []),
        "remember": ({"kind": {"type": "string", "minLength": 1, "maxLength": 64},
                      "content": text, "supersedes": {"type": "string", "maxLength": 64}}, ["kind", "content"]),
        "forget": ({"fact_id": {"type": "string", "minLength": 1, "maxLength": 64}}, ["fact_id"]),
        "place_alias": ({"action": {"type": "string", "enum": ["get", "set", "delete"]},
                         "alias": {"type": "string", "minLength": 1, "maxLength": 100},
                         "latitude": {"type": "number", "minimum": -90, "maximum": 90},
                         "longitude": {"type": "number", "minimum": -180, "maximum": 180}}, ["action", "alias"]),
    }
    descriptions = {
        "recall": "Recall at most 20 facts from your authenticated personal memory.",
        "remember": "Save a fact only when explicitly requested or with stored memory consent. Optional supersedes corrects an owned fact.",
        "forget": "Delete an owned fact by its opaque ID.",
        "place_alias": "Get, set or delete a personal place alias. Set requires latitude and longitude.",
    }
    return {name: {"name": name, "description": descriptions[name],
                   "parameters": {"type": "object", "properties": props,
                                  "required": required, "additionalProperties": False}}
            for name, (props, required) in definitions.items()}
