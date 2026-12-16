"""AI question interpretation around the unchanged Candidate A answer service.

Clarification proposals never execute retrieval or generate financial answers.
Only the server's confirmed question can be submitted to the bound answer route.
"""
import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import secrets
import threading
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from finagent_pilot.api import AnswerRequest
from finagent_pilot_layered.api import create_app as create_layered_app


@dataclass(frozen=True)
class ClarificationPolicy:
    ttl_seconds: float = 600
    max_sessions: int = 200
    max_rounds: int = 4
    max_concurrency: int = 1
    timeout_seconds: float = 150
    queue_timeout_seconds: float = 0.1

    def __post_init__(self):
        for key, low, high in [('max_sessions', 1, 200), ('max_rounds', 1, 4), ('max_concurrency', 1, 1)]:
            if type(getattr(self, key)) is not int or not low <= getattr(self, key) <= high:
                raise ValueError('invalid clarification resource policy')
        for key, upper in [('ttl_seconds', 600), ('timeout_seconds', 150), ('queue_timeout_seconds', 5)]:
            value = getattr(self, key)
            if type(value) not in (float, int) or not math.isfinite(value) or not 0 < value <= upper:
                raise ValueError('invalid clarification timeout policy')


class InterpretRequest(AnswerRequest):
    context_session_id: str | None = Field(default=None, min_length=20, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    document_id: str = Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
    session_id: str = Field(min_length=20, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    expected_revision: int = Field(ge=1, le=32)


class ResolveRequest(SessionRequest):
    selected_option_id: str | None = Field(default=None, min_length=16, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    free_text: str | None = Field(default=None, min_length=1, max_length=1500)

    @field_validator('free_text')
    @classmethod
    def safe_text(cls, value):
        return None if value is None else AnswerRequest.safe_question(value)

    @model_validator(mode='after')
    def exactly_one(self):
        if (self.selected_option_id is None) == (self.free_text is None):
            raise ValueError('choose one option or enter free text')
        return self


class _Journal:
    def __init__(self, root):
        self.root = None if root is None else Path(root).absolute()
        if self.root is not None:
            if any(path.is_symlink() for path in [self.root, *self.root.parents]):
                raise ValueError('journal path must not contain symlinks')
            self.root.mkdir(parents=True, exist_ok=True)

    def append(self, value):
        if self.root is None:
            return
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True).encode('utf8') + b'\n'
        target = self.root / ('event_' + secrets.token_hex(20) + '.json')
        # Exclusive files preserve prior events; no event is rewritten.
        with target.open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())


def create_app(engines, credentials, *, audit_path=None, policy=None, review_store=None,
               static_root=None, visual_policy=None, read_policy=None, interpreter=None,
               clarification_journal_path=None, clarification_policy=None, clock=time.time):
    root = Path(static_root or Path(__file__).resolve().parents[2] / 'static/pilot_a_v9').resolve()
    app = create_layered_app(engines, credentials, audit_path=audit_path, policy=policy,
        review_store=review_store, static_root=root, visual_policy=visual_policy, read_policy=read_policy)
    session_route = next(route for route in app.routes if getattr(route, 'path', None) == '/v1/session')
    authorize = session_route.dependant.dependencies[0].call
    answer_endpoint = next(route.endpoint for route in app.routes if getattr(route, 'path', None) == '/v1/answer')
    # Retain the existing execution implementation privately, while requiring
    # every public generation request to bind to this server's confirmed query
    # session. The inherited direct route accepted an arbitrary question and
    # would otherwise bypass clarification and its one-shot submission guard.
    app.router.routes[:] = [route for route in app.router.routes
                            if getattr(route, 'path', None) != '/v1/answer']
    config = clarification_policy or ClarificationPolicy()
    journal, sessions, mutex = _Journal(clarification_journal_path), {}, threading.RLock()
    slots, inflight = asyncio.Semaphore(config.max_concurrency), set()

    def check_doc(document_id, request, principal):
        if document_id not in engines or document_id not in principal['document_ids']:
            raise HTTPException(403, 'DOCUMENT_ACCESS_DENIED')
        if 'analyst' not in principal['roles']:
            raise HTTPException(403, 'DRAFT_AUTHOR_ROLE_REQUIRED')
        request.state.document_id = document_id

    def emit(kind, session, request, **extra):
        event = {'event': kind, 'timestamp': datetime.fromtimestamp(clock(), timezone.utc).isoformat(),
            'request_id': request.state.request_id, 'session_id': session['session_id'],
            'principal_id': session['principal_id'], 'tenant_id': session['tenant_id'],
            'document_id': session['document_id'], 'revision': session['revision'],
            'original_question': session['original_question'], 'resolved_question': session.get('resolved_question'),
            'clarifications': deepcopy(session['clarifications']), 'human_acceptance': False,
            'semantic_answer_verified': False, 'ai_interpretation': deepcopy(session.get('ai_interpretation')),
            'intent_confirmation': deepcopy(session.get('intent_confirmation')),
            **extra}
        try:
            journal.append(event)
        except Exception:
            raise HTTPException(503, 'CLARIFICATION_AUDIT_UNAVAILABLE') from None

    def get_session(key, principal, document_id, revision=None):
        session = sessions.get(key)
        owner = (principal['tenant_id'], principal['principal_id'], document_id)
        if session is None or tuple(session[k] for k in ('tenant_id', 'principal_id', 'document_id')) != owner:
            raise HTTPException(404, 'QUERY_SESSION_NOT_FOUND')
        if clock() >= session['expires']:
            raise HTTPException(410, 'QUERY_SESSION_EXPIRED')
        if session['catalog_identity'] != engines[document_id].catalog_identity:
            raise HTTPException(409, 'QUERY_DOCUMENT_CHANGED_RESET_REQUIRED')
        if revision is not None and revision != session['revision']:
            raise HTTPException(409, 'QUERY_SESSION_STALE')
        return session

    def view(session):
        result = {'action': session['phase'], 'session_id': session['session_id'], 'revision': session['revision'],
            'document_id': session['document_id'], 'original_question': session['original_question'],
            'expires_at': datetime.fromtimestamp(session['expires'], timezone.utc).isoformat(),
            'rounds_remaining': max(0, config.max_rounds - session['rounds']),
            'production_verified': False, 'semantic_answer_verified': False,
            'interpreter': 'AI',
            'interpreter_model': (session.get('ai_interpretation') or {}).get('model', 'gemini-3.5-flash-lite'),
            'ai_interpretation': deepcopy(session.get('ai_interpretation'))}
        result['intent_confirmation'] = deepcopy(session.get('intent_confirmation', {
            'needed': False, 'fields': [], 'reason_codes': [], 'semantic_answer_verified': False}))
        if session['phase'] == 'SEARCH':
            result['resolved_question'] = session['resolved_question']
            result['query_context'] = {'session_id': session['session_id'], 'revision': session['revision'],
                'clarification_count': len(session['clarifications']), 'question_origin': 'SERVER_CONFIRMED_INTENT'}
        elif session['phase'] == 'CLARIFY':
            result.update(prompt=session['prompt'], options=[{'id': key, 'label': value['label']}
                for key, value in session['options'].items()])
        return result

    async def interpret(question, engine, history):
        if interpreter is None:
            raise HTTPException(503, 'QUESTION_INTERPRETER_UNAVAILABLE')
        try:
            await asyncio.wait_for(slots.acquire(), config.queue_timeout_seconds)
        except (TimeoutError, asyncio.TimeoutError):
            raise HTTPException(503, 'QUESTION_INTERPRETATION_BUSY') from None
        task = asyncio.create_task(asyncio.to_thread(interpreter, question, engine, deepcopy(history)))
        inflight.add(task)

        def done(completed):
            inflight.discard(completed)
            slots.release()
            if not completed.cancelled():
                completed.exception()
        task.add_done_callback(done)
        try:
            return await asyncio.wait_for(asyncio.shield(task), config.timeout_seconds)
        except (TimeoutError, asyncio.TimeoutError):
            raise HTTPException(504, 'QUESTION_INTERPRETATION_TIMEOUT') from None
        except Exception:
            raise HTTPException(503, 'QUESTION_INTERPRETATION_UNAVAILABLE') from None

    def accept_proposal(session, proposal, request):
        if not isinstance(proposal, dict) or proposal.get('action') not in {'SEARCH', 'CLARIFY'}:
            raise HTTPException(503, 'QUESTION_INTERPRETATION_INVALID')
        action = proposal['action']
        facts = proposal.get('facts', {})
        if not isinstance(facts, dict) or len(json.dumps(facts, ensure_ascii=False)) > 16000:
            raise HTTPException(503, 'QUESTION_INTERPRETATION_INVALID')
        session['facts'] = deepcopy(facts)
        # Only this tiny metadata projection is public/journalled. Raw provider
        # packets, errors, usage and secrets do not cross the response boundary.
        raw_ai = proposal.get('ai_interpretation')
        raw_ai = raw_ai if isinstance(raw_ai, dict) else {}
        ai_status = raw_ai.get('status', proposal.get('status', 'INTERPRETED'))
        allowed_statuses = {'VALIDATED_INTERPRETATION', 'INTERPRETED', 'SEARCH', 'CLARIFY'}
        session['ai_interpretation'] = {'interpreter': 'AI', 'model': 'gemini-3.5-flash-lite',
            'status': ai_status if ai_status in allowed_statuses else 'INTERPRETED',
            'semantic_intent_verified': False}
        raw_confirmation = proposal.get('intent_confirmation') or {}
        if not isinstance(raw_confirmation, dict):
            raise HTTPException(503, 'QUESTION_INTERPRETATION_INVALID')
        if action == 'SEARCH' and (raw_confirmation.get('needed') is True or raw_confirmation.get('required') is True):
            raise HTTPException(503, 'QUESTION_CONFIRMATION_REQUIRED')
        fields = raw_confirmation.get('fields', [])
        reasons = raw_confirmation.get('reason_codes', [])
        if (not isinstance(fields, list) or len(fields) > 6 or any(value not in
                {'metric', 'period', 'scope', 'basis', 'reference', 'other'} for value in fields)
                or not isinstance(reasons, list) or len(reasons) > 12
                or any(not isinstance(value, str) or not 0 < len(value) <= 100 for value in reasons)):
            raise HTTPException(503, 'QUESTION_INTERPRETATION_INVALID')
        session['intent_confirmation'] = {'needed': action == 'CLARIFY', 'fields': fields,
            'reason_codes': reasons, 'semantic_answer_verified': False}
        if action == 'SEARCH':
            resolved = proposal.get('resolved_question', session['original_question'])
            if not isinstance(resolved, str) or not 0 < len(resolved) <= 4000:
                raise HTTPException(503, 'QUESTION_INTERPRETATION_INVALID')
            AnswerRequest.safe_question(resolved)
            # This new API accepts only its injected AI adapter. The adapter's
            # validated query is authoritative for retrieval, while the user's
            # original wording remains separately preserved in every session.
            # The old rules API and its exact-passthrough policy are unchanged.
            session.update(phase='SEARCH', resolved_question=resolved, options={})
        else:
            if session['rounds'] >= config.max_rounds:
                session['phase'] = 'LIMIT_REACHED'
                emit('CLARIFICATION_LIMIT_REACHED', session, request)
                raise HTTPException(409, 'CLARIFICATION_LIMIT_REACHED')
            prompt, options = proposal.get('prompt'), proposal.get('options', [])
            if not isinstance(prompt, str) or not 0 < len(prompt) <= 1500 or not isinstance(options, list) or len(options) > 8:
                raise HTTPException(503, 'QUESTION_INTERPRETATION_INVALID')
            AnswerRequest.safe_question(prompt)
            stored = {}
            for item in options:
                if (not isinstance(item, dict) or not isinstance(item.get('label'), str)
                        or not isinstance(item.get('value'), str) or not 0 < len(item['label']) <= 240
                        or not 0 < len(item['value']) <= 1500):
                    raise HTTPException(503, 'QUESTION_INTERPRETATION_INVALID')
                AnswerRequest.safe_question(item['label'])
                AnswerRequest.safe_question(item['value'])
                stored[secrets.token_urlsafe(18)] = {'label': item['label'], 'value': item['value']}
            session.update(phase='CLARIFY', prompt=prompt, options=stored, rounds=session['rounds'] + 1)
        session['revision'] += 1
        emit('QUESTION_' + action, session, request, facts=facts)
        return view(session)

    async def run_proposal(session, request):
        try:
            # Original wording stays authoritative; history contains only explicit
            # user clarifications and confirmed server-side conversation intent.
            result = await interpret(session['original_question'], engines[session['document_id']],
                session['context_history'] + session['clarifications'])
            with mutex:
                return accept_proposal(session, result, request)
        except BaseException as error:
            with mutex:
                if session['phase'] not in {'LIMIT_REACHED', 'INTERPRETATION_FAILED'}:
                    session['phase'] = 'INTERPRETATION_FAILED'
                    emit('INTERPRETATION_FAILED', session, request)
            if isinstance(error, (ValueError, TypeError, OverflowError)):
                raise HTTPException(503, 'QUESTION_INTERPRETATION_INVALID') from None
            raise

    @app.post('/v1/query/interpret')
    async def query_interpret(body: InterpretRequest, request: Request, principal=Depends(authorize)):
        check_doc(body.document_id, request, principal)
        with mutex:
            for key in list(sessions):
                if clock() >= sessions[key]['expires']:
                    del sessions[key]
            context = []
            if body.context_session_id:
                prior = get_session(body.context_session_id, principal, body.document_id)
                if prior['phase'] not in {'SEARCH', 'ANSWER_COMPLETE'}:
                    raise HTTPException(409, 'CONFIRMED_QUERY_CONTEXT_REQUIRED')
                context = [{'kind': 'confirmed_intent', 'document_id': body.document_id, 'confirmed': True,
                    'original_question': prior['original_question'], 'resolved_question': prior['resolved_question'],
                    'facts': deepcopy(prior.get('facts', {})), 'slots': deepcopy(prior.get('facts', {}))}]
            if len(sessions) >= config.max_sessions:
                raise HTTPException(503, 'QUERY_SESSION_CAPACITY_EXHAUSTED')
            key = secrets.token_urlsafe(32)
            session = {'session_id': key, 'document_id': body.document_id,
                'principal_id': principal['principal_id'], 'tenant_id': principal['tenant_id'],
                'original_question': body.question, 'expires': clock() + config.ttl_seconds,
                'catalog_identity': deepcopy(engines[body.document_id].catalog_identity),
                'revision': 0, 'rounds': 0, 'clarifications': [], 'context_history': context, 'phase': 'ANALYZING'}
            sessions[key] = session
            emit('INTERPRETATION_STARTED', session, request)
        return await run_proposal(session, request)

    @app.post('/v1/query/resolve')
    async def query_resolve(body: ResolveRequest, request: Request, principal=Depends(authorize)):
        check_doc(body.document_id, request, principal)
        with mutex:
            session = get_session(body.session_id, principal, body.document_id, body.expected_revision)
            if session['phase'] != 'CLARIFY':
                raise HTTPException(409, 'QUERY_NOT_AWAITING_CLARIFICATION')
            if body.selected_option_id is not None:
                option = session['options'].get(body.selected_option_id)
                if option is None:
                    raise HTTPException(409, 'QUERY_OPTION_STALE_OR_UNKNOWN')
                value, origin = option['value'], 'SERVER_OPTION_SELECTED_BY_USER'
            else:
                value, origin = body.free_text, 'USER_FREE_TEXT'
            if len(session['original_question']) + sum(len(item['value']) for item in session['clarifications']) + len(value) > 3800:
                raise HTTPException(422, 'CLARIFIED_QUESTION_TOO_LONG')
            session['clarifications'].append({'kind': 'user_clarification', 'value': value,
                'confirmed': True, 'document_id': body.document_id, 'origin': origin})
            session['phase'] = 'ANALYZING'
            emit('USER_CLARIFIED', session, request, selection_origin=origin)
        return await run_proposal(session, request)

    @app.post('/v1/query/answer')
    async def query_answer(body: SessionRequest, request: Request, principal=Depends(authorize)):
        check_doc(body.document_id, request, principal)
        with mutex:
            session = get_session(body.session_id, principal, body.document_id, body.expected_revision)
            if session['phase'] != 'SEARCH':
                raise HTTPException(409, {'code': 'QUERY_ALREADY_SUBMITTED_OR_NOT_READY',
                    'draft_id': session.get('draft_id')})
            session['phase'] = 'SENDING'
            session['answer_request_id'] = request.state.request_id
            emit('BOUND_ANSWER_SUBMITTED', session, request)
            question = session['resolved_question']
        try:
            result = await answer_endpoint(AnswerRequest(document_id=body.document_id, question=question), request, principal)
            with mutex:
                session['phase'] = 'ANSWER_COMPLETE'
                session['draft_id'] = result.get('review', {}).get('draft_id')
                emit('BOUND_ANSWER_COMPLETED', session, request, draft_id=session['draft_id'])
            return result | {'query_context': {'session_id': body.session_id, 'revision': session['revision'],
                'original_question': session['original_question'], 'resolved_question': question,
                'clarifications': deepcopy(session['clarifications']),
                'ai_interpretation': deepcopy(session.get('ai_interpretation')),
                'semantic_answer_verified': False}}
        finally:
            with mutex:
                if session['phase'] == 'SENDING':
                    # A timed-out underlying worker may still save a draft. Do
                    # not submit it again on a client retry with the same intent.
                    session['phase'] = 'ANSWER_FAILED_RECONCILE'
                    emit('BOUND_ANSWER_TERMINAL_FAILURE', session, request,
                        answer_request_id=session['answer_request_id'])

    @app.get('/assets/pilot_a_v9/{name:path}', include_in_schema=False)
    async def assets(name: str):
        media = {'index.html': 'text/html', 'app.js': 'text/javascript', 'style.css': 'text/css'}
        path = root / name
        if (name not in media or not path.is_file() or path.is_symlink()
                or not path.resolve().is_relative_to(root) or any(parent.is_symlink() for parent in path.parents)):
            raise HTTPException(404, 'ASSET_NOT_FOUND')
        return FileResponse(path, media_type=media[name], headers={'Content-Security-Policy':
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self' blob:; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})

    @app.get('/v1/query/status')
    @app.get('/v1/clarification/status')
    @app.get('/v1/ai-interpretation/status')
    async def query_status():
        return {'version': 'pilot-a-v9-confirm-ready', 'selective_clarification': True,
            'interpreter': 'AI', 'model': 'gemini-3.5-flash-lite', 'interpreter_model': 'gemini-3.5-flash-lite',
            'rules_fallback': False,
            'retrieval_modified': False, 'production_verified': False, 'semantic_answer_verified': False}

    return app
