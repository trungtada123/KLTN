"""Authenticated raster pages and canonical citation highlights for Pilot A.

The original pilot factory and every inference function remain untouched.
Only registered source PDFs and authorized immutable draft sources are exposed.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import re

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from finagent_pilot.api import ServicePolicy, create_app as create_base_app
from finagent_pilot.reviews import ReviewAccessDenied, ReviewError, ReviewNotFound
from finagent_v11.api import PdfIntegrityError, verify_registered_pdf
from .geometry import source_location


@dataclass(frozen=True)
class VisualPolicy:
    max_page_count: int = 2000
    min_scale: float = 0.5
    max_scale: float = 2.5
    max_pixels: int = 12_000_000
    max_png_bytes: int = 3_500_000
    max_cached_pages: int = 8
    timeout_seconds: float = 30.0
    queue_timeout_seconds: float = 0.1

    def __post_init__(self):
        for name, low, high in (("max_page_count", 1, 2000), ("max_pixels", 1000, 16_000_000),
                ("max_png_bytes", 1024, 4_000_000), ("max_cached_pages", 0, 16)):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError("invalid visual resource policy")
        for name in ("min_scale", "max_scale", "timeout_seconds", "queue_timeout_seconds"):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("invalid visual timeout/scale")
        if self.min_scale > self.max_scale or self.max_scale > 3 or self.timeout_seconds > 60:
            raise ValueError("unbounded visual policy")


class HighlightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    draft_id: str = Field(pattern=r"^[a-f0-9]{32}-[a-f0-9]{64}$")
    source_id: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_.:-]+$")


class PageRenderer:
    def __init__(self, engines, *, max_pdf_bytes, policy):
        self.engines, self.max_pdf_bytes, self.policy = engines, max_pdf_bytes, policy
        self.cache = OrderedDict()

    def _document(self, document_id):
        engine = self.engines[document_id]
        path, digest = engine.document_pdf_path, engine.document_pdf_sha256
        if path is None or digest is None:
            raise HTTPException(404, "PDF_NOT_REGISTERED")
        path = Path(path)
        verify_registered_pdf(path, digest, self.max_pdf_bytes)
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            payload = stream.read(self.max_pdf_bytes + 1)
        if (len(payload) > self.max_pdf_bytes or not payload.startswith(b"%PDF-") or
                hashlib.sha256(payload).hexdigest() != digest):
            raise PdfIntegrityError("registered PDF changed before rasterization")
        import fitz
        document = fitz.open(stream=payload, filetype="pdf")
        if document.is_encrypted or not 1 <= document.page_count <= self.policy.max_page_count:
            document.close()
            raise HTTPException(422, "PDF_PAGE_COUNT_OR_ENCRYPTION_UNSUPPORTED")
        return document

    def _page(self, document, page):
        if type(page) is not int or not 1 <= page <= document.page_count:
            raise HTTPException(404, "PDF_PAGE_NOT_FOUND")
        return document.load_page(page - 1)

    @staticmethod
    def _geometry(document, page, view):
        return {"page": page, "page_count": document.page_count,
                "width": float(view.rect.width), "height": float(view.rect.height),
                "rotation": view.rotation, "crop_box": list(view.cropbox), "media_box": list(view.mediabox),
                "coordinate_system": "NORMALIZED_TOP_LEFT", "coordinate_reference": "RENDERED_VISIBLE_PAGE",
                "renderer_applies_pdf_crop_and_rotation": True}

    def geometry(self, document_id, page):
        with self._document(document_id) as document:
            return self._geometry(document, page, self._page(document, page))

    def image(self, document_id, page, scale):
        if type(scale) not in (int, float) or not math.isfinite(scale) or not self.policy.min_scale <= scale <= self.policy.max_scale:
            raise HTTPException(422, "PDF_RENDER_SCALE_OUT_OF_BOUNDS")
        with self._document(document_id) as document:
            view = self._page(document, page)
            width, height = math.ceil(view.rect.width * scale), math.ceil(view.rect.height * scale)
            if width * height > self.policy.max_pixels:
                raise HTTPException(413, "PDF_RENDER_PIXEL_BOUND_EXCEEDED")
            geometry = self._geometry(document, page, view)
            engine = self.engines[document_id]
            key = engine.document_pdf_sha256, page, scale
            if key in self.cache:
                image = self.cache.pop(key)
                self.cache[key] = image
            else:
                import fitz
                image = view.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png")
                if len(image) > self.policy.max_png_bytes:
                    raise HTTPException(413, "PDF_RENDER_PNG_BOUND_EXCEEDED")
                if self.policy.max_cached_pages:
                    self.cache[key] = image
                    while len(self.cache) > self.policy.max_cached_pages:
                        self.cache.popitem(last=False)
            return image, geometry


def create_app(engines, credentials, *, audit_path=None, policy=None, review_store=None,
               static_root=None, visual_policy=None):
    policy, visual_policy = policy or ServicePolicy(), visual_policy or VisualPolicy()
    static_root = Path(static_root or Path(__file__).resolve().parents[2] / "static/pilot_a_v2").resolve()
    app = create_base_app(engines, credentials, audit_path=audit_path, policy=policy,
                          review_store=review_store, static_root=static_root)
    # Reuse the exact existing authorization dependency, including the shared
    # rolling rate budget, rather than inventing a second credential policy.
    route = next(route for route in app.routes if getattr(route, "path", None) == "/v1/session")
    authorize = route.dependant.dependencies[0].call
    renderer = PageRenderer(dict(engines), max_pdf_bytes=policy.max_pdf_bytes, policy=visual_policy)
    slot = asyncio.Semaphore(1)
    pending = set()

    def document_access(document_id, request, principal):
        if document_id not in principal["document_ids"] or document_id not in engines:
            raise HTTPException(403, "DOCUMENT_ACCESS_DENIED")
        request.state.document_id = document_id

    async def bounded(function, *args):
        try:
            await asyncio.wait_for(slot.acquire(), visual_policy.queue_timeout_seconds)
        except TimeoutError:
            raise HTTPException(503, "PDF_RENDER_CAPACITY_EXHAUSTED") from None
        worker = asyncio.create_task(asyncio.to_thread(function, *args))
        pending.add(worker)

        def complete(task):
            pending.discard(task)
            slot.release()
            if not task.cancelled():
                task.exception()

        worker.add_done_callback(complete)
        try:
            return await asyncio.wait_for(asyncio.shield(worker), visual_policy.timeout_seconds)
        except (TimeoutError, asyncio.TimeoutError):
            raise HTTPException(504, "PDF_RENDER_TIMEOUT") from None
        except PdfIntegrityError:
            raise HTTPException(409, "DOCUMENT_INTEGRITY_FAILURE") from None
        except ReviewAccessDenied:
            raise HTTPException(403, "REVIEW_ACCESS_DENIED") from None
        except ReviewNotFound:
            raise HTTPException(404, "REVIEW_DRAFT_NOT_FOUND") from None
        except ReviewError:
            raise HTTPException(409, "REVIEW_ARTIFACT_INTEGRITY_FAILURE") from None
        except HTTPException:
            raise
        except ValueError:
            raise HTTPException(409, "SOURCE_LOCATION_INTEGRITY_FAILURE") from None

    @app.get("/assets/pilot_a_v2/{name:path}", include_in_schema=False)
    async def visual_assets(name: str):
        media = {"index.html": "text/html", "app.js": "text/javascript", "style.css": "text/css"}
        path = static_root / name
        if (name not in media or not path.is_file() or path.is_symlink() or
                not path.resolve().is_relative_to(static_root) or any(p.is_symlink() for p in path.parents)):
            raise HTTPException(404, "ASSET_NOT_FOUND")
        return FileResponse(path, media_type=media[name], headers={"Content-Security-Policy":
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self' blob:; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})

    @app.get("/v1/documents/{document_id}/pages/{page}/geometry")
    async def page_geometry(document_id: str, page: int, request: Request, principal=Depends(authorize)):
        document_access(document_id, request, principal)
        if request.query_params:
            raise HTTPException(400, "UNEXPECTED_PAGE_QUERY")
        result = await bounded(renderer.geometry, document_id, page)
        request.state.outcome = "REGISTERED_PDF_PAGE_GEOMETRY"
        return result | {"source_document_id": engines[document_id].source_document_id,
                         "document_sha256": engines[document_id].document_pdf_sha256}

    @app.get("/v1/documents/{document_id}/pages/{page}/image")
    async def page_image(document_id: str, page: int, request: Request, principal=Depends(authorize)):
        document_access(document_id, request, principal)
        # Keep the existing no-query boundary. Zoom is a CSS display operation;
        # source pixels are always rasterized at the fixed bounded scale 1.5.
        scale = 1.5
        if request.headers.get("range"):
            raise HTTPException(416, "PNG_RANGE_NOT_SUPPORTED")
        image, geometry = await bounded(renderer.image, document_id, page, scale)
        request.state.outcome = "REGISTERED_PDF_PAGE_RENDERED"
        return Response(image, media_type="image/png", headers={
            "X-Page-Width": str(geometry["width"]), "X-Page-Height": str(geometry["height"]),
            "X-Page-Number": str(page), "X-Page-Count": str(geometry["page_count"]),
            "X-Page-Rotation": str(geometry["rotation"]),
            "X-Coordinate-System": "NORMALIZED_TOP_LEFT",
            "X-Document-SHA256": engines[document_id].document_pdf_sha256})

    @app.post("/v1/source-highlight")
    async def source_highlight(body: HighlightRequest, request: Request, principal=Depends(authorize)):
        document_access(body.document_id, request, principal)
        if review_store is None:
            raise HTTPException(404, "REVIEW_STORE_NOT_CONFIGURED")

        def locate():
            detail = review_store.get(principal, body.draft_id)
            snapshot = detail["snapshot"]
            if snapshot["document_id"] != body.document_id:
                raise HTTPException(403, "HIGHLIGHT_DOCUMENT_MISMATCH")
            engine = engines[body.document_id]
            if snapshot["catalog_identity"] != engine.catalog_identity:
                raise ValueError("snapshot catalog drift")
            catalog = snapshot["result"].get("source_catalog", {})
            source = catalog.get(body.source_id)
            canonical = getattr(engine, "_canonical_sources", {}).get(body.source_id)
            if not isinstance(source, dict) or not isinstance(canonical, dict):
                raise HTTPException(404, "SOURCE_NOT_IN_DRAFT_INPUT")
            identity = ("source_id", "source_document_id", "source_type", "page", "pdf_page", "table_id",
                        "row", "col", "cell_id", "block_id", "locator_precision", "text", "grounding")
            if any(type(source.get(key)) is not type(canonical.get(key)) or source.get(key) != canonical.get(key)
                   for key in identity):
                raise ValueError("canonical source drift")
            citation = dict(canonical, quote=canonical["text"])
            if canonical.get("source_document_id") != engine.source_document_id or not engine.validate_citation(citation):
                raise ValueError("invalid canonical source membership")
            geometry = renderer.geometry(body.document_id, canonical.get("pdf_page"))
            result = source_location(canonical, page_count=geometry["page_count"])
            return result | {"document_id": body.document_id, "draft_id": body.draft_id, "page_geometry": geometry,
                             "document_sha256": engine.document_pdf_sha256,
                             "semantic_answer_verified": False, "production_verified": False}

        result = await bounded(locate)
        request.state.outcome = "CANONICAL_SOURCE_HIGHLIGHT_LOCATION"
        return result

    app.state.pilot_visual_renderer = renderer

    @app.get("/v1/visual/status")
    async def visual_status():
        return {"version": "pilot-a-v2-source-highlight", "coordinate_system": "NORMALIZED_TOP_LEFT",
                "coordinate_reference": "RENDERED_VISIBLE_PAGE", "highlight_origin": "CANONICAL_SOURCE_REGISTRY",
                "requires_registered_draft": True, "inference_modified": False,
                "production_verified": False, "semantic_answer_verified": False}

    return app
