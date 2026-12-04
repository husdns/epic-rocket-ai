"""SQLite persistence layer.

Tables
------
rounds          historical multipliers entered or imported by the user
settings        the user's saved simulation configuration (single JSON row)
simulation_runs saved virtual simulation results (performance reports)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

VALID_SOURCES = ("manual", "csv", "synthetic", "feed", "image")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rounds (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    multiplier  REAL    NOT NULL CHECK (multiplier >= 1.0),
    source      TEXT    NOT NULL DEFAULT 'manual',
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rounds_source ON rounds(source);

CREATE TABLE IF NOT EXISTS settings (
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    data  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_kv (
    key   TEXT PRIMARY KEY,
    data  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS estimates (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        TEXT NOT NULL,
    based_on_pk       INTEGER NOT NULL,
    n_history         INTEGER NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('pending', 'resolved', 'void')),
    payload           TEXT NOT NULL,
    resolved_round_pk INTEGER,
    actual            REAL,
    evaluation        TEXT,
    resolved_at       TEXT,
    void_reason       TEXT
);
CREATE INDEX IF NOT EXISTS idx_estimates_status ON estimates(status);

CREATE TABLE IF NOT EXISTS image_imports (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT NOT NULL,
    image_hashes   TEXT NOT NULL,          -- JSON list of SHA-256 digests; the images themselves are never stored
    rounds_saved   INTEGER NOT NULL,
    rows_edited    INTEGER NOT NULL DEFAULT 0,
    rows_manual    INTEGER NOT NULL DEFAULT 0,
    rows_flagged   INTEGER NOT NULL DEFAULT 0,
    first_pk       INTEGER,
    last_pk        INTEGER
);

CREATE TABLE IF NOT EXISTS simulation_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    label       TEXT NOT NULL,
    config      TEXT NOT NULL,
    summary     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thin thread-safe wrapper around a SQLite file."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL" if path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Add round_id / played_at to databases created by v1.0."""
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(rounds)").fetchall()}
        if "round_id" not in cols:
            self._conn.execute("ALTER TABLE rounds ADD COLUMN round_id TEXT")
        if "played_at" not in cols:
            self._conn.execute("ALTER TABLE rounds ADD COLUMN played_at TEXT")
        if "verified" not in cols:
            self._conn.execute("ALTER TABLE rounds ADD COLUMN verified INTEGER NOT NULL DEFAULT 0")
        self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_rounds_round_id ON rounds(round_id) "
                           "WHERE round_id IS NOT NULL")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Public transaction for integration modules that keep their own tables in this database."""
        with self._tx() as c:
            yield c

    def existing_round_ids(self, ids: list[str]) -> set[str]:
        found: set[str] = set()
        with self._tx() as c:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                q = f"SELECT round_id FROM rounds WHERE round_id IN ({','.join('?' * len(chunk))})"
                found |= {r[0] for r in c.execute(q, chunk).fetchall()}
        return found

    def list_recent_real(self, n: int) -> list[dict[str, Any]]:
        """The last n non-synthetic rounds, oldest first."""
        with self._tx() as c:
            rows = c.execute("SELECT id, multiplier, round_id FROM rounds WHERE source != 'synthetic' "
                             "ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ----------------------------------------------------------- image imports
    def imported_image_hashes(self, hashes: list[str]) -> set[str]:
        if not hashes:
            return set()
        with self._tx() as c:
            seen: set[str] = set()
            for (h,) in c.execute("SELECT image_hashes FROM image_imports"):
                seen |= set(json.loads(h))
        return seen & set(hashes)

    def record_image_import(self, hashes: list[str], pks: list[int], edited: int, manual: int, flagged: int) -> int:
        with self._tx() as c:
            cur = c.execute("INSERT INTO image_imports (created_at, image_hashes, rounds_saved, rows_edited, "
                            "rows_manual, rows_flagged, first_pk, last_pk) VALUES (?,?,?,?,?,?,?,?)",
                            (_now(), json.dumps(sorted(set(hashes))), len(pks), edited, manual, flagged,
                             pks[0] if pks else None, pks[-1] if pks else None))
            return int(cur.lastrowid)

    def list_image_imports(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._tx() as c:
            rows = c.execute("SELECT * FROM image_imports ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["images"] = len(json.loads(d.pop("image_hashes")))
            out.append(d)
        return out

    def close(self) -> None:
        self._conn.close()

    # ---------------------------------------------------------------- rounds
    def add_rounds(self, multipliers: list[float], source: str) -> int:
        return len(self.add_records([{"multiplier": m} for m in multipliers], source))

    def add_records(self, records: list[dict[str, Any]], source: str) -> list[int]:
        """Insert rounds (multiplier, optional round_id / played_at) atomically; returns their row ids."""
        if source not in VALID_SOURCES:
            raise ValueError(f"source must be one of {VALID_SOURCES}")
        ts = _now()
        ids = [r.get("round_id") for r in records if r.get("round_id") is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate round IDs in the submitted data.")
        pks: list[int] = []
        with self._tx() as c:
            if ids:
                existing = set()
                for i in range(0, len(ids), 500):
                    chunk = ids[i:i + 500]
                    q = f"SELECT round_id FROM rounds WHERE round_id IN ({','.join('?' * len(chunk))})"
                    existing |= {r[0] for r in c.execute(q, chunk).fetchall()}
                if existing:
                    sample = ", ".join(sorted(existing)[:5])
                    raise ValueError(f"Round ID(s) already stored: {sample}. Nothing was added.")
            for r in records:
                cur = c.execute(
                    "INSERT INTO rounds (multiplier, source, created_at, round_id, played_at, verified) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (float(r["multiplier"]), source, ts, r.get("round_id"), r.get("played_at"),
                     1 if r.get("verified") else 0),
                )
                pks.append(int(cur.lastrowid))
        return pks

    def get_round_rows(self, include_synthetic: bool = True) -> list[tuple[int, float]]:
        """(row id, multiplier) in chronological (insertion) order."""
        q = "SELECT id, multiplier FROM rounds"
        if not include_synthetic:
            q += " WHERE source != 'synthetic'"
        with self._tx() as c:
            return [(r[0], r[1]) for r in c.execute(q + " ORDER BY id").fetchall()]

    def get_round(self, pk: int) -> dict[str, Any] | None:
        with self._tx() as c:
            r = c.execute("SELECT id, multiplier, source, created_at, round_id, played_at, verified FROM rounds "
                          "WHERE id = ?",
                          (pk,)).fetchone()
        return dict(r) if r else None

    def last_round(self, include_synthetic: bool = True) -> dict[str, Any] | None:
        q = "SELECT id, multiplier, source, created_at, round_id, played_at, verified FROM rounds"
        if not include_synthetic:
            q += " WHERE source != 'synthetic'"
        with self._tx() as c:
            r = c.execute(q + " ORDER BY id DESC LIMIT 1").fetchone()
        return dict(r) if r else None

    def latest_played_at(self) -> str | None:
        with self._tx() as c:
            r = c.execute("SELECT played_at FROM rounds WHERE played_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        return r[0] if r else None

    def get_multipliers(self, source: str | None = None) -> list[float]:
        """Multipliers in chronological (insertion) order."""
        with self._tx() as c:
            if source:
                rows = c.execute("SELECT multiplier FROM rounds WHERE source = ? ORDER BY id", (source,))
            else:
                rows = c.execute("SELECT multiplier FROM rounds ORDER BY id")
            return [r[0] for r in rows.fetchall()]

    def list_rounds(self, limit: int, offset: int, source: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT id, multiplier, source, created_at, round_id, played_at, verified FROM rounds"
        args: list[Any] = []
        if source:
            q += " WHERE source = ?"
            args.append(source)
        q += " ORDER BY id DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._tx() as c:
            return [dict(r) for r in c.execute(q, args).fetchall()]

    def count_rounds(self) -> dict[str, int]:
        with self._tx() as c:
            rows = c.execute("SELECT source, COUNT(*) FROM rounds GROUP BY source").fetchall()
        counts = {s: 0 for s in VALID_SOURCES}
        for s, n in rows:
            counts[s] = n
        counts["total"] = sum(counts[s] for s in VALID_SOURCES)
        return counts

    def delete_round(self, round_id: int) -> bool:
        with self._tx() as c:
            return c.execute("DELETE FROM rounds WHERE id = ?", (round_id,)).rowcount > 0

    def clear_rounds(self, source: str | None = None) -> int:
        with self._tx() as c:
            if source:
                return c.execute("DELETE FROM rounds WHERE source = ?", (source,)).rowcount
            return c.execute("DELETE FROM rounds").rowcount

    # -------------------------------------------------------------- settings
    def get_settings(self) -> dict[str, Any] | None:
        with self._tx() as c:
            row = c.execute("SELECT data FROM settings WHERE id = 1").fetchone()
        return json.loads(row[0]) if row else None

    def save_settings(self, data: dict[str, Any]) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO settings (id, data) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET data = excluded.data",
                (json.dumps(data),),
            )

    # ------------------------------------------------------------- key/value
    def get_kv(self, key: str) -> Any:
        with self._tx() as c:
            row = c.execute("SELECT data FROM app_kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_kv(self, key: str, data: Any) -> None:
        with self._tx() as c:
            c.execute("INSERT INTO app_kv (key, data) VALUES (?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET data = excluded.data", (key, json.dumps(data)))

    # ------------------------------------------------------------- estimates
    def create_estimate(self, based_on_pk: int, n_history: int, payload: dict) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO estimates (created_at, based_on_pk, n_history, status, payload) VALUES (?, ?, ?, 'pending', ?)",
                (_now(), based_on_pk, n_history, json.dumps(payload)))
            return int(cur.lastrowid)

    def pending_estimate(self) -> dict[str, Any] | None:
        with self._tx() as c:
            r = c.execute("SELECT * FROM estimates WHERE status = 'pending' ORDER BY id DESC LIMIT 1").fetchone()
        return self._estimate_row(r) if r else None

    def void_pending(self, reason: str) -> int:
        with self._tx() as c:
            return c.execute("UPDATE estimates SET status = 'void', void_reason = ?, resolved_at = ? "
                             "WHERE status = 'pending'", (reason, _now())).rowcount

    def resolve_estimate(self, est_id: int, round_pk: int, actual: float, evaluation: dict) -> None:
        with self._tx() as c:
            c.execute("UPDATE estimates SET status = 'resolved', resolved_round_pk = ?, actual = ?, evaluation = ?, "
                      "resolved_at = ? WHERE id = ? AND status = 'pending'",
                      (round_pk, actual, json.dumps(evaluation), _now(), est_id))

    def resolved_estimates(self, limit: int | None = None, with_payload: bool = False) -> list[dict[str, Any]]:
        """Resolved estimates, newest first."""
        cols = "*" if with_payload else ("id, created_at, based_on_pk, n_history, status, resolved_round_pk, actual, "
                                         "evaluation, resolved_at, void_reason")
        q = f"SELECT {cols} FROM estimates WHERE status = 'resolved' ORDER BY id DESC"
        args: list[Any] = []
        if limit:
            q += " LIMIT ?"
            args.append(limit)
        with self._tx() as c:
            return [self._estimate_row(r) for r in c.execute(q, args).fetchall()]

    def estimate_counts(self) -> dict[str, int]:
        with self._tx() as c:
            rows = c.execute("SELECT status, COUNT(*) FROM estimates GROUP BY status").fetchall()
        out = {"pending": 0, "resolved": 0, "void": 0}
        out.update({s: n for s, n in rows})
        return out

    def clear_estimates(self) -> int:
        with self._tx() as c:
            return c.execute("DELETE FROM estimates").rowcount

    @staticmethod
    def _estimate_row(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        for k in ("payload", "evaluation"):
            if d.get(k):
                d[k] = json.loads(d[k])
        return d

    # ------------------------------------------------------- simulation runs
    def save_run(self, kind: str, label: str, config: dict, summary: dict) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO simulation_runs (kind, label, config, summary, created_at) VALUES (?, ?, ?, ?, ?)",
                (kind, label, json.dumps(config), json.dumps(summary), _now()),
            )
            return int(cur.lastrowid)

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._tx() as c:
            rows = c.execute(
                "SELECT id, kind, label, config, summary, created_at FROM simulation_runs "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._run_row(r) for r in rows]

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        with self._tx() as c:
            r = c.execute(
                "SELECT id, kind, label, config, summary, created_at FROM simulation_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return self._run_row(r) if r else None

    def delete_run(self, run_id: int) -> bool:
        with self._tx() as c:
            return c.execute("DELETE FROM simulation_runs WHERE id = ?", (run_id,)).rowcount > 0

    @staticmethod
    def _run_row(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        d["config"] = json.loads(d["config"])
        d["summary"] = json.loads(d["summary"])
        return d
