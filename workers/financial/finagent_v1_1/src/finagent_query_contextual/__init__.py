"""AI request interpretation with a source-aware assumption confirmation gate."""
from .core import (AIQuestionInterpreterConfirm, InterpreterUnavailable, MODEL,
    ProposalValidationError, VERSION, build_context, experiment_policy,
    make_request, validate_reply)

__all__ = ['AIQuestionInterpreterConfirm', 'InterpreterUnavailable', 'MODEL',
    'ProposalValidationError', 'VERSION', 'build_context', 'experiment_policy',
    'make_request', 'validate_reply']
