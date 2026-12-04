"""Screenshot import: OCR extraction, review, duplicates, corrections and confirmed saving.

Two kinds of tests:
* "real OCR" tests run the actual RapidOCR engine on drawn Rocket-style screenshots in tests/fixtures
  (skipped if the engine is not installed);
* "fake OCR" tests inject recorded OCR output, so misreadings can be reproduced exactly.
"""

import base64
import io
import json
import random
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import estimator
from app.image_import import extract as ex
from app.image_import.ocr import OCRUnavailable, Token
from app.main import create_app
from app.telegram_integration.config import IntegrationSettings

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "img.db"), IntegrationSettings())
    with TestClient(app) as c:
        yield c
    app.state.db.close()


def b64(path_or_bytes, name="shot.png"):
    data = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    return {"name": name, "data": base64.b64encode(data).decode()}


def blank_png(seed=0):
    from PIL import Image
    rnd = random.Random(seed)
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))).save(buf, "PNG")
    return buf.getvalue()


class FakeEngine:
    """Returns pre-recorded OCR output, one list of (text, confidence, box) per image."""
    name = "fake"

    def __init__(self, *pages):
        self.pages = list(pages)

    def __call__(self, _pixels):
        page = self.pages.pop(0)
        return [Token(t, c, b) for t, c, b in page]


def row_box(i, y=10, h=20, w=60):
    return (10 + i * 80, y, 10 + i * 80 + w, y + h)


def strip_page(values, conf=0.9, y=10):
    return [(v, conf, row_box(i, y)) for i, v in enumerate(values)]


def analyze(c, *images):
    r = c.post("/api/images/analyze", json={"images": list(images)})
    assert r.status_code == 200, r.text
    return r.json()


def to_rows(result, oldest_first=True, review_flags=False):
    """What the review table sends: rows in chronological order with their OCR metadata."""
    rows = []
    for img in result["images"]:
        items = img["items"] if oldest_first else list(reversed(img["items"]))
        for j, it in enumerate(items):
            rows.append({"key": f"{img['index']}-{j}", "image_index": img["index"], "origin": "ocr",
                         "multiplier": it["multiplier"], "round_id": it["round_id"], "date": it["date"],
                         "time": it["time"], "include": it["include"], "flags": it["flags"],
                         "reviewed": review_flags and bool(set(it["flags"]) & ex.REVIEW), "edited": False})
    return rows


def body(rows, hashes=(), order=True, offset=0):
    return {"rows": rows, "order_confirmed": order, "utc_offset_minutes": offset, "image_hashes": list(hashes)}


def hashes(result):
    return [i["sha256"] for i in result["images"] if i.get("sha256")]


def codes(report, key):
    return {i["code"] for r in report["rows"] if r["key"] == key for i in r["issues"]}


def stored(c, n=100):
    return c.get(f"/api/rounds?source=image&limit={n}").json()["rounds"]


# =============================================================== parser unit tests (incorrect OCR readings)
@pytest.mark.parametrize("text,conf,value,flags,sugg", [
    ("2.37x", 0.9, 2.37, [], []),
    ("x2.37", 0.9, 2.37, [], []),
    ("14,52x", 0.9, 14.52, [], []),
    ("3.05х", 0.9, 3.05, [], []),                       # Cyrillic х
    ("1.25×", 0.9, 1.25, [], []),
    ("1.0Ox", 0.9, 1.0, ["ocr_chars_corrected"], []),   # letter O read instead of 0
    ("l.25x", 0.9, 1.25, ["ocr_chars_corrected"], []),
    ("125x", 0.9, 125.0, ["no_decimal_point"], [1.25]),
    ("2.371x", 0.9, 2.371, ["unusual_precision"], []),
    ("2.37x", 0.55, 2.37, ["low_confidence"], []),
    ("1 25x", 0.9, None, ["ambiguous_separator"], [1.25, 125.0]),
    ("?.4x", 0.9, None, ["unreadable"], []),
    ("0.95x", 0.9, None, ["below_one"], []),
    ("2.37x", 0.2, None, ["unreadable"], [2.37]),       # value withheld, only suggested
])
def test_parse_multiplier_flags(text, conf, value, flags, sugg):
    m = ex.parse_multiplier(text, conf)
    assert (m.value, m.flags, m.suggestions) == (value, flags, sugg)


