"""Synchronise results from an operator-authorised feed into SQLite and the estimation engine.

This is the *game-data source*, and it is independent of Telegram account authentication. Logging in with
Telegram never makes results available or "verified". A round is marked verified only when the feed
response carried a valid ``X-Feed-Signature`` HMAC from the operator's shared secret, which establishes
the response's source (a holder of that secret) and its integrity (unchanged in transit).
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any, Callable

from ..db import Database
from . import feed as feed_mod
from .config import IntegrationSettings

log = logging.getLogger("epic_rocket.sync")

LIVE_BATCH_MAX = 20   # newer rounds are ingested one by one (each scores + re-estimates); older backlog in bulk

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger       TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,
    fetched       INTEGER NOT NULL DEFAULT 0,
    new_rounds    INTEGER NOT NULL DEFAULT 0,
    bulk_rounds   INTEGER NOT NULL DEFAULT 0,
    skipped       INTEGER NOT NULL DEFAULT 0,
    estimates_scored INTEGER NOT NULL DEFAULT 0,
    verified      INTEGER NOT NULL DEFAULT 0,
    signature     TEXT,
    error         TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SyncBusy(Exception):
    pass


class SyncService:
    def __init__(self, db: Database, settings: IntegrationSettings,
                 ingest: Callable[[dict[str, Any]], dict[str, Any]],
                 bulk_add: Callable[[list[dict[str, Any]]], None]) -> None:
        self.db = db
        self.settings = settings
        self.ingest = ingest
        self.bulk_add = bulk_add
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        with db.transaction() as c:
            c.executescript(SCHEMA)

    # ------------------------------------------------------------- run
    def run(self, trigger: str) -> dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            raise SyncBusy("A synchronisation is already running.")
        try:
            return self._run(trigger)
        finally:
            self._lock.release()

    def _run(self, trigger: str) -> dict[str, Any]:
        run: dict[str, Any] = {"trigger": trigger, "started_at": _now(), "status": "error", "fetched": 0,
                               "new_rounds": 0, "bulk_rounds": 0, "skipped": 0, "estimates_scored": 0,
                               "verified": 0, "signature": None, "error": None}
        try:
            res = feed_mod.fetch(self.settings)
            run["fetched"] = len(res.rounds)
            run["signature"] = res.signature
            run["verified"] = 1 if res.verified else 0
            existing = self.db.existing_round_ids([r["round_id"] for r in res.rounds]) if res.rounds else set()
            new = [r for r in res.rounds if r["round_id"] not in existing]
            latest = self.db.latest_played_at()
            in_order = [r for r in new if not latest or r["played_at"] >= latest]
            run["skipped"] = len(new) - len(in_order)
            for r in in_order:
                r["verified"] = res.verified
            live = in_order
            if len(in_order) > LIVE_BATCH_MAX:
                self.bulk_add(in_order[:-1])
                run["bulk_rounds"] = len(in_order) - 1
                live = in_order[-1:]
            for r in live:
                out = self.ingest(r)
                if out.get("resolved_estimate"):
                    run["estimates_scored"] += 1
            run["new_rounds"] = len(in_order)
            run["status"] = "ok"
        except feed_mod.FeedError as exc:
            run["error"] = str(exc)
        except ValueError as exc:      # e.g. a race with manual entry (duplicate ID / order)
            run["error"] = f"Could not store feed rounds: {exc}"
        except Exception:              # never leak internals; log them server-side
            log.exception("feed sync failed")
            run["error"] = "Unexpected error during synchronisation (see server log)."
        run["finished_at"] = _now()
        with self.db.transaction() as c:
            cur = c.execute(
                "INSERT INTO sync_runs (trigger, started_at, finished_at, status, fetched, new_rounds, bulk_rounds, "
                "skipped, estimates_scored, verified, signature, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (run["trigger"], run["started_at"], run["finished_at"], run["status"], run["fetched"],
                 run["new_rounds"], run["bulk_rounds"], run["skipped"], run["estimates_scored"], run["verified"],
                 run["signature"], run["error"]))
            run["id"] = cur.lastrowid
        return run

    # ---------------------------------------------------------- status
    def runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.db.transaction() as c:
            return [dict(r) for r in c.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?", (limit,))]

    def status(self) -> dict[str, Any]:
        """Accurate game-data status. "Receiving" is claimed only when the last sync succeeded recently AND the
        authorised feed has actually delivered rounds; "verified" only for signature-checked rounds."""
        s = self.settings
        with self.db.transaction() as c:
            last = c.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
            last_ok = c.execute("SELECT * FROM sync_runs WHERE status = 'ok' ORDER BY id DESC LIMIT 1").fetchone()
            last_data = c.execute("SELECT * FROM sync_runs WHERE status = 'ok' AND fetched > 0 "
                                  "ORDER BY id DESC LIMIT 1").fetchone()
            totals = c.execute("SELECT COUNT(*), COALESCE(SUM(verified), 0) FROM rounds WHERE source = 'feed'").fetchone()
            latest = c.execute("SELECT id, round_id, multiplier, played_at, verified, created_at FROM rounds "
                               "WHERE source = 'feed' ORDER BY id DESC LIMIT 1").fetchone()
        feed_rounds, verified_rounds = int(totals[0]), int(totals[1])
        window = max(3 * s.feed_poll_seconds, 900)
        recent = bool(last_data and _age(last_data["finished_at"]) <= window)
        last_failed = bool(last and last["status"] != "ok")
        receiving = bool(s.feed_configured and recent and not last_failed and feed_rounds)
        if not s.feed_configured:
            state, text = "not_available", (
                "No game-data source is connected. Epic Gift publishes no API or feed for Rocket results, and no "
                "operator-authorised feed is configured (EPIC_FEED_URL). Use manual entry or CSV import.")
        elif last_failed:
            state, text = "error", (f"The last synchronisation failed: {last['error']} No game data is being "
                                    "received." + (f" {feed_rounds} earlier feed rounds remain stored." if feed_rounds else ""))
        elif last_data is None:
            state, text = "awaiting_data", (
                "An authorised feed is configured, but it has not delivered any rounds yet. No game data is being "
                "received, so the game-data source is not shown as connected.")
        elif not recent:
            state, text = "stale", (
                f"The feed last delivered rounds at {last_data['finished_at']}, more than {window // 60} minutes ago. "
                "No game data is being received right now.")
        elif last_data["verified"]:
            state, text = "receiving_verified", (
                f"Receiving game data from the authorised feed. {verified_rounds} rounds are verified because each "
                "response carried a valid X-Feed-Signature (HMAC-SHA256 with the operator's shared secret). "
                "Verification comes from the feed signature, not from Telegram login.")
        else:
            state, text = "receiving_unverified", (
                f"Receiving game data from the configured feed, but its responses are not signed "
                "(EPIC_FEED_HMAC_SECRET is not set), so their source and integrity cannot be established. "
                f"{feed_rounds} feed rounds are stored and marked unverified.")
        return {
            "state": state,
            "text": text,
            "game_data_connected": receiving,
            "feed_configured": s.feed_configured,
            "feed_problems": [] if s.feed_configured else s.feed_problems(),
            "feed_host": _host(s.feed_url) if s.feed_url else None,
            "signature_required": bool(s.feed_hmac_secret),
            "poll_seconds": s.feed_poll_seconds,
            "polling_active": bool(self._thread and self._thread.is_alive()),
            "last_run": dict(last) if last else None,
            "last_success_at": last_ok["finished_at"] if last_ok else None,
            "last_data_at": last_data["finished_at"] if last_data else None,
            "feed_rounds": feed_rounds,
            "verified_rounds": verified_rounds,
            "latest_round": dict(latest) if latest else None,
            "verification_basis": "X-Feed-Signature HMAC-SHA256 over the raw response body"
                                  if s.feed_hmac_secret else None,
        }

    # ---------------------------------------------------------- poller
    def start(self) -> None:
        if not (self.settings.feed_configured and self.settings.feed_poll_seconds):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="epic-feed-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.wait(self.settings.feed_poll_seconds):
            try:
                self.run("poll")
            except SyncBusy:
                pass
            except Exception:
                log.exception("feed poll failed")


def _age(iso: str) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def _host(url: str) -> str:
    from urllib.parse import urlsplit
    return urlsplit(url).netloc

