"""Parse user-supplied CSV / plain-text multiplier history."""

from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime, timezone
from typing import Any

MULTIPLIER_NAMES = ("multiplier", "crash", "result", "coefficient", "x", "value")
ROUND_ID_NAMES = ("round_id", "round", "id", "game_id", "round id", "game")
TIME_NAMES = ("played_at", "timestamp", "time", "date", "datetime", "finished_at", "created_at")
ROUND_ID_RE = re.compile(r"^[A-Za-z0-9_\-:#.]{1,64}$")


def _to_float(cell: str) -> float | None:
    # decimal commas ("2,35") only survive when the delimiter is ';' or tab
    s = cell.strip().lower().rstrip("x").strip().replace(",", ".")
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def normalize_timestamp(value: str | datetime) -> str:
    """ISO-8601 in UTC (naive input is assumed to be UTC). Unix seconds/milliseconds are accepted."""
    if isinstance(value, datetime):
        dt = value
    else:
        s = value.strip()
        if re.fullmatch(r"\d{9,13}(\.\d+)?", s):
            n = float(s)
            dt = datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc)
        else:
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"'{s[:30]}' is not an ISO-8601 timestamp") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def validate_round_id(rid: str) -> str:
    rid = rid.strip()
    if not ROUND_ID_RE.match(rid):
        raise ValueError(f"round ID '{rid[:30]}' must be 1-64 characters: letters, digits, _ - : # .")
    return rid


def parse_records(text: str, max_rows: int = 100_000) -> list[dict[str, Any]]:
    """Return rows ``{"multiplier", "round_id", "played_at"}`` in file order.

    Accepted formats:
      * one value per line ("2.35", "2.35x")
      * comma/semicolon/tab separated, optionally with a header row. Columns named
        multiplier/crash/result/..., round_id/round/id/... and played_at/timestamp/time/...
        are recognised; without a known multiplier header the last column is used.
    If every row has a timestamp the rows are sorted by it (stable). Raises
    ValueError listing offending lines if any row is invalid; nothing is imported then.
    """
    text = text.strip().lstrip("﻿")
    if not text:
        raise ValueError("The file is empty.")
    sample = text[:2048]
    delimiter = ","
    for d in (";", "\t", ","):
        if d in sample:
            delimiter = d
            break
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
    col, id_col, time_col, start = -1, None, None, 0
    if rows and all(_to_float(c) is None for c in rows[0]):
        start = 1
        header = [c.strip().lower() for c in rows[0]]
        for i, h in enumerate(header):
            if h in MULTIPLIER_NAMES and col == -1:
                col = i
            elif h in ROUND_ID_NAMES and id_col is None:
                id_col = i
            elif h in TIME_NAMES and time_col is None:
                time_col = i
    out: list[dict[str, Any]] = []
    errors: list[str] = []
    for line_no, r in enumerate(rows[start:], start=start + 1):
        cell = r[col] if -len(r) <= col < len(r) else ""
        v = _to_float(cell)
        rec: dict[str, Any] = {"multiplier": None, "round_id": None, "played_at": None}
        try:
            if v is None:
                raise ValueError(f"'{cell.strip()[:30]}' is not a number")
            if v < 1.0:
                raise ValueError(f"{v} is below 1.00x")
            if v > 1_000_000:
                raise ValueError(f"{v} is unrealistically large")
            rec["multiplier"] = round(v, 4)
            if id_col is not None and id_col < len(r) and r[id_col].strip():
                rec["round_id"] = validate_round_id(r[id_col])
            if time_col is not None and time_col < len(r) and r[time_col].strip():
                rec["played_at"] = normalize_timestamp(r[time_col])
            out.append(rec)
        except ValueError as exc:
            errors.append(f"line {line_no}: {exc}")
        if len(errors) >= 10:
            break
    if errors:
        raise ValueError("Invalid rows - nothing imported. " + "; ".join(errors))
    if not out:
        raise ValueError("No multipliers found in the file.")
    if len(out) > max_rows:
        raise ValueError(f"Too many rows ({len(out)}); the limit per import is {max_rows}.")
    if all(r["played_at"] for r in out):
        out.sort(key=lambda r: r["played_at"])
    return out


def parse_multipliers(text: str, max_rows: int = 100_000) -> list[float]:
    return [r["multiplier"] for r in parse_records(text, max_rows)]
