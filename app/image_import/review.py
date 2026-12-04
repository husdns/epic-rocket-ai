"""Server-side validation of the user-reviewed rows, before anything is saved.

The browser sends the rows in chronological order (oldest first), after the user has confirmed the order.
The same checks run on "check" and on "confirm", so the server never relies on the browser.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from ..csv_import import validate_round_id
from ..db import Database
from .extract import BLOCKING, REVIEW

OVERLAP_MIN = 3          # equal consecutive values needed to call an overlap a possible duplicate
DB_TAIL = 200            # stored rounds compared against the start of a new batch
DATE_RX = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RX = re.compile(r"^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$")

MESSAGES = {
    "missing_multiplier": "Enter the final multiplier (it could not be read).",
    "invalid_multiplier": "The multiplier must be a number from 1.00 to 1,000,000.",
    "needs_review": "This value rests on an OCR guess. Correct it, or tick 'checked' after comparing it with the screenshot.",
    "invalid_round_id": "Round IDs may contain letters, digits and _ - : # . (max 64).",
    "duplicate_stored": "This round ID is already stored. Exclude the row.",
    "duplicate_in_batch": "This round ID appears earlier in this batch. Exclude one of the rows.",
    "possible_duplicate": "These values repeat the end of the previous screenshot (overlapping screenshots?). "
                          "Exclude them, or tick 'checked' if they really are new rounds.",
    "possible_duplicate_stored": "These values repeat the most recently stored rounds. Exclude them, or tick "
                                 "'checked' if they really are new rounds.",
    "invalid_date": "The date must be a real date (YYYY-MM-DD).",
    "invalid_time": "The time must be HH:MM or HH:MM:SS.",
    "future_time": "This timestamp is in the future.",
    "time_without_date": "Only a time is known. No timestamp will be stored unless you add the date.",
    "date_without_time": "Only a date is known. No timestamp will be stored unless you add the time.",
    "out_of_order": "This timestamp is earlier than the previous row's. Check the order.",
    "older_than_stored": "Earlier than the newest stored round. It will still be appended after it, which "
                         "affects order-based statistics such as streaks.",
}


def _issue(code: str, severity: str = "error") -> dict[str, str]:
    return {"code": code, "severity": severity, "message": MESSAGES[code]}


def _played_at(date: str | None, time: str | None, offset_min: int) -> tuple[str | None, list[dict]]:
    issues: list[dict] = []
    d = (date or "").strip()
    t = (time or "").strip()
    if d:
        try:
            if not DATE_RX.match(d):
                raise ValueError
            datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            return None, [_issue("invalid_date")]
    if t and not TIME_RX.match(t):
        return None, [_issue("invalid_time")]
    if d and t:
        local = datetime.strptime(f"{d}T{t if len(t) == 8 else t + ':00'}", "%Y-%m-%dT%H:%M:%S")
        utc = (local - timedelta(minutes=offset_min)).replace(tzinfo=timezone.utc)
        if utc > datetime.now(timezone.utc) + timedelta(minutes=10):
            return None, [_issue("future_time")]
        return utc.isoformat(timespec="seconds"), issues          # same "+00:00" form as stored rounds
    if t:
        issues.append(_issue("time_without_date", "warning"))
    elif d:
        issues.append(_issue("date_without_time", "warning"))
    return None, issues


def _overlap(prev: list[float], nxt: list[float]) -> int:
    """Longest L >= OVERLAP_MIN with prev[-L:] == nxt[:L]."""
    for n in range(min(len(prev), len(nxt)), OVERLAP_MIN - 1, -1):
        if prev[-n:] == nxt[:n]:
            return n
    return 0


def validate(db: Database, rows: list[dict[str, Any]], order_confirmed: bool, offset_min: int,
             image_hashes: list[str]) -> dict[str, Any]:
    out: list[dict[str, Any]] = []
    for r in rows:
        issues: list[dict] = []
        m = r.get("multiplier")
        if m is None:
            issues.append(_issue("missing_multiplier"))
        elif not isinstance(m, (int, float)) or isinstance(m, bool) or not math.isfinite(m) or not 1.0 <= m <= 1e6:
            issues.append(_issue("invalid_multiplier"))
        flags = set(r.get("flags") or [])
        if flags & (BLOCKING | REVIEW) and not (r.get("edited") or r.get("reviewed")):
            issues.append(_issue("needs_review"))
        rid = (r.get("round_id") or "").strip() or None
        if rid:
            try:
                rid = validate_round_id(rid)
            except ValueError:
                issues.append(_issue("invalid_round_id"))
                rid = None
        played_at, ts_issues = _played_at(r.get("date"), r.get("time"), offset_min)
        issues += ts_issues
        out.append({"key": r.get("key"), "include": bool(r.get("include")), "round_id": rid,
                    "multiplier": round(float(m), 4) if isinstance(m, (int, float)) and not isinstance(m, bool)
                    and math.isfinite(m) else None,
                    "played_at": played_at, "image_index": r.get("image_index"),
                    "reviewed": bool(r.get("reviewed")), "issues": issues})

    inc = [o for o in out if o["include"]]
    # --- duplicates by round ID (always blocking)
    ids = [o["round_id"] for o in inc if o["round_id"]]
    stored = db.existing_round_ids(ids) if ids else set()
    seen: set[str] = set()
    for o in inc:
        rid = o["round_id"]
        if not rid:
            continue
        if rid in stored:
            o["issues"].append(_issue("duplicate_stored"))
        elif rid in seen:
            o["issues"].append(_issue("duplicate_in_batch"))
        seen.add(rid)
    # --- possible duplicates without IDs: overlapping screenshots, or a repeat of the latest stored rounds
    def vals(lst: list[dict]) -> list[float | None]:
        return [o["multiplier"] for o in lst]
    groups: list[list[dict]] = []
    for o in inc:
        if groups and groups[-1][0]["image_index"] == o["image_index"]:
            groups[-1].append(o)
        else:
            groups.append([o])
    for a, b in zip(groups, groups[1:]):
        n = _overlap(vals(a), vals(b))
        for o in b[:n]:
            if not o["round_id"] and not o["reviewed"]:
                o["issues"].append(_issue("possible_duplicate"))
    tail = [r["multiplier"] for r in db.list_recent_real(DB_TAIL)]
    n = _overlap(tail, vals(inc))
    for o in inc[:n]:
        if not o["round_id"] and not o["reviewed"]:
            o["issues"].append(_issue("possible_duplicate_stored"))
    # --- chronology (warnings)
    latest = db.latest_played_at()
    last_ts = None
    for o in inc:
        ts = o["played_at"]
        if not ts:
            continue
        if last_ts and ts < last_ts:
            o["issues"].append(_issue("out_of_order", "warning"))
        if latest and ts < latest:
            o["issues"].append(_issue("older_than_stored", "warning"))
        last_ts = ts

    batch: list[dict[str, str]] = []
    if len(inc) > 1 and not order_confirmed:
        batch.append({"code": "order_not_confirmed", "severity": "error",
                      "message": "Confirm whether each screenshot lists rounds newest-first or oldest-first, and "
                                 "that the screenshots are arranged from oldest to newest."})
    if not inc:
        batch.append({"code": "nothing_selected", "severity": "error", "message": "No rows are selected for saving."})
    reused = db.imported_image_hashes(image_hashes)
    if reused:
        batch.append({"code": "image_already_imported", "severity": "warning",
                      "message": f"{len(reused)} of these screenshots were already imported before. Their rounds "
                                 "are probably stored already."})
    for o in out:
        o["status"] = ("excluded" if not o["include"] else
                       "error" if any(i["severity"] == "error" for i in o["issues"]) else "ready")
    errors = sum(o["status"] == "error" for o in out) + sum(b["severity"] == "error" for b in batch)
    return {
        "ok": errors == 0,
        "rows": out,
        "batch_issues": batch,
        "summary": {"rows": len(out), "selected": len(inc), "ready": sum(o["status"] == "ready" for o in out),
                    "errors": sum(o["status"] == "error" for o in out), "excluded": len(out) - len(inc),
                    "with_round_id": sum(1 for o in inc if o["round_id"]),
                    "with_timestamp": sum(1 for o in inc if o["played_at"])},
    }