@pytest.mark.parametrize("text", ["Box", "Max", "Balance: 152.3 TON", "Bet 1.5 TON", "Cash out x1.00 now", "@ada_l",
                                  "152.30", "#184201"])
def test_non_multiplier_text_is_ignored(text):
    assert ex.parse_multiplier(text) is None


def test_meta_parsing_and_merged_text():
    t = Token("#18420118:30:05", 0.9, (0, 0, 10, 10))
    metas = {m.kind: m for m in ex.parse_meta(t)}
    assert metas["round_id"].value == "184201" and metas["time"].value == "18:30:05"
    assert "merged_text" in metas["round_id"].flags                       # split point is a guess
    metas = {m.kind: m for m in ex.parse_meta(Token("04.12.2026 18:30", 0.9, (0, 0, 9, 9)))}
    assert metas["date"].value == "2026-12-04" and metas["time"].value == "18:30"
    amb = [m for m in ex.parse_meta(Token("03/04/2026", 0.9, (0, 0, 9, 9))) if m.kind == "date"][0]
    assert amb.value == "" and "ambiguous_date" in amb.flags and amb.suggestions == ["2026-03-04", "2026-04-03"]
    one = [m for m in ex.parse_meta(Token("25/12/2026", 0.9, (0, 0, 9, 9))) if m.kind == "date"][0]
    assert one.value == "2026-12-25" and not one.flags


# =============================================================== real OCR on drawn screenshots
try:
    import rapidocr_onnxruntime  # noqa: F401
    HAVE_OCR = True
except ImportError:
    HAVE_OCR = False
ocr_real = pytest.mark.skipif(not HAVE_OCR, reason="rapidocr-onnxruntime not installed")


@ocr_real
def test_clear_screenshot(client):
    res = analyze(client, b64(FIX / "clear_strip.png"))
    img = res["images"][0]
    assert res["saved"] is False and img["ok"]
    values = [it["multiplier"] for it in img["items"] if it["include"]]
    assert values == [1.00, 2.37, 14.52, 1.18, 3.05, 1.47]                # exact, in reading order
    live = [it for it in img["items"] if not it["include"]]
    assert [it["multiplier"] for it in live] == [2.84] and live[0]["flags"] == ["possibly_live_round"]
    assert all(it["round_id"] is None and it["time"] is None for it in img["items"])   # nothing invented
    text = json.dumps(res)
    for private in ("ada_lovelace", "Balance", "152.30", "TON", "Bet"):   # other screen text is never returned
        assert private not in text
    assert client.get("/api/health").json()["rounds"]["total"] == 0       # analysing saves nothing


@ocr_real
def test_multiple_screenshots_with_overlap(client):
    res = analyze(client, b64(FIX / "overlap_a.png", "a.png"), b64(FIX / "overlap_b.png", "b.png"))
    assert [it["multiplier"] for it in res["images"][0]["items"]] == [1.20, 3.40, 1.00, 5.67, 2.10, 1.33]
    assert [it["multiplier"] for it in res["images"][1]["items"]] == [5.67, 2.10, 1.33, 8.91, 1.02, 4.44]
    rows = to_rows(res, review_flags=True)
    rep = client.post("/api/images/review", json=body(rows, hashes(res))).json()
    assert not rep["ok"]
    assert {r["key"] for r in rep["rows"] if any(i["code"] == "possible_duplicate" for i in r["issues"])} == \
        {"1-0", "1-1", "1-2"}                                             # the repeated 5.67 2.10 1.33
    for r in rows:                                                        # the user excludes the overlap
        if r["key"] in ("1-0", "1-1", "1-2"):
            r["include"] = False
    r = client.post("/api/images/confirm", json=body(rows, hashes(res)))
    assert r.status_code == 201, r.text
    assert r.json()["saved"] == 9 and r.json()["verified"] is False
    got = list(reversed(stored(client)))
    assert [x["multiplier"] for x in got] == [1.20, 3.40, 1.00, 5.67, 2.10, 1.33, 8.91, 1.02, 4.44]
    assert all(x["source"] == "image" and x["verified"] == 0 for x in got)


