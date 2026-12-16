"""Preserve user-owned requirements after the pinned AI/ambiguity guard."""
from .core import (AIQuestionInterpreterConfirm, AIQuestionInterpreterRequirements,
    MODEL, VERSION, SYSTEM_PROMPT, RESPONSE_SCHEMA, MAX_REQUEST_BYTES,
    ProposalValidationError, InterpreterUnavailable, build_context, make_request,
    validate_reply, preserve_requirements, experiment_policy)

__all__ = ['AIQuestionInterpreterConfirm', 'AIQuestionInterpreterRequirements',
    'MODEL', 'VERSION', 'SYSTEM_PROMPT', 'RESPONSE_SCHEMA', 'MAX_REQUEST_BYTES',
    'ProposalValidationError', 'InterpreterUnavailable', 'build_context',
    'make_request', 'validate_reply', 'preserve_requirements', 'experiment_policy']
