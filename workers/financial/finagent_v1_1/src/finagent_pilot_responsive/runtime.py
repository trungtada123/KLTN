"""Operational status around unchanged inference, without exposing questions."""
import threading


class RuntimeUnavailable(RuntimeError):
    pass


class RuntimeMonitor:
    def __init__(self):
        self._lock = threading.RLock()
        self._model_state = 'LOADING'
        self._active_count = 0
        self._warmup_started = False

    def snapshot(self, principal=None):
        with self._lock:
            phase = ('LOADING_RETRIEVAL_MODEL' if self._model_state == 'LOADING' else
                     'MODEL_LOAD_FAILED' if self._model_state == 'FAILED' else
                     'GENERATING_DRAFT' if self._active_count else 'IDLE')
            return {'model_state': self._model_state, 'generation_busy': self._active_count > 0,
                    'active_count': self._active_count, 'phase': phase,
                    'requires_human_review': True, 'production_verified': False}

    def warmup(self, owner, on_failure=None):
        with self._lock:
            if self._warmup_started:
                return
            self._warmup_started = True
        try:
            # Only load the exact already-pinned encoder. No query, model
            # generation, embeddings, ranking, answer or benchmark is run here.
            with owner.lock:
                owner.model()
        except Exception as exc:
            with self._lock:
                self._model_state = 'FAILED'
            if on_failure is not None:
                on_failure(type(exc).__name__)
        else:
            with self._lock:
                self._model_state = 'READY'

    def begin(self):
        with self._lock:
            if self._model_state != 'READY':
                raise RuntimeUnavailable('retrieval model is not ready')
            self._active_count += 1

    def end(self):
        with self._lock:
            if self._active_count <= 0:
                raise RuntimeError('generation status lease differs')
            self._active_count -= 1


class MonitoredEngine:
    def __init__(self, engine, runtime):
        self._engine, self._runtime = engine, runtime

    def __getattr__(self, name):
        return getattr(self._engine, name)

    def answer(self, question, **kwargs):
        self._runtime.begin()
        try:
            return self._engine.answer(question, **kwargs)
        finally:
            self._runtime.end()

    def search(self, query, max_results=5):
        self._runtime.begin()
        try:
            return self._engine.search(query, max_results)
        finally:
            self._runtime.end()
