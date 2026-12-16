"""Targeted Python-file boundary for pilot sources; not an OS/wire sandbox."""
import json
import os
from pathlib import Path
import sys
import threading
import time

class PilotSourceAudit:
    def __init__(self, path, *, source_paths=(), output_root=None):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open('x', encoding='utf8')
        self.sources = {str(Path(p).resolve()) for p in source_paths}
        self.output_root = Path(output_root).resolve() if output_root else None
        self.local = threading.local()
        self.lock = threading.RLock()
        self.active = True
        self.denied_count = 0
        self.source_events = 0
        self._record('PILOT_AUDIT_OPENED', scope='TARGETED_PYTHON_FILE_EVENTS_NOT_OS_OR_WIRE_AUDIT')

    @staticmethod
    def forbidden(path):
        text = str(path).replace('\\', '/').casefold()
        name = path.name.casefold()
        return (PilotSourceAudit.always_forbidden(path)
                or name == 'query_embeddings.npy' or name in {'terminal_outcomes.jsonl', 'dense_top20.jsonl',
                    'bm25_top20.jsonl', 'rrf_rankings.jsonl', 'raw_top5.jsonl', 'indexed_raw_top5.jsonl'}
                or '/evaluation/' in text and path.suffix.casefold() not in {'.py', '.pyc', '.md'})

    @staticmethod
    def always_forbidden(path):
        parts = str(path).replace('\\', '/').casefold().split('/')
        return (any(part.startswith(('qa_gold', 'fpt')) for part in parts)
                or '/datasets/unseen/' in '/'.join(parts))

    def _record(self, event, **fields):
        if getattr(self.local, 'busy', False):
            return
        self.local.busy = True
        try:
            with self.lock:
                self.stream.write(json.dumps({'event': event, 'at_epoch': time.time(), **fields}, ensure_ascii=False) + '\n')
                self.stream.flush()
                os.fsync(self.stream.fileno())
        finally:
            self.local.busy = False

    def install(self):
        def observe(event, args):
            if not self.active or getattr(self.local, 'busy', False) or event != 'open' or not args or isinstance(args[0], int):
                return
            try:
                path = Path(args[0]).resolve()
            except (TypeError, ValueError, OSError):
                return
            mode = str(args[1] or '')
            flags = args[2] if len(args) > 2 else 0
            readable = ('r' in mode or '+' in mode) if mode else (
                flags & getattr(os, 'O_ACCMODE', os.O_WRONLY | os.O_RDWR)) != os.O_WRONLY
            # This boundary protects inference from benchmark data. The pilot's
            # own append-only records remain readable for authenticated review.
            own_output = self.output_root is not None and path.is_relative_to(self.output_root)
            if readable and (self.always_forbidden(path) or (not own_output and self.forbidden(path))):
                self.denied_count += 1
                self._record('DENIED_FORBIDDEN_RESEARCH_READ', path=str(path))
                raise PermissionError('PILOT_SOURCE_BOUNDARY_DENIED')
            if readable and str(path) in self.sources:
                self.source_events += 1
                self._record('REGISTERED_SOURCE_READ', path=str(path))
        sys.addaudithook(observe)

    def close(self):
        if self.active:
            self._record('PILOT_AUDIT_CLOSED', denied_count=self.denied_count, registered_source_events=self.source_events)
            self.active = False
            self.stream.close()
