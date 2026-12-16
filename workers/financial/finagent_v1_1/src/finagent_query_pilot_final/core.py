"""Isolated final-pilot interpretation fixes over the frozen C4 interpreter.

Prompt, model, schema, provider lifecycle, source fact attestation and dialogue
validation code stay pinned. Only the bounded backend semantic guard changes.
"""
from copy import deepcopy
import hashlib
from pathlib import Path
from types import FunctionType

from finagent_query_cashflow_semantics import core as previous
from .guard import guard_proposal
from .completion import _complete_confirmed_comparison

VERSION = 'ai_question_pilot_final_v1'
MODEL = previous.MODEL
MAX_REQUEST_BYTES = previous.MAX_REQUEST_BYTES
SYSTEM_PROMPT = previous.SYSTEM_PROMPT
RESPONSE_SCHEMA = deepcopy(previous.RESPONSE_SCHEMA)
ProposalValidationError = previous.ProposalValidationError
InterpreterUnavailable = previous.InterpreterUnavailable
build_context = previous.build_context
make_request = previous.make_request

DEPENDENCY_PINS = {**previous.DEPENDENCY_PINS,
    'src/finagent_query_cashflow_semantics/__init__.py': '5cae23e36b5cdefb663a7fa169e7efa6c2355bbe293b6e7814f938be19fa5897',
    'src/finagent_query_cashflow_semantics/core.py': '409726cc538074acaa891040989c94f37768d09a2b35e8fb4094a6f3a2107153',
    'src/finagent_query_cashflow_semantics/guard.py': '5537bad0e9dc1e102f92dce09b6dab3cf08fef491e1a2d7bb9e7af4ae612fb0c',
    'src/finagent_query_cashflow_semantics/semantics.py': 'bdb4291383cf5ba94ce6455bab00d1b3d389c77931ee0f55335214313b51fbef',
    'src/finagent_query_cashflow_semantics/completion.py': 'e206ff34cf821e9e1460ccc52427981a9672cf5cd8f1f328d517f4f4e9880266',
}


def verify_dependencies():
    root = Path(__file__).resolve().parents[2]
    for name, expected in DEPENDENCY_PINS.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError('PILOT_FINAL_QUERY_DEPENDENCY_DRIFT:' + name)
    return deepcopy(DEPENDENCY_PINS)


verify_dependencies()


def _apply_guard(proposal, question, context, history):
    return guard_proposal(proposal, question, context, history=history)


_ENV = dict(previous._ENV)
_ENV.update(VERSION=VERSION, build_context=build_context, make_request=make_request,
            _apply_guard=_apply_guard, _complete_confirmed_comparison=_complete_confirmed_comparison)


def _bind(function):
    result = FunctionType(function.__code__, _ENV, function.__name__,
                          function.__defaults__, function.__closure__)
    result.__kwdefaults__ = deepcopy(function.__kwdefaults__)
    result.__doc__ = function.__doc__
    return result


validate_reply = _bind(previous.validate_reply)
_ENV['validate_reply'] = validate_reply


class AIQuestionInterpreterPilotFinal(previous.AIQuestionInterpreterConfirm):
    __call__ = _bind(previous.AIQuestionInterpreterConfirm.__call__)


AIQuestionInterpreterConfirm = AIQuestionInterpreterPilotFinal
AIQuestionInterpreterSourceSemantics = AIQuestionInterpreterPilotFinal


def experiment_policy():
    policy = previous.experiment_policy()
    policy.update(version=VERSION, explicit_cumulative_periods=True,
        exact_negative_source_labels=True, explicit_whole_parent_source_row=True,
        affirmative_metric_family=True, frozen_dependency_pins=deepcopy(DEPENDENCY_PINS))
    return policy