@ocr_real
def test_table_with_ids_and_timestamps_then_duplicates(client):
    res = analyze(client, b64(FIX / "table_rows.png"))
    items = res["images"][0]["items"]
    assert [(i["round_id"], i["date"], i["time"], i["multiplier"]) for i in items] == [
        ("184205", "2026-12-04", "18:32:45", 1.00), ("184204", "2026-12-04", "18:32:05", 6.12),
        ("184203", "2026-12-04", "18:31:25", 1.91), ("184202", "2026-12-04", "18:30:45", 1.24),
        ("184201", "2026-12-04", "18:30:05", 2.37)]
    rows = to_rows(res, oldest_first=False, review_flags=True)           # newest-first table, reversed
    rep = client.post("/api/images/review", json=body(rows, hashes(res), offset=180)).json()   # UTC+03:00
    assert rep["ok"] and rep["rows"][0]["played_at"] == "2026-12-04T15:30:05+00:00"
    assert client.post("/api/images/confirm", json=body(rows, hashes(res), offset=180)).status_code == 201
    assert [x["round_id"] for x in reversed(stored(client))] == ["184201", "184202", "184203", "184204", "184205"]
    # the same screenshot again: recognised, and every round is a stored duplicate
    again = analyze(client, b64(FIX / "table_rows.png"))
    assert again["images"][0]["already_imported"] is True
    rep = client.post("/api/images/review", json=body(to_rows(again, False, True), hashes(again), offset=180)).json()
    assert not rep["ok"] and all("duplicate_stored" in {i["code"] for i in r["issues"]} for r in rep["rows"])
    assert any(b["code"] == "image_already_imported" for b in rep["batch_issues"])
    r = client.post("/api/images/confirm", json=body(to_rows(again, False, True), hashes(again), offset=180))
    assert r.status_code == 422 and len(stored(client)) == 5


@ocr_real
def test_missing_round_ids_and_time_only(client):
    res = analyze(client, b64(FIX / "time_chips.png"))
    items = res["images"][0]["items"]
    assert [(i["multiplier"], i["time"]) for i in items] == [(1.55, "21:04"), (4.20, "21:05"), (1.07, "21:06"),
                                                             (2.99, "21:07")]
    assert all(i["round_id"] is None and i["date"] is None for i in items)      # no ID or date was invented
    rows = to_rows(res, review_flags=True)
    rep = client.post("/api/images/review", json=body(rows, hashes(res))).json()
    assert rep["ok"] and all(r["played_at"] is None for r in rep["rows"])       # time without date: not stored
    assert all("time_without_date" in codes(rep, r["key"]) for r in rows)
    for r in rows:
        r["date"] = "2026-12-03"                                                # the user supplies the date
    assert client.post("/api/images/confirm", json=body(rows, hashes(res))).status_code == 201
    got = list(reversed(stored(client)))
    assert [x["played_at"] for x in got] == [f"2026-12-03T21:0{m}:00+00:00" for m in (4, 5, 6, 7)]
    assert all(x["round_id"] is None for x in got)


# =============================================================== fake OCR: misreadings and corrections
@pytest.fixture()
def fake(client):
    def use(*pages):
        client.app.state.ocr.set_engine(FakeEngine(*pages))
    return use


def test_incorrect_ocr_readings_need_review(client, fake):
    fake(strip_page(["1.0Ox", "l.25x", "125x"]) + [("2.37x", 0.55, row_box(3)), ("Max", 0.9, row_box(4)),
                                                   ("Balance 152.3", 0.9, (10, 200, 200, 220))])
    res = analyze(client, b64(blank_png()))
    items = res["images"][0]["items"]
    assert [(i["multiplier"], i["flags"], i["status"]) for i in items] == [
        (1.0, ["ocr_chars_corrected"], "needs_review"), (1.25, ["ocr_chars_corrected"], "needs_review"),
        (125.0, ["no_decimal_point"], "needs_review"), (2.37, ["low_confidence"], "needs_review")]
    assert items[2]["suggestions"] == [1.25]
    rows = to_rows(res)
    rep = client.post("/api/images/review", json=body(rows, hashes(res))).json()
    assert not rep["ok"] and all("needs_review" in codes(rep, r["key"]) for r in rows)
    assert client.post("/api/images/confirm", json=body(rows, hashes(res))).status_code == 422
    assert stored(client) == []
    rows[2].update(multiplier=1.25, edited=True)                 # the user picks 1.25 for "125x"
    for r in (rows[0], rows[1], rows[3]):
        r["reviewed"] = True                                     # checked against the screenshot
    r = client.post("/api/images/confirm", json=body(rows, hashes(res)))
    assert r.status_code == 201, r.text
    assert [x["multiplier"] for x in reversed(stored(client))] == [1.0, 1.25, 1.25, 2.37]


