"""LandingAI source boxes are normalized to the visible rendered page image.

The rasterizer already applies PDF crop/rotation. Do not apply those transforms
again to these normalized image coordinates. No box is inferred from text or a
question, and absent/invalid geometry remains PAGE_ONLY.
"""
from __future__ import annotations

import math


def normalized_box(value):
    if not isinstance(value, dict) or set(value) != {"xmin", "ymin", "xmax", "ymax"}:
        return None
    coordinates = [value[key] for key in ("xmin", "ymin", "xmax", "ymax")]
    if any(type(item) not in (int, float) or not math.isfinite(item) for item in coordinates):
        return None
    left, top, right, bottom = coordinates
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        return None
    return {"left": left, "top": top, "right": right, "bottom": bottom}


def source_location(source, *, page_count):
    """Return exact canonical geometry or a page-only explanation."""
    if not isinstance(source, dict):
        raise ValueError("canonical source required")
    page = source.get("pdf_page")
    if type(page) is not int or type(page_count) is not int or not 1 <= page <= page_count:
        raise ValueError("canonical PDF page out of bounds")
    if source.get("page") != page or type(source.get("page")) is not int:
        raise ValueError("source page identity mismatch")
    precision = source.get("locator_precision")
    granularity = {"CELL": "cell", "TABLE": "table", "BLOCK": "block"}.get(precision, "unknown")
    result = {"pdf_page": page, "boxes": [], "granularity": granularity,
              "status": "PAGE_ONLY", "source_id": source.get("source_id"),
              "source_document_id": source.get("source_document_id"),
              "coordinate_system": "NORMALIZED_TOP_LEFT",
              "coordinate_reference": "RENDERED_VISIBLE_PAGE",
              "geometry_origin": "CANONICAL_SOURCE_REGISTRY", "reason": "NO_CANONICAL_BOUNDING_BOX"}
    grounding = source.get("grounding")
    if grounding is None:
        return result
    if not isinstance(grounding, dict) or ("page" in grounding and
            (type(grounding["page"]) is not int or grounding["page"] != page)):
        result["reason"] = "INVALID_CANONICAL_GROUNDING"
        return result
    box = normalized_box(grounding.get("box"))
    if box is None:
        result["reason"] = "INVALID_CANONICAL_BOUNDING_BOX"
        return result
    result.update(status="LOCATED", boxes=[box], reason=None)
    return result
