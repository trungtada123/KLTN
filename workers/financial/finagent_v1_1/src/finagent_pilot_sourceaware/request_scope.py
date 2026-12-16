"""Scope evidence from the current bound question, carried to the answer worker."""

from contextvars import ContextVar


ANSWER_SCOPE = ContextVar('pilot_sourceaware_answer_scope', default=None)