def test_unreadable_multipliers_are_never_guessed(client, fake):
    fake(strip_page(["?.4x", "1 25x", "0.95x"]) + [("3.10x", 0.2, row_box(3)), ("2.00x", 0.9, row_box(4))])
    res = analyze(client, b64(blank_png()))
    items = res["images"][0]["items"]
    assert [i["multiplier"] for i in items] == [None, None, None, None, 2.0]
    assert [i["status"] for i in items] == ["needs_value"] * 4 + ["ok"]
    assert items[1]["suggestions"] == [1.25, 125.0] and items[3]["suggestions"] == [3.1]
    assert res["summary"]["needs_value"] == 4
    rows = to_rows(res)
    rep = client.post("/api/images/review", json=body(rows, hashes(res))).json()
    assert all("missing_multiplier" in codes(rep, f"0-{i}") for i in range(4))
    rows[0]["reviewed"] = True                                   # ticking "checked" cannot replace a missing value
    rep = client.post("/api/images/review", json=body(rows, hashes(res))).json()
    assert "missing_multiplier" in codes(rep, "0-0")
    assert client.post("/api/images/confirm", json=body(rows, hashes(res))).status_code == 422
    for r, v in zip(rows, (1.4, 1.25, 6.95, 3.10)):
        r.update(multiplier=v, edited=True)
    assert client.post("/api/images/confirm", json=body(rows, hashes(res))).status_code == 201
    assert [x["multiplier"] for x in reversed(stored(client))] == [1.4, 1.25, 6.95, 3.10, 2.0]


def test_user_corrections_additions_and_deletions(client, fake):
    fake(strip_page(["1.50x", "2.50x", "9.99x", "3.30x"]))
    res = analyze(client, b64(blank_png()))
    rows = to_rows(res)
    rows[0].update(multiplier=1.05, edited=True)                 # correct a value
    rows[0]["round_id"] = "R-1"                                  # add an ID the user knows
    del rows[2]                                                  # delete a wrong detection
    rows[2]["include"] = False                                   # exclude another
    rows.append({"key": "m1", "origin": "manual", "multiplier": 4.75, "include": True, "edited": True,
                 "date": "2026-12-04", "time": "20:00"})         # add a round missed by OCR
    r = client.post("/api/images/confirm", json=body(rows, hashes(res)))
    assert r.status_code == 201, r.text
    got = list(reversed(stored(client)))
    assert [(x["multiplier"], x["round_id"]) for x in got] == [(1.05, "R-1"), (2.5, None), (4.75, None)]
    assert got[2]["played_at"] == "2026-12-04T20:00:00+00:00" and all(x["verified"] == 0 for x in got)
    imp = client.get("/api/images/imports").json()["imports"][0]
    assert (imp["rounds_saved"], imp["rows_edited"], imp["rows_manual"], imp["images"]) == (3, 2, 1, 1)
    assert "image_hashes" not in imp


def test_duplicate_round_ids_and_repeat_of_stored_rounds(client, fake):
    client.post("/api/live/round", json={"multiplier": 2.0, "round_id": "500"})
    rows = [{"key": "a", "multiplier": 1.1, "round_id": "500"}, {"key": "b", "multiplier": 1.2, "round_id": "501"},
            {"key": "c", "multiplier": 1.3, "round_id": "501"}]
    rep = client.post("/api/images/review", json=body(rows)).json()
    assert "duplicate_stored" in codes(rep, "a") and "duplicate_in_batch" in codes(rep, "c")
    assert not codes(rep, "b")
    # without IDs: a batch that starts with the last stored values is a possible duplicate
    client.post("/api/rounds", json={"multipliers": [3.3, 1.0, 7.25, 1.9]})
    rows = [{"key": k, "multiplier": v} for k, v in zip("wxyz", (1.0, 7.25, 1.9, 5.0))]
    rep = client.post("/api/images/review", json=body(rows)).json()
    assert {r["key"] for r in rep["rows"] if "possible_duplicate_stored" in codes(rep, r["key"])} == {"w", "x", "y"}
    for r in rows[:3]:
        r["reviewed"] = True                                     # the user confirms they really are new rounds
    assert client.post("/api/images/review", json=body(rows)).json()["ok"]


