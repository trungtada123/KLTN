import base64

import pytest
from app.integrations.telegram.backend_client import BackendQueryError
from app.integrations.telegram.financial_sources import source_groups
from app.integrations.telegram.source_preview import render_source_image


def test_source_groups_preserve_both_columns_and_separate_unverified_or_revised_pdf():
    def turn(source_id, *, digest="original", related=False):
        citation = {"source_id": source_id, "page": 8}
        return {
            "turn_id": source_id, "revision": 1, "document_id": "report", "document_sha256": digest,
            "citations": [] if related else [citation],
            "candidate_sources": [citation] if related else [], "candidate_pdf_available": related,
        }

    groups = source_groups({"sections": [
        {"source_turns": [turn("col-4"), turn("col-5"), turn("candidate", related=True)]},
        {"financial": turn("revised", digest="amended")},
    ]})
    assert [[ref["source_id"] for ref in group["references"]] for group in groups] == [
        ["col-4", "col-5"], ["candidate"], ["revised"],
    ]
    assert [group["related"] for group in groups] == [False, True, False]


def test_source_image_paints_two_normalized_regions_without_highlighting_between_them():
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as document:
        page = document.new_page(width=120, height=160)
        blank = base64.b64encode(page.get_pixmap().tobytes("png")).decode()
    result = render_source_image([
        {"page": 8, "png_base64": blank, "boxes": [{"x": .2, "y": .25, "w": .2, "h": .1}]},
        {"page": 8, "png_base64": blank, "boxes": [{"x": .6, "y": .25, "w": .2, "h": .1}]},
    ])
    preview = pymupdf.Pixmap(result.png)
    assert result.page == 8 and result.highlighted
    assert preview.pixel(36, 46) != (255, 255, 255)
    assert preview.pixel(84, 46) != (255, 255, 255)
    assert preview.pixel(60, 46) == (255, 255, 255)
    plain = render_source_image([{"page": 8, "png_base64": blank, "boxes": []}])
    assert not plain.highlighted
    with pytest.raises(BackendQueryError, match="invalid_source_preview"):
        render_source_image([{"page": 8, "png_base64": blank}, {"page": 9}])
