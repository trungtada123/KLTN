"""Standard-library Python client; no network listener or scientific imports."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import uuid

MAX_FRAME_BYTES = 16 * 1024 * 1024
_METHODS = frozenset({'interpret_explicit', 'interpret', 'resolve', 'answer', 'search', 'highlight',
    'review', 'review_event', 'documents', 'status', 'pdf_info', 'page_image',
    'page_geometry', 'close'})


class FinAgentClientError(RuntimeError):
    """Safe integration error; never contains provider packets or credentials."""


class FinAgentWorkerError(FinAgentClientError):
    pass


def _seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError('timeout must be positive and finite')
    return float(value)


class FinAgentClient:
    def __init__(self, python_executable, bundle_root, actor_id='analyst',
                 runtime_dir=None, env=None, offline=False, startup_timeout=600,
                 timeout=330):
        self._lock = threading.RLock()
        self._messages = queue.Queue(maxsize=8)
        self._closed = False
        self._process = None
        self.timeout = _seconds(timeout)
        startup_timeout = _seconds(startup_timeout)
        if actor_id not in {'analyst', 'reviewer'} or type(offline) is not bool:
            raise ValueError('unsupported worker actor or offline mode')
        self.bundle_root = Path(bundle_root).resolve()
        executable = Path(python_executable).resolve()
        worker = self.bundle_root / 'integration' / 'worker.py'
        if not executable.is_file() or not worker.is_file():
            raise ValueError('research interpreter and worker must exist')
        environment = dict(os.environ)
        if env is not None:
            environment.update(env)
        # The host may be Python 3.12. Its site-packages must not leak into
        # the research interpreter. -I also disables user-site/PYTHON* imports.
        for name in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONUSERBASE', 'VIRTUAL_ENV'):
            environment.pop(name, None)
        command = [str(executable), '-I', '-B', str(worker),
                   '--bundle-root', str(self.bundle_root), '--actor', actor_id]
        if runtime_dir is not None:
            command.extend(['--runtime-dir', str(Path(runtime_dir).resolve())])
        if offline:
            command.append('--offline')
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        try:
            self._process = subprocess.Popen(command, cwd=self.bundle_root, env=environment,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=flags)
            threading.Thread(target=self._read, daemon=True, name='finagent-protocol-reader').start()
            ready = self._next(startup_timeout)
            if (ready.get('event') != 'ready' or ready.get('protocol_version') != 1
                    or not isinstance(ready.get('payload'), dict)):
                raise FinAgentClientError('Worker startup failed')
            self.ready = ready['payload']
        except Exception:
            self._terminate()
            raise

    def _read(self):
        try:
            while True:
                raw = self._process.stdout.readline(MAX_FRAME_BYTES + 2)
                if not raw:
                    raise EOFError()
                if len(raw) > MAX_FRAME_BYTES + 1 or not raw.endswith(b'\n'):
                    raise ValueError()
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError()
                self._messages.put_nowait(value)
        except Exception:
            try:
                self._messages.put_nowait(None)
            except queue.Full:
                pass

    def _next(self, timeout):
        try:
            packet = self._messages.get(timeout=timeout)
        except queue.Empty:
            self._terminate()
            raise FinAgentClientError('Worker response timeout; request was not retried') from None
        if packet is None:
            self._terminate()
            raise FinAgentClientError('Worker protocol closed or invalid')
        return packet

    def _call(self, method, params=None, *, timeout=None):
        with self._lock:
            if self._closed or self._process is None or self._process.poll() is not None:
                raise FinAgentClientError('Worker is closed')
            if method not in _METHODS or not isinstance(params or {}, dict):
                raise ValueError('unsupported worker operation')
            identity = uuid.uuid4().hex
            packet = {'id': identity, 'method': method, 'params': params or {}}
            raw = json.dumps(packet, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf8')
            if len(raw) > MAX_FRAME_BYTES:
                raise ValueError('worker request exceeds frame limit')
            try:
                self._process.stdin.write(raw + b'\n')
                self._process.stdin.flush()
            except (BrokenPipeError, OSError):
                self._terminate()
                raise FinAgentClientError('Worker input closed; request was not retried') from None
            reply = self._next(self.timeout if timeout is None else timeout)
            if reply.get('id') != identity or type(reply.get('ok')) is not bool:
                self._terminate()
                raise FinAgentClientError('Worker response identity mismatch')
            if not reply['ok']:
                error = reply.get('error_type')
                safe = error if isinstance(error, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,100}', error) else 'WorkerError'
                raise FinAgentWorkerError(safe)
            if 'result' not in reply:
                self._terminate()
                raise FinAgentClientError('Worker result missing')
            return reply['result']

    def interpret(self, document_id, question, context_session_id=None):
        return self._call('interpret', dict(document_id=document_id, question=question,
                                            context_session_id=context_session_id))

    def interpret_explicit(self, document_id, question):
        return self._call('interpret_explicit', dict(document_id=document_id, question=question))

    def resolve(self, document_id, session_id, expected_revision, selected_option_id=None, free_text=None):
        return self._call('resolve', dict(document_id=document_id, session_id=session_id,
            expected_revision=expected_revision, selected_option_id=selected_option_id, free_text=free_text))

    def answer(self, document_id, session_id, expected_revision):
        return self._call('answer', dict(document_id=document_id, session_id=session_id,
                                        expected_revision=expected_revision))

    def search(self, document_id, query, max_results=5):
        return self._call('search', dict(document_id=document_id, query=query, max_results=max_results))

    def highlight(self, document_id, draft_id, source_id):
        return self._call('highlight', dict(document_id=document_id, draft_id=draft_id, source_id=source_id))

    def review(self, draft_id):
        return self._call('review', dict(draft_id=draft_id))

    def review_event(self, draft_id, expected_revision, action, comment='', corrected_text=None):
        return self._call('review_event', dict(draft_id=draft_id, expected_revision=expected_revision,
            action=action, comment=comment, corrected_text=corrected_text))

    def documents(self):
        return self._call('documents')

    def status(self):
        return self._call('status')

    def pdf_info(self, document_id):
        return self._call('pdf_info', dict(document_id=document_id))

    def page_image(self, document_id, page):
        return self._call('page_image', dict(document_id=document_id, page=page))

    def page_geometry(self, document_id, page):
        return self._call('page_geometry', dict(document_id=document_id, page=page))

    def _terminate(self):
        self._closed = True
        process = self._process
        if process is None:
            return
        # Popen owns this exact child; no process enumeration/name matching.
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def close(self):
        with self._lock:
            if self._closed:
                return
            try:
                if self._process.poll() is None:
                    self._call('close', timeout=5)
                    self._process.wait(timeout=3)
            except (FinAgentClientError, subprocess.TimeoutExpired):
                pass
            finally:
                self._terminate()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
