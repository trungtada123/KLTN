"""Independent read capacity and truthful model readiness for the local pilot.

The existing generation endpoint is delegated to unchanged after authentication
and an operational readiness check. Draft reads and registered PDF streaming do
not acquire its generation worker lease.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse

from finagent_pilot.api import AnswerRequest, ServicePolicy, _FLAGS
from finagent_pilot.reviews import ReviewAccessDenied, ReviewConflict, ReviewError, ReviewNotFound
from finagent_pilot_visual.api import create_app as create_visual_app
from finagent_v11.api import LeasedFileResponse, PdfIntegrityError, verify_registered_pdf


@dataclass(frozen=True)
class ReadPolicy:
    max_concurrency: int = 2
    timeout_seconds: float = 30.0
    queue_timeout_seconds: float = 0.1

    def __post_init__(self):
        if type(self.max_concurrency) is not int or not 1 <= self.max_concurrency <= 4:
            raise ValueError('invalid read worker bound')
        for name, maximum in (('timeout_seconds', 60), ('queue_timeout_seconds', 5)):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= maximum:
                raise ValueError('invalid read time bound')


def create_app(engines, credentials, *, audit_path=None, policy=None, review_store=None,
               static_root=None, visual_policy=None, read_policy=None):
    policy, read_policy = policy or ServicePolicy(), read_policy or ReadPolicy()
    root = Path(static_root or Path(__file__).resolve().parents[2] / 'static/pilot_a_v3').resolve()
    app = create_visual_app(engines, credentials, audit_path=audit_path, policy=policy,
                            review_store=review_store, static_root=root, visual_policy=visual_policy)
    session_route = next(route for route in app.routes if getattr(route, 'path', None) == '/v1/session')
    authorize = session_route.dependant.dependencies[0].call
    answer_endpoint = next(route.endpoint for route in app.routes
                           if getattr(route, 'path', None) == '/v1/answer' and 'POST' in route.methods)
    replace_get = {'/v1/drafts', '/v1/reviews', '/v1/drafts/{draft_id}', '/v1/reviews/{draft_id}',
                   '/v1/documents/{document_id}/pdf'}
    app.router.routes = [route for route in app.router.routes if not (
        (getattr(route, 'path', None) in replace_get and 'GET' in getattr(route, 'methods', set()))
        or (getattr(route, 'path', None) == '/v1/answer' and 'POST' in getattr(route, 'methods', set())))]
    slots, inflight = asyncio.Semaphore(read_policy.max_concurrency), set()

    async def bounded(function, *args, retain_slot=False, timeout_detail='REVIEW_STORE_TIMEOUT'):
        try:
            await asyncio.wait_for(slots.acquire(), read_policy.queue_timeout_seconds)
        except (TimeoutError, asyncio.TimeoutError):
            raise HTTPException(503, 'READ_CAPACITY_EXHAUSTED', headers={'Retry-After': '1'}) from None
        worker = asyncio.create_task(asyncio.to_thread(function, *args))
        inflight.add(worker)
        lease = {'released': False, 'abandoned': False}

        def release():
            if not lease['released']:
                lease['released'] = True
                slots.release()

        def finish(task):
            inflight.discard(task)
            failed = task.cancelled() or task.exception() is not None
            if not retain_slot or lease['abandoned'] or failed:
                release()

        def abandon():
            lease['abandoned'] = True
            if worker.done():
                release()

        worker.add_done_callback(finish)
        try:
            value = await asyncio.wait_for(asyncio.shield(worker), read_policy.timeout_seconds)
            return (value, release) if retain_slot else value
        except (TimeoutError, asyncio.TimeoutError):
            abandon()
            raise HTTPException(504, timeout_detail) from None
        except PdfIntegrityError:
            abandon()
            raise HTTPException(409, 'DOCUMENT_INTEGRITY_FAILURE') from None
        except ReviewAccessDenied:
            abandon()
            raise HTTPException(403, 'REVIEW_ACCESS_DENIED') from None
        except ReviewNotFound:
            abandon()
            raise HTTPException(404, 'REVIEW_DRAFT_NOT_FOUND') from None
        except ReviewConflict:
            abandon()
            raise HTTPException(409, 'REVIEW_REVISION_CONFLICT') from None
        except ReviewError:
            abandon()
            raise HTTPException(422, 'INVALID_REVIEW_ACTION') from None
        except asyncio.CancelledError:
            abandon()
            raise
        except Exception:
            abandon()
            raise HTTPException(503, 'SERVICE_UNAVAILABLE') from None

    def budget(value):
        if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf8')) > policy.max_response_bytes:
            raise HTTPException(503, 'SERVICE_UNAVAILABLE')
        return value

    def reviews():
        if review_store is None:
            raise HTTPException(404, 'REVIEW_STORE_NOT_CONFIGURED')
        return review_store

    def locked_read(function, *args):
        # Writers hold the store's existing RLock while committing a snapshot or
        # event. Readers must not observe its directory before the file commit.
        # This lock covers disk work only; generation never holds it.
        with review_store._thread_lock:
            return function(*args)

    def runtime_snapshot(principal):
        monitor = getattr(app.state, 'runtime', None)
        if monitor is None:
            raise HTTPException(503, 'MODEL_STATUS_UNAVAILABLE')
        try:
            snapshot = monitor.snapshot(principal)
        except Exception:
            raise HTTPException(503, 'MODEL_STATUS_UNAVAILABLE') from None
        if (not isinstance(snapshot, dict) or snapshot.get('model_state') not in {'LOADING', 'READY', 'FAILED'}
                or type(snapshot.get('generation_busy')) is not bool
                or type(snapshot.get('active_count')) is not int or not 0 <= snapshot['active_count'] <= 8
                or snapshot.get('phase') not in {'LOADING_RETRIEVAL_MODEL', 'GENERATING_DRAFT', 'IDLE', 'MODEL_LOAD_FAILED'}):
            raise HTTPException(503, 'MODEL_STATUS_UNAVAILABLE')
        return {key: snapshot[key] for key in ('model_state', 'generation_busy', 'active_count', 'phase')} | {
            'requires_human_review': True, 'production_verified': False}

    @app.get('/v1/runtime/status')
    async def runtime_status(request: Request, principal=Depends(authorize)):
        request.state.outcome = 'SANITIZED_RUNTIME_STATUS'
        return runtime_snapshot(principal)

    @app.post('/v1/answer')
    async def answer(body: AnswerRequest, request: Request, principal=Depends(authorize)):
        if body.document_id not in principal['document_ids'] or body.document_id not in engines:
            raise HTTPException(403, 'DOCUMENT_ACCESS_DENIED')
        request.state.document_id = body.document_id
        if 'analyst' not in principal['roles']:
            raise HTTPException(403, 'DRAFT_AUTHOR_ROLE_REQUIRED')
        snapshot = runtime_snapshot(principal)
        if snapshot['model_state'] == 'LOADING':
            raise HTTPException(503, 'MODEL_INITIALIZING', headers={'Retry-After': '5'})
        if snapshot['model_state'] == 'FAILED':
            raise HTTPException(503, 'MODEL_UNAVAILABLE', headers={'Retry-After': '5'})
        return await answer_endpoint(body, request, principal)

    @app.get('/v1/reviews')
    @app.get('/v1/drafts')
    async def list_drafts(request: Request, principal=Depends(authorize)):
        rows = await bounded(locked_read, reviews().list_drafts, principal)
        request.state.outcome = 'REVIEW_SUMMARIES'
        return budget({'drafts': rows, **_FLAGS})

    @app.get('/v1/reviews/{draft_id}')
    @app.get('/v1/drafts/{draft_id}')
    async def get_draft(draft_id: str, request: Request, principal=Depends(authorize)):
        detail = await bounded(locked_read, reviews().get, principal, draft_id)
        request.state.document_id = detail['snapshot']['document_id']
        request.state.outcome = 'IMMUTABLE_REVIEW_DRAFT'
        return budget(detail)

    @app.get('/v1/documents/{document_id}/pdf')
    async def source_pdf(document_id: str, request: Request, principal=Depends(authorize)):
        if document_id not in principal['document_ids'] or document_id not in engines:
            raise HTTPException(403, 'DOCUMENT_ACCESS_DENIED')
        request.state.document_id = document_id
        engine = engines[document_id]
        path, digest = getattr(engine, 'document_pdf_path', None), getattr(engine, 'document_pdf_sha256', None)
        if path is None or digest is None:
            raise HTTPException(404, 'PDF_NOT_REGISTERED')
        byte_range = request.headers.get('range')
        if byte_range and not re.fullmatch(r'bytes=(?:[0-9]+-[0-9]*|-[0-9]+)', byte_range):
            raise HTTPException(416, 'SINGLE_BYTE_RANGE_REQUIRED')
        observed, release = await bounded(verify_registered_pdf, path, digest, policy.max_pdf_bytes,
            retain_slot=True, timeout_detail='DOCUMENT_VERIFICATION_TIMEOUT')
        request.state.outcome = 'SOURCE_PDF_VERIFIED'
        try:
            return LeasedFileResponse(path, media_type='application/pdf', filename=document_id + '.pdf',
                content_disposition_type='inline', stat_result=observed,
                headers={'X-Document-SHA256': digest}, release_slot=release,
                stream_timeout_seconds=policy.answer_timeout_seconds)
        except Exception:
            release()
            raise HTTPException(503, 'SERVICE_UNAVAILABLE') from None

    @app.get('/assets/pilot_a_v3/{name:path}', include_in_schema=False)
    async def assets(name: str):
        media = {'index.html': 'text/html', 'app.js': 'text/javascript', 'style.css': 'text/css'}
        path = root / name
        if (name not in media or not path.is_file() or path.is_symlink() or
                not path.resolve().is_relative_to(root) or any(parent.is_symlink() for parent in path.parents)):
            raise HTTPException(404, 'ASSET_NOT_FOUND')
        return FileResponse(path, media_type=media[name], headers={'Content-Security-Policy':
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self' blob:; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})

    @app.get('/v1/responsive/status')
    async def responsive_status():
        return {'version': 'pilot-a-v3-responsive', 'inference_modified': False,
                'independent_read_capacity': True, 'production_verified': False}

    return app
