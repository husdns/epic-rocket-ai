"""Screenshot import: OCR of Rocket screenshots -> user review -> confirmed, UNVERIFIED rounds.

Modules
-------
ocr      safe in-memory image decoding and the pluggable OCR engine (RapidOCR by default)
extract  OCR tokens -> round candidates (multiplier, round ID, date/time) with explicit uncertainty flags
review   server-side validation: unresolved flags, duplicates, timestamps, order confirmation
routes   /api/images/* endpoints
"""

from .routes import register

__all__ = ["register"]
