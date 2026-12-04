"""/api/images/*: screenshot upload -> OCR draft -> user review -> confirmed save.

Nothing is saved by /analyze or /review. Only /confirm writes rounds, and only rows the user selected and
the server validated. They are stored with source "image" and verified = 0. A screenshot proves nothing
about the game's real results, so image rounds are never marked verified.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any, Callable, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from ..db import Database
from . import extract as ex
from .ocr import MAX_IMAGES, MAX_TOTAL_BYTES, ImageError, OCRService, OCRUnavailable, decode
from .review import validate

KNOWN_FLAGS = ex.BLOCKING | ex.REVIEW


class ImageIn(BaseModel):
    name: str = Field("", max_length=200)
    data: str = Field(..., min_length=8, max_length=15_000_000)   # base64 (optionally a data: URL)


class AnalyzeIn(BaseModel):
    images: list[ImageIn] = Field(..., min_length=1, max_length=MAX_IMAGES)


class RowIn(BaseModel):
    key: str = Field(..., min_length=1, max_length=40)
    image_index: int | None = Field(None, ge=0, le=MAX_IMAGES - 1)
    origin: Literal["ocr", "manual"] = "ocr"
    multiplier: float | None = None
    round_id: str | None = Field(None, max_length=64)
    date: str | None = Field(None, max_length=10)
    time: str | None = Field(None, max_length=8)
    include: bool = True
    reviewed: bool = False
    edited: bool = False
    flags: list[str] = Field(default_factory=list, max_length=16)

    @field_validator("flags")
    @classmethod
    def _known(cls, v: list[str]) -> list[str]:
        return [f for f in v if f in KNOWN_FLAGS]


class ReviewIn(BaseModel):
    rows: list[RowIn] = Field(..., max_length=2000)
    order_confirmed: bool = False
    utc_offset_minutes: int = Field(0, ge=-840, le=840)
    image_hashes: list[str] = Field(default_factory=list, max_length=MAX_IMAGES)

    @field_validator("image_hashes")
    @classmethod
    def _hex(cls, v: list[str]) -> list[str]:
        return [h for h in v if len(h) == 64 and all(c in "0123456789abcdef" for c in h)]


def _b64(data: str) -> bytes:
    if data.startswith("data:"):
        data = data.split(",", 1)[-1]
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ImageError("The file data is not valid base64.") from None


def register(app: FastAPI, db: Database, ingest: Callable[[dict[str, Any], str], dict[str, Any]],
             refresh: Callable[[str], None], ocr: OCRService | None = None) -> OCRService:
    ocr = ocr or OCRService()
    router = APIRouter(prefix="/api/images", tags=["screenshot import"])

    @router.get("/status")
    def status():
        return {**ocr.status(), "max_images": MAX_IMAGES, "max_total_mb": MAX_TOTAL_BYTES // (1024 * 1024),
                "formats": ["PNG", "JPEG", "WEBP"], "stored_as": {"source": "image", "verified": False},
                "images_stored": False}

    @router.post("/analyze")
    def analyze(body: AnalyzeIn):
        """OCR every screenshot and return review drafts. Saves nothing and keeps no image."""
        st = ocr.status()
        if not st["available"]:
            raise HTTPException(503, st["message"])
        total = sum(len(i.data) * 3 // 4 for i in body.images)
        if total > MAX_TOTAL_BYTES:
            raise HTTPException(413, f"The screenshots together exceed {MAX_TOTAL_BYTES // (1024 * 1024)} MB.")
        results = []
        for idx, im in enumerate(body.images):
            res: dict[str, Any] = {"index": idx, "name": im.name[:200]}
            try:
                img = decode(_b64(im.data))
                tokens = ocr.recognise(img)
            except ImageError as exc:
                res.update({"ok": False, "error": str(exc), "items": []})
                results.append(res)
                continue
            except OCRUnavailable as exc:
                raise HTTPException(503, str(exc)) from None
            draft = ex.extract(tokens, img.width, img.height)
            res.update({"ok": True, "sha256": img.sha256, "width": img.width, "height": img.height,
                        "already_imported": bool(db.imported_image_hashes([img.sha256])), **draft})
            results.append(res)
        items = [it for r in results for it in r.get("items", [])]
        return {
            "engine": st["engine"],
            "images": results,
            "summary": {"images": len(results), "images_failed": sum(not r["ok"] for r in results),
                        "rounds_detected": len(items),
                        "ok": sum(it["status"] == "ok" for it in items),
                        "needs_review": sum(it["status"] == "needs_review" for it in items),
                        "needs_value": sum(it["status"] == "needs_value" for it in items)},
            "flag_text": ex.FLAG_TEXT,
            "saved": False,
        }

    def _check(body: ReviewIn) -> dict[str, Any]:
        return validate(db, [r.model_dump() for r in body.rows], body.order_confirmed, body.utc_offset_minutes,
                        body.image_hashes)

    @router.post("/review")
    def review(body: ReviewIn):
        return _check(body)

    @router.post("/confirm", status_code=201)
    def confirm(body: ReviewIn):
        report = _check(body)
        if not report["ok"]:
            return JSONResponse(status_code=422, content={"detail": "Fix the marked rows before saving. Nothing "
                                                                    "was saved.", "report": report})
        chosen = [o for o in report["rows"] if o["include"]]
        records = [{"multiplier": o["multiplier"], "round_id": o["round_id"], "played_at": o["played_at"],
                    "verified": False} for o in chosen]
        scored = None
        if len(records) == 1 and not any(i["code"] == "older_than_stored" for i in chosen[0]["issues"]):
            out = ingest(records[0], "image")             # one round: score the pending estimate against it
            pks = [out["round"]["id"]]
            scored = out.get("resolved_estimate")
        else:
            pks = db.add_records(records, "image")
            refresh("History changed (screenshot import) before the next round was entered.")
        sel = [r for r in body.rows if r.include]
        import_id = db.record_image_import(body.image_hashes, pks, edited=sum(r.edited for r in sel),
                                           manual=sum(r.origin == "manual" for r in sel),
                                           flagged=sum(bool(set(r.flags) & KNOWN_FLAGS) for r in sel))
        return {"saved": len(pks), "import_id": import_id, "round_pks": pks, "source": "image", "verified": False,
                "estimate_scored": scored, "counts": db.count_rounds(), "report": report}

    @router.get("/imports")
    def imports(limit: int = Query(20, ge=1, le=200)):
        return {"imports": db.list_image_imports(limit)}

    app.include_router(router)
    return ocr