def test_order_must_be_confirmed(client):
    rows = [{"key": "a", "multiplier": 1.5}, {"key": "b", "multiplier": 2.5}]
    r = client.post("/api/images/confirm", json=body(rows, order=False))
    assert r.status_code == 422 and r.json()["report"]["batch_issues"][0]["code"] == "order_not_confirmed"
    assert client.post("/api/images/confirm", json=body(rows[:1], order=False)).status_code == 201


def test_timestamp_checks(client):
    rows = [{"key": "a", "multiplier": 1.5, "date": "2026-02-30", "time": "10:00"},
            {"key": "b", "multiplier": 1.5, "date": "2099-01-01", "time": "10:00"},
            {"key": "c", "multiplier": 1.5, "date": "2026-12-01", "time": "25:00"},
            {"key": "d", "multiplier": 1.5, "date": "2026-12-01", "time": "10:00"},
            {"key": "e", "multiplier": 1.5, "date": "2026-11-30", "time": "10:00"}]
    rep = client.post("/api/images/review", json=body(rows)).json()
    assert "invalid_date" in codes(rep, "a") and "future_time" in codes(rep, "b") and "invalid_time" in codes(rep, "c")
    assert "out_of_order" in codes(rep, "e")


def test_single_confirmed_round_scores_the_pending_estimate(client):
    from app.simulator import synthetic_rounds
    client.post("/api/rounds", json={"multipliers": synthetic_rounds(estimator.MIN_ROUNDS + 5, 0.03, seed=4)})
    assert client.get("/api/estimate/current").json()["available"]
    r = client.post("/api/images/confirm", json=body([{"key": "a", "multiplier": 2.22, "edited": True}]))
    assert r.status_code == 201 and r.json()["estimate_scored"] is not None
    assert client.get("/api/analysis?source=image").json()["summary"]["count"] == 1
    assert client.get("/api/health").json()["rounds"]["image"] == 1


def test_bad_uploads_and_limits(client, fake):
    fake(strip_page(["2.00x"]))
    res = analyze(client, {"name": "x.png", "data": "not base64!!"}, {"name": "t.txt", "data": base64.b64encode(
        b"hello, this is not an image").decode()}, b64(blank_png(1)))
    imgs = res["images"]
    assert not imgs[0]["ok"] and "base64" in imgs[0]["error"]
    assert not imgs[1]["ok"] and "PNG, JPEG or WEBP" in imgs[1]["error"]
    assert imgs[2]["ok"] and res["summary"]["images_failed"] == 2
    too_many = [b64(blank_png(i)) for i in range(11)]
    assert client.post("/api/images/analyze", json={"images": too_many}).status_code == 422


def test_ocr_engine_missing_is_reported(client):
    def missing():
        raise OCRUnavailable("No OCR engine is installed.")
    from app.image_import.ocr import OCRService
    client.app.state.ocr.__init__(missing)                       # fresh service whose engine cannot load
    st = client.get("/api/images/status").json()
    assert st["available"] is False and st["images_stored"] is False
    r = client.post("/api/images/analyze", json={"images": [b64(blank_png())]})
    assert r.status_code == 503 and "OCR engine" in r.json()["detail"]
    # manual rows still work without OCR
    assert client.post("/api/images/confirm", json=body([{"key": "m", "origin": "manual", "multiplier": 1.7,
                                                          "edited": True}])).status_code == 201
    assert isinstance(client.app.state.ocr, OCRService)


def test_images_are_not_stored(client, fake, tmp_path):
    fake(strip_page(["2.00x"]))
    png = blank_png(7)
    res = analyze(client, b64(png))
    client.post("/api/images/confirm", json=body(to_rows(res), hashes(res)))
    with client.app.state.db.transaction() as c:
        for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            for row in c.execute(f"SELECT * FROM {name}"):
                for v in tuple(row):
                    assert not (isinstance(v, (bytes, str)) and len(v) > 2000), name   # no image data anywhere
    assert sorted(p.name for p in tmp_path.iterdir() if not p.name.startswith("img.db")) == []


def test_arabic_page_is_served(client):
    r = client.get("/ar")
    assert r.status_code == 200 and 'dir="rtl"' in r.text and 'lang="ar"' in r.text
    assert "content-security-policy" in r.headers
