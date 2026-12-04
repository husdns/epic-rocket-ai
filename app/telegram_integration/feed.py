"""Client for an operator-authorised Rocket results feed.

No Epic Gift endpoint is assumed or hard-coded. Epic Gift has not published one. This
client only talks to the URL you configure in EPIC_FEED_URL, for example an official
export the operator gives you permission to use.

Expected response (EPIC ROCKET AI feed format v1), JSON:

    {"rounds": [{"round_id": "123456", "multiplier": 2.37, "played_at": "2026-12-04T18:30:00Z"}, ...]}

(a bare JSON list of the same objects is also accepted). Request:

    GET EPIC_FEED_URL
    Authorization: Bearer EPIC_FEED_TOKEN        (if set)
    Accept: application/json

Verification: if EPIC_FEED_HMAC_SECRET is set, the response must carry
``X-Feed-Signature: sha256=<hex HMAC-SHA256(secret, raw body)>``. If the signature is
missing or wrong the whole response is rejected. Rounds are marked *verified* only
when the signature checks out.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from ..csv_import import normalize_timestamp, validate_round_id
from .config import IntegrationSettings

MAX_BYTES = 5_000_000
MAX_ROUNDS = 100_000
SIGNATURE_HEADER = "X-Feed-Signature"
USER_AGENT = "EPIC-ROCKET-AI-feed-client/1.0"


class FeedError(Exception):
    """A feed problem whose message is safe to show (never contains secrets)."""


@dataclass
class FeedResult:
    rounds: list[dict[str, Any]]
    verified: bool
    signature: str                      # "valid" | "not_configured"
    raw_count: int
    warnings: list[str] = field(default_factory=list)


def signature_for(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def check_signature(body: bytes, header: str | None, secret: str) -> str:
    if not secret:
        return "not_configured"
    if not header:
        raise FeedError(f"The feed response has no {SIGNATURE_HEADER} header; it was rejected.")
    if not hmac.compare_digest(signature_for(body, secret), header.strip()):
        raise FeedError("The feed signature is invalid; the response was rejected.")
    return "valid"


def parse_rounds(payload: Any) -> tuple[list[dict[str, Any]], list[str]]:
    items = payload.get("rounds") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise FeedError("The feed response must be a JSON object with a 'rounds' list (or a JSON list).")
    if len(items) > MAX_ROUNDS:
        raise FeedError(f"The feed returned {len(items)} rounds; the limit is {MAX_ROUNDS}.")
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[str] = set()
    for i, it in enumerate(items):
        try:
            if not isinstance(it, dict):
                raise ValueError("not an object")
            if it.get("round_id") in (None, ""):
                raise ValueError("round_id is required")
            rid = validate_round_id(str(it["round_id"]))
            m = it.get("multiplier")
            if isinstance(m, bool) or not isinstance(m, (int, float)) or not math.isfinite(m) or not 1.0 <= m <= 1e6:
                raise ValueError("multiplier must be a number between 1 and 1000000")
            if not it.get("played_at"):
                raise ValueError("played_at is required")
            ts = normalize_timestamp(str(it["played_at"]))
            if rid in seen:
                raise ValueError(f"duplicate round_id {rid}")
            seen.add(rid)
            rows.append({"round_id": rid, "multiplier": round(float(m), 4), "played_at": ts})
        except ValueError as exc:
            errors.append(f"item {i}: {exc}")
        if len(errors) >= 10:
            break
    if errors:
        raise FeedError("Invalid feed data - nothing imported. " + "; ".join(errors))
    rows.sort(key=lambda r: (r["played_at"], r["round_id"]))
    return rows, []


def fetch(settings: IntegrationSettings) -> FeedResult:
    problems = settings.feed_problems()
    if problems:
        raise FeedError(" ".join(problems))
    req = urllib.request.Request(settings.feed_url, method="GET",
                                 headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    if settings.feed_token:
        req.add_header("Authorization", f"Bearer {settings.feed_token}")
    try:
        with urllib.request.urlopen(req, timeout=settings.feed_timeout) as resp:  # noqa: S310 (scheme checked)
            if resp.status != 200:
                raise FeedError(f"The feed answered HTTP {resp.status}.")
            body = resp.read(MAX_BYTES + 1)
            sig_header = resp.headers.get(SIGNATURE_HEADER)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise FeedError(f"The feed refused access (HTTP {exc.code}); check EPIC_FEED_TOKEN.") from None
        raise FeedError(f"The feed answered HTTP {exc.code}.") from None
    except urllib.error.URLError as exc:
        raise FeedError(f"Could not reach the feed: {type(exc.reason).__name__ if not isinstance(exc.reason, str) else exc.reason}.") from None
    except TimeoutError:
        raise FeedError("The feed did not answer in time.") from None
    if len(body) > MAX_BYTES:
        raise FeedError("The feed response is larger than 5 MB.")
    signature = check_signature(body, sig_header, settings.feed_hmac_secret)
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise FeedError("The feed response is not valid JSON.") from None
    rows, warnings = parse_rounds(payload)
    return FeedResult(rounds=rows, verified=signature == "valid", signature=signature,
                      raw_count=len(rows), warnings=warnings)
