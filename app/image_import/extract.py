"""Turn OCR tokens from a Rocket screenshot into round candidates for human review.

Principles
----------
* Nothing is invented. A value is reported only if it was read from the image. Missing round IDs,
  dates and times stay empty.
* Every guess is visible. Character fixes (O->0), merged text, missing decimal points and low
  confidence each produce a flag, and the row must be checked by the user before it can be saved.
* A multiplier is only recognised with an explicit "x" marker (2.37x, x2.37, 2.37×). Other numbers on
  the screen, such as balances, bets or usernames, are ignored and never returned.
* Reading order is top-to-bottom, then left-to-right. Whether that is newest-first or oldest-first
  depends on the game's layout, so the user must confirm the order before saving.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from typing import Any

from .ocr import Token

MIN_CONF_OK = 0.65          # below: "low_confidence" (must be checked); RapidOCR scores clean text ~0.7-0.9
MIN_CONF_READABLE = 0.40    # below: treated as unreadable (value withheld, shown only as a suggestion)
LIVE_HEIGHT_RATIO = 1.8     # text this much taller than the typical multiplier: probably the round in flight

# --- flags -----------------------------------------------------------------------------------------
# blocking: no usable value; the user must type or pick one
BLOCKING = {"unreadable", "ambiguous_separator", "below_one", "above_max"}
# review: a value exists but rests on a guess; the user must confirm or correct it
REVIEW = {"low_confidence", "ocr_chars_corrected", "no_decimal_point", "unusual_precision", "merged_text",
          "ambiguous_date", "possibly_live_round"}

FLAG_TEXT = {
    "unreadable": "The multiplier could not be read. Enter it manually.",
    "ambiguous_separator": "A space or gap splits the number; the decimal point is unclear. Choose or type the value.",
    "below_one": "Read as less than 1.00x, which is impossible. Correct the value.",
    "above_max": "Read as more than 1,000,000x. Correct the value.",
    "low_confidence": "The OCR engine was not confident about this text. Check it against the screenshot.",
    "ocr_chars_corrected": "Look-alike characters were converted (for example O to 0 or l to 1). Check the value.",
    "no_decimal_point": "No decimal point was visible. Check whether the value is correct.",
    "unusual_precision": "More than two decimals were read. Check the value.",
    "merged_text": "The round ID and time were read as one piece of text, so the split between them is uncertain.",
    "ambiguous_date": "The date could be day/month or month/day. Enter the correct date.",
    "possibly_live_round": "Much larger than the other multipliers: probably the round in progress, not a "
                           "completed round. Excluded unless you include it.",
}

_X = "xX×хХ"                 # Latin x, multiplication sign, Cyrillic х
_LOOKALIKE = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "i": "1",
                            "!": "1", "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2"})
MULT_RE = re.compile(rf"^(?:[{_X}]\s?(?P<a>[^\s{_X}][^{_X}]*?)|(?P<b>[^{_X}]*?[^\s{_X}])\s?[{_X}])$")
NUM_CHARS = re.compile(r"^[0-9OoDQIl|i!SsBZz]+(?:[.,][0-9OoDQIl|i!SsBZz]+)?$")
SPLIT_NUM = re.compile(r"^(\d+)\s+(\d{1,2})$")
ID_LABEL = re.compile(r"(?:#|№|\b(?:round|game|id|раунд|игра|جولة|رقم)\s*[:#№]?\s*)\s?(?P<id>\d{3,12})", re.I)
ID_TIME_GLUED = re.compile(r"#\s?(?P<id>\d{3,12}?)(?P<time>(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)(?!\d)")
TIME_RE = re.compile(r"(?<![\d:])(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?::(?P<s>[0-5]\d))?(?![\d:])")
DATE_ISO = re.compile(r"(?<!\d)(?P<y>20\d{2})-(?P<mo>[01]\d)-(?P<d>[0-3]\d)(?!\d)")
DATE_DOT = re.compile(r"(?<!\d)(?P<d>[0-3]?\d)\.(?P<mo>[01]?\d)\.(?P<y>20\d{2})(?!\d)")
DATE_SLASH = re.compile(r"(?<!\d)(?P<a>[0-3]?\d)/(?P<b>[0-3]?\d)/(?P<y>20\d{2})(?!\d)")


@dataclass
class Multiplier:
    value: float | None
    raw: str
    flags: list[str] = field(default_factory=list)
    suggestions: list[float] = field(default_factory=list)


def parse_multiplier(text: str, confidence: float = 1.0) -> Multiplier | None:
    """Return a Multiplier if the text is meant to be one (has an x marker), else None."""
    t = text.strip().replace(" ", " ")
    m = MULT_RE.match(t)
    if not m:
        return None
    core = (m.group("a") or m.group("b") or "").strip()
    if not re.search(r"\d", core):
        return None                                  # e.g. a word ending in x ("Box", "Max"), not a number
    out = Multiplier(None, t)
    split = SPLIT_NUM.match(core)
    if split:                                        # "1 25x": 1.25 or 125?  never decide for the user
        a, b = split.groups()
        out.flags.append("ambiguous_separator")
        out.suggestions = sorted({float(f"{a}.{b}"), float(a + b)})
        return out
    if not NUM_CHARS.match(core):
        out.flags.append("unreadable")
        return out
    fixed = core.translate(_LOOKALIKE)
    if fixed != core:
        out.flags.append("ocr_chars_corrected")
    fixed = fixed.replace(",", ".")
    try:
        value = float(fixed)
    except ValueError:
        out.flags.append("unreadable")
        return out
    if "." not in fixed:
        out.flags.append("no_decimal_point")
        if value >= 100:
            out.suggestions = [round(value / 100, 2)]
    elif len(fixed.split(".")[1]) > 2:
        out.flags.append("unusual_precision")
    if value < 1.0:
        out.flags.append("below_one")
        return out
    if value > 1_000_000:
        out.flags.append("above_max")
        return out
    if confidence < MIN_CONF_READABLE:
        out.flags.append("unreadable")
        out.suggestions = [round(value, 4)] + out.suggestions
        return out
    if confidence < MIN_CONF_OK:
        out.flags.append("low_confidence")
    out.value = round(value, 4)
    return out


@dataclass
class Meta:
    kind: str                     # "round_id" | "time" | "date"
    value: str
    token: Token
    flags: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)


def parse_meta(tok: Token) -> list[Meta]:
    """Round IDs, times and dates in one token (several can share a token)."""
    text = tok.text.strip()
    found: list[Meta] = []
    glued = ID_TIME_GLUED.search(text)
    if glued and not re.search(r"#\s?\d+\s+\d", text):
        found.append(Meta("round_id", glued.group("id"), tok, ["merged_text"]))
        found.append(Meta("time", _norm_time(glued.group("time")), tok, ["merged_text"]))
        text = text.replace(glued.group(0), " ")
    else:
        m = ID_LABEL.search(text)
        if m:
            found.append(Meta("round_id", m.group("id"), tok))
            text = text[:m.start()] + " " + text[m.end():]
    for rx in (DATE_ISO, DATE_DOT):
        m = rx.search(text)
        if m and _valid_date(int(m.group("y")), int(m.group("mo")), int(m.group("d"))):
            found.append(Meta("date", f"{m.group('y')}-{int(m.group('mo')):02d}-{int(m.group('d')):02d}", tok))
            text = text[:m.start()] + " " + text[m.end():]
            break
    else:
        m = DATE_SLASH.search(text)
        if m:
            a, b, y = int(m.group("a")), int(m.group("b")), int(m.group("y"))
            options = []
            if _valid_date(y, b, a):
                options.append(f"{y}-{b:02d}-{a:02d}")       # day/month
            if _valid_date(y, a, b):
                options.append(f"{y}-{a:02d}-{b:02d}")       # month/day
            options = sorted(set(options))
            if len(options) == 1:
                found.append(Meta("date", options[0], tok))
            elif options:
                found.append(Meta("date", "", tok, ["ambiguous_date"], options))
            text = text[:m.start()] + " " + text[m.end():]
    if not any(f.kind == "time" for f in found):
        m = TIME_RE.search(text)
        if m:
            found.append(Meta("time", _norm_time(m.group(0)), tok))
    return found


def _norm_time(t: str) -> str:
    parts = t.split(":")
    return ":".join(p.zfill(2) for p in parts)


def _valid_date(y: int, mo: int, d: int) -> bool:
    import datetime
    try:
        datetime.date(y, mo, d)
        return True
    except ValueError:
        return False


# --------------------------------------------------------------------------- association + layout
def _same_row(a: Token, b: Token) -> bool:
    return abs(a.cy - b.cy) <= 0.6 * max(a.height, b.height)


def _stacked(m: Token, t: Token) -> bool:
    """t is directly above or below m (overlapping columns, small vertical gap)."""
    overlap = min(m.box[2], t.box[2]) - max(m.box[0], t.box[0])
    if overlap <= 0:
        return False
    gap = max(t.box[1] - m.box[3], m.box[1] - t.box[3], 0)
    return gap <= 2.0 * m.height


def _dist(a: Token, b: Token) -> float:
    return ((a.cx - b.cx) ** 2 + (a.cy - b.cy) ** 2) ** 0.5


def _assign(mults: list[Token], metas: list[Meta]) -> tuple[dict[int, dict[str, Meta]], list[Meta]]:
    """Attach each round ID / time / date to at most one multiplier, only when the layout makes it unambiguous."""
    assigned: dict[int, dict[str, Meta]] = {i: {} for i in range(len(mults))}
    leftovers: list[Meta] = []
    for meta in metas:
        stacked = [i for i, m in enumerate(mults) if _stacked(m, meta.token)]
        row = [i for i, m in enumerate(mults) if _same_row(m, meta.token)]
        if stacked:
            cands = stacked
        elif len(row) == 1:              # e.g. a table row: ID | time | multiplier
            cands = row
        else:                            # several multipliers share the row (a strip of chips): ambiguous
            leftovers.append(meta)
            continue
        best = min(cands, key=lambda i: _dist(mults[i], meta.token))
        prev = assigned[best].get(meta.kind)
        if prev is None:
            assigned[best][meta.kind] = meta
        elif _dist(mults[best], meta.token) < _dist(mults[best], prev.token):
            leftovers.append(prev)
            assigned[best][meta.kind] = meta
        else:
            leftovers.append(meta)
    return assigned, leftovers


def _reading_order(tokens: list[Token]) -> list[int]:
    idx = sorted(range(len(tokens)), key=lambda i: (tokens[i].cy, tokens[i].cx))
    rows: list[list[int]] = []
    for i in idx:
        if rows and _same_row(tokens[rows[-1][0]], tokens[i]):
            rows[-1].append(i)
        else:
            rows.append([i])
    return [i for r in rows for i in sorted(r, key=lambda j: tokens[j].cx)]


def extract(tokens: list[Token], width: int, height: int) -> dict[str, Any]:
    """Build review items for one screenshot. Text that is not a round field is dropped."""
    mult_tokens: list[Token] = []
    parsed: list[Multiplier] = []
    metas: list[Meta] = []
    for tok in tokens:
        pm = parse_multiplier(tok.text, tok.confidence)
        if pm is not None:
            mult_tokens.append(tok)
            parsed.append(pm)
        else:
            metas.extend(parse_meta(tok))
    heights = [t.height for t in mult_tokens]
    typical = statistics.median(heights) if len(heights) >= 3 else None
    assigned, leftovers = _assign(mult_tokens, metas)
    items = []
    for i in _reading_order(mult_tokens):
        tok, pm = mult_tokens[i], parsed[i]
        flags = list(pm.flags)
        if typical and tok.height >= LIVE_HEIGHT_RATIO * typical:
            flags.append("possibly_live_round")
        a = assigned[i]
        rid, tm, dt = a.get("round_id"), a.get("time"), a.get("date")
        for meta in (rid, tm, dt):
            if meta:
                flags.extend(f for f in meta.flags if f not in flags)
        items.append({
            "multiplier": pm.value,
            "raw_text": pm.raw,
            "confidence": round(tok.confidence, 3),
            "suggestions": pm.suggestions,
            "round_id": rid.value if rid else None,
            "time": tm.value if tm else None,
            "date": (dt.value or None) if dt else None,
            "date_options": dt.suggestions if dt else [],
            "flags": flags,
            "status": status_of(flags, pm.value),
            "include": "possibly_live_round" not in flags,
            "box": [round(tok.box[0] / width, 4), round(tok.box[1] / height, 4),
                    round(tok.box[2] / width, 4), round(tok.box[3] / height, 4)],
        })
    return {
        "items": items,
        # round IDs / times found on the image but not attached to a specific multiplier
        "unassigned": {k: sorted({m.value for m in leftovers if m.kind == k and m.value})
                       for k in ("round_id", "time", "date")},
        "text_pieces_ignored": len(tokens) - len(mult_tokens) - len({id(m.token) for m in metas}),
    }


def status_of(flags: list[str], value: float | None) -> str:
    if value is None or any(f in BLOCKING for f in flags):
        return "needs_value"
    if any(f in REVIEW for f in flags):
        return "needs_review"
    return "ok"
