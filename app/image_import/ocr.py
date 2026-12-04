"""OCR service: decodes uploaded screenshots safely and runs text recognition in memory.

* Images are decoded from bytes and never written to disk or stored. Only a SHA-256 of each file is kept,
  to warn about re-uploading the same screenshot.
* The default engine is RapidOCR (ONNX Runtime; its models ship inside the pip package, so no system
  binary is needed). The engine is pluggable, which lets the tests inject recorded OCR output.
* If no engine is installed, the API says so plainly and the dashboard still allows manual entry.
"""

from __future__ import annotations

import hashlib
import io
import threading
from dataclasses import dataclass
from typing import Any, Callable, Protocol

MAX_IMAGES = 10
MAX_BYTES = 10 * 1024 * 1024          # per image
MAX_TOTAL_BYTES = 40 * 1024 * 1024    # per request
MAX_PIXELS = 40_000_000               # decompression-bomb guard
ALLOWED_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
MAX_SIDE = 3000                       # larger images are scaled down before OCR (keeps memory bounded)


class ImageError(ValueError):
    """A problem with one uploaded file; the message is safe to show."""


class OCRUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Token:
    """One piece of recognised text. Box is (x0, y0, x1, y1) in pixels of the analysed image."""
    text: str
    confidence: float
    box: tuple[float, float, float, float]

    @property
    def height(self) -> float:
        return self.box[3] - self.box[1]

    @property
    def cx(self) -> float:
        return (self.box[0] + self.box[2]) / 2

    @property
    def cy(self) -> float:
        return (self.box[1] + self.box[3]) / 2


@dataclass
class DecodedImage:
    sha256: str
    width: int
    height: int
    pixels: Any                         # RGB numpy array
    scale: float                        # analysed size / original size


class Engine(Protocol):
    name: str

    def __call__(self, image: Any) -> list[Token]: ...


def decode(data: bytes) -> DecodedImage:
    if not data:
        raise ImageError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise ImageError(f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:                  # pragma: no cover - Pillow is a hard dependency
        raise OCRUnavailable("Pillow is not installed (pip install -r requirements.txt).") from exc
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            probe.verify()                      # structural check without decoding all pixels
        if fmt not in ALLOWED_FORMATS:
            raise ImageError("Only PNG, JPEG and WEBP screenshots are supported.")
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS:
            raise ImageError("The image has too many pixels.")
        img = ImageOps.exif_transpose(img).convert("RGB")
    except ImageError:
        raise
    except Exception:                           # Pillow raises many types for corrupt / hostile files
        raise ImageError("The file is not a readable PNG, JPEG or WEBP image.") from None
    w, h = img.size
    scale = 1.0
    if max(w, h) > MAX_SIDE:
        scale = MAX_SIDE / max(w, h)
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))))
    import numpy as np
    return DecodedImage(sha256=hashlib.sha256(data).hexdigest(), width=w, height=h,
                        pixels=np.asarray(img), scale=scale)


class RapidOCREngine:
    name = "RapidOCR (ONNX Runtime)"

    def __init__(self) -> None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise OCRUnavailable("No OCR engine is installed. Install it with "
                                 "'pip install rapidocr-onnxruntime' (it is listed in requirements.txt), "
                                 "or enter the rounds manually.") from exc
        self._ocr = RapidOCR()

    def __call__(self, image: Any) -> list[Token]:
        result, _ = self._ocr(image)
        tokens = []
        for box, text, conf in result or []:
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            tokens.append(Token(str(text), float(conf), (min(xs), min(ys), max(xs), max(ys))))
        return tokens


class OCRService:
    """Lazily loads the engine once; one recognition at a time keeps memory use predictable."""

    def __init__(self, engine_factory: Callable[[], Engine] = RapidOCREngine) -> None:
        self._factory = engine_factory
        self._engine: Engine | None = None
        self._lock = threading.Lock()
        self._error: str | None = None

    def set_engine(self, engine: Engine | None) -> None:
        with self._lock:
            self._engine, self._error = engine, None

    def engine(self) -> Engine:
        with self._lock:
            if self._engine is None:
                try:
                    self._engine = self._factory()
                except OCRUnavailable as exc:
                    self._error = str(exc)
                    raise
            return self._engine

    def status(self) -> dict[str, Any]:
        try:
            eng = self.engine()
            return {"available": True, "engine": eng.name}
        except OCRUnavailable as exc:
            return {"available": False, "engine": None, "message": str(exc)}

    def recognise(self, img: DecodedImage) -> list[Token]:
        eng = self.engine()
        with self._lock:
            tokens = eng(img.pixels)
        if img.scale != 1.0:                     # report boxes in original-image pixels
            s = 1 / img.scale
            tokens = [Token(t.text, t.confidence, tuple(v * s for v in t.box)) for t in tokens]  # type: ignore[arg-type]
        return tokens
