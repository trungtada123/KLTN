"""Display canonical parent context and exact claim citations as separate layers."""
import asyncio
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse

from finagent_pilot_responsive.api import create_app as create_responsive_app
from finagent_pilot_visual.api import HighlightRequest, VisualPolicy
from finagent_pilot.reviews import ReviewAccessDenied, ReviewError, ReviewNotFound
from finagent_v11.api import PdfIntegrityError
from .context import build_layers


def create_app(engines, credentials, *, audit_path=None, policy=None, review_store=None,
               static_root=None, visual_policy=None, read_policy=None):
    root = Path(static_root or Path(__file__).resolve().parents[2] / 'static/pilot_a_v4').resolve()
    visual_policy = visual_policy or VisualPolicy()
    app = create_responsive_app(engines, credentials, audit_path=audit_path, policy=policy,
        review_store=review_store, static_root=root, visual_policy=visual_policy, read_policy=read_policy)
    session_route = next(route for route in app.routes if getattr(route, 'path', None) == '/v1/session')
    authorize = session_route.dependant.dependencies[0].call
    app.router.routes = [route for route in app.router.routes if not (
        getattr(route, 'path', None) == '/v1/source-highlight' and 'POST' in getattr(route, 'methods', set()))]
    renderer = app.state.pilot_visual_renderer
    slot, inflight = asyncio.Semaphore(1), set()

    async def bounded(function):
        try:
            await asyncio.wait_for(slot.acquire(), visual_policy.queue_timeout_seconds)
        except (TimeoutError, asyncio.TimeoutError):
            raise HTTPException(503, 'SOURCE_LOCATION_CAPACITY_EXHAUSTED') from None
        task = asyncio.create_task(asyncio.to_thread(function))
        inflight.add(task)

        def done(completed):
            inflight.discard(completed)
            slot.release()
            if not completed.cancelled():
                completed.exception()

        task.add_done_callback(done)
        try:
            return await asyncio.wait_for(asyncio.shield(task), visual_policy.timeout_seconds)
        except (TimeoutError, asyncio.TimeoutError):
            raise HTTPException(504, 'SOURCE_LOCATION_TIMEOUT') from None
        except PdfIntegrityError:
            raise HTTPException(409, 'DOCUMENT_INTEGRITY_FAILURE') from None
        except ReviewAccessDenied:
            raise HTTPException(403, 'REVIEW_ACCESS_DENIED') from None
        except ReviewNotFound:
            raise HTTPException(404, 'REVIEW_DRAFT_NOT_FOUND') from None
        except ReviewError:
            raise HTTPException(409, 'REVIEW_ARTIFACT_INTEGRITY_FAILURE') from None
        except KeyError:
            raise HTTPException(404, 'SOURCE_NOT_IN_DRAFT_INPUT') from None
        except ValueError:
            raise HTTPException(409, 'SOURCE_LOCATION_INTEGRITY_FAILURE') from None

    @app.post('/v1/source-highlight')
    async def source_highlight(body: HighlightRequest, request: Request, principal=Depends(authorize)):
        if body.document_id not in principal['document_ids'] or body.document_id not in engines:
            raise HTTPException(403, 'DOCUMENT_ACCESS_DENIED')
        request.state.document_id = body.document_id
        if review_store is None:
            raise HTTPException(404, 'REVIEW_STORE_NOT_CONFIGURED')

        def locate():
            # Source snapshots may be read during generation; coordinate the
            # short disk commit boundary only, never the model execution.
            with review_store._thread_lock:
                detail = review_store.get(principal, body.draft_id)
            snapshot, engine = detail['snapshot'], engines[body.document_id]
            if snapshot['document_id'] != body.document_id:
                raise HTTPException(403, 'HIGHLIGHT_DOCUMENT_MISMATCH')
            if snapshot['catalog_identity'] != engine.catalog_identity:
                raise ValueError('snapshot catalog differs')
            document = getattr(engine, 'document', None)
            if document is None or not callable(getattr(document, 'verify', None)):
                raise ValueError('canonical source document is unavailable')
            document.verify()
            canonical = getattr(engine, '_canonical_sources', {}).get(body.source_id)
            if not isinstance(canonical, dict):
                raise KeyError(body.source_id)
            geometry = renderer.geometry(body.document_id, canonical.get('pdf_page'))
            result = build_layers(engine, snapshot['result'], body.source_id, page_count=geometry['page_count'])
            return result | {'document_id': body.document_id, 'draft_id': body.draft_id,
                'page_geometry': geometry, 'document_sha256': engine.document_pdf_sha256,
                'semantic_answer_verified': False, 'production_verified': False,
                'inference_modified': False}

        result = await bounded(locate)
        request.state.outcome = 'CANONICAL_PARENT_CONTEXT_AND_CLAIM_CITATIONS'
        return result

    @app.get('/assets/pilot_a_v4/{name:path}', include_in_schema=False)
    async def assets(name: str):
        media = {'index.html': 'text/html', 'app.js': 'text/javascript', 'style.css': 'text/css'}
        path = root / name
        if (name not in media or not path.is_file() or path.is_symlink()
                or not path.resolve().is_relative_to(root) or any(parent.is_symlink() for parent in path.parents)):
            raise HTTPException(404, 'ASSET_NOT_FOUND')
        return FileResponse(path, media_type=media[name], headers={'Content-Security-Policy':
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self' blob:; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})

    @app.get('/v1/layered/status')
    async def status():
        return {'version': 'pilot-a-v4-layered', 'inference_modified': False,
                'context_origin': 'EXPLICIT_CANONICAL_PARENT', 'evidence_origin': 'SAVED_CLAIM_CITATIONS',
                'production_verified': False, 'semantic_answer_verified': False}

    return app
