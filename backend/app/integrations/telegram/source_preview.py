"""Paint the same normalized PDF source boxes that the web viewer uses."""

from __future__ import annotations

import base64
import binascii
import math
import struct
from dataclasses import dataclass

from app.integrations.financial_exact_lookup import _PDF_RENDER_LOCK

from .backend_client import BackendQueryError

_PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


@dataclass(frozen=True)
class SourceImage:
    png: bytes
    page: int
    highlighted: bool


def _rectangles(value: object) -> list[tuple[float, float, float, float]]:
    if not isinstance(value, list):
        raise BackendQueryError("invalid_source_preview")
    rectangles = []
    for row in value:
        if not isinstance(row, dict):
            raise BackendQueryError("invalid_source_preview")
        coordinates = [row.get(key) for key in ("x", "y", "w", "h")]
        if any(type(item) not in (int, float) or not math.isfinite(item) for item in coordinates):
            raise BackendQueryError("invalid_source_preview")
        x, y, w, h = coordinates
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > 1.00001 or y + h > 1.00001:
            raise BackendQueryError("invalid_source_preview")
        rectangles.append((x, y, min(1, x + w), min(1, y + h)))
    return rectangles


def render_source_image(previews: list[dict]) -> SourceImage:
    """Overlay supplied boxes; never infer a missing location or alter PDF text."""
    if not previews or type(previews[0].get("page")) is not int:
        raise BackendQueryError("invalid_source_preview")
    page_number = previews[0]["page"]
    if any(item.get("page") != page_number for item in previews):
        raise BackendQueryError("invalid_source_preview")
    encoded = previews[0].get("png_base64")
    if not isinstance(encoded, str) or len(encoded) > 14_000_000:
        raise BackendQueryError("invalid_source_preview")
    try:
        image = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise BackendQueryError("invalid_source_preview") from exc
    if len(image) < 24 or not image.startswith(_PNG_HEADER):
        raise BackendQueryError("invalid_source_preview")
    width, height = struct.unpack_from(">II", image, len(_PNG_HEADER))
    if (not min(width, height) or width * height > 6_000_000 or width + height > 10_000
            or max(width, height) > 20 * min(width, height)):
        raise BackendQueryError("invalid_source_preview")
    boxes = [rect for item in previews for rect in _rectangles(item.get("boxes", []))]
    contexts = [rect for item in previews for rect in _rectangles(item.get("context_boxes", []))]
    try:
        import pymupdf
    except ImportError as exc:
        raise BackendQueryError("preview_renderer_unavailable") from exc
    try:
        with _PDF_RENDER_LOCK, pymupdf.open() as document:
            page = document.new_page(width=width, height=height)
            page.insert_image(page.rect, stream=image)
            for rectangles, color, opacity, stroke in (
                (contexts, (.094, .278, .557), .04, 1),
                (boxes, (.741, .475, 0), .16, 2.5),
            ):
                for x0, y0, x1, y1 in dict.fromkeys(rectangles):
                    page.draw_rect(
                        pymupdf.Rect(x0 * width, y0 * height, x1 * width, y1 * height),
                        color=color, fill=color, fill_opacity=opacity, width=stroke,
                    )
            rendered = page.get_pixmap(alpha=False).tobytes("png")
    except (ValueError, RuntimeError) as exc:
        raise BackendQueryError("invalid_source_preview") from exc
    if len(rendered) > 10 * 1024 * 1024:
        raise BackendQueryError("invalid_source_preview")
    return SourceImage(rendered, page_number, bool(boxes))
