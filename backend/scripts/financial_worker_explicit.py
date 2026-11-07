"""Private IPC intent ticket for a host-validated, explicit report question."""

from __future__ import annotations

from contextvars import ContextVar
from types import FunctionType

INTENT_ORIGIN = "HOST_EXPLICIT_REPORT_REQUEST"
_ORIGINAL_INTERPRETER: FunctionType | None = None
_EXPLICIT_REQUEST: ContextVar[tuple[str, str] | None] = ContextVar(
    "host_explicit_financial_request", default=None,
)


def _interpret_with_ticket(self, question, engine_or_context, history=(), *, record_id=None):
    ticket = _EXPLICIT_REQUEST.get()
    if ticket is None:
        # The revision's period overlay rebinds _interpret in these globals.
        # Honor that binding on the ordinary interpreter path as well.
        original = FunctionType(
            _ORIGINAL_INTERPRETER.__code__, globals(), _ORIGINAL_INTERPRETER.__name__,
            _ORIGINAL_INTERPRETER.__defaults__, _ORIGINAL_INTERPRETER.__closure__,
        )
        original.__kwdefaults__ = _ORIGINAL_INTERPRETER.__kwdefaults__
        return original(self, question, engine_or_context, history, record_id=record_id)
    document = (
        engine_or_context.get("document_id") if isinstance(engine_or_context, dict)
        else getattr(engine_or_context, "document_id", None)
    )
    if history or ticket != (document, question):
        raise ValueError("EXPLICIT_REQUEST_CONTEXT_MISMATCH")
    return {
        "action": "SEARCH", "original_question": question, "resolved_question": question,
        "clarification_target": "none", "confirmed_slots": {},
        "intent_confirmation": {"needed": False, "fields": [], "reason_codes": []},
        "facts": {
            "intent_origin": INTENT_ORIGIN,
            "explicit_request": {
                "document_id": document, "original_question": question,
                "history_used": False, "interpreter_provider_called": False,
            },
        },
    }


def apply_explicit_interpretation(feature_class=None, interpreter_class=None) -> None:
    """Extend this staged process, leaving normal HTTP interpretation unchanged."""
    if feature_class is None:
        from integration.finagent_feature import ResearchFeature

        feature_class = ResearchFeature
    if interpreter_class is None:
        from finagent_pilot_flash31_runtime.model import AIQuestionInterpreterRequirements

        interpreter_class = AIQuestionInterpreterRequirements
    original = interpreter_class.__call__
    namespace = {
        **original.__globals__, "_ORIGINAL_INTERPRETER": original,
        "_EXPLICIT_REQUEST": _EXPLICIT_REQUEST, "FunctionType": FunctionType,
        "INTENT_ORIGIN": INTENT_ORIGIN,
    }
    wrapped = FunctionType(
        _interpret_with_ticket.__code__, namespace, original.__name__,
        _interpret_with_ticket.__defaults__, _interpret_with_ticket.__closure__,
    )
    wrapped.__kwdefaults__ = _interpret_with_ticket.__kwdefaults__
    interpreter_class.__call__ = wrapped
    previous_methods = feature_class.methods

    def interpret_explicit(self, document_id, question):
        token = _EXPLICIT_REQUEST.set((document_id, question))
        try:
            return self._request(
                "POST", "/v1/query/interpret", {"document_id": document_id, "question": question},
            )
        finally:
            _EXPLICIT_REQUEST.reset(token)

    feature_class.interpret_explicit = interpret_explicit
    feature_class.methods = staticmethod(lambda: (*previous_methods(), "interpret_explicit"))
