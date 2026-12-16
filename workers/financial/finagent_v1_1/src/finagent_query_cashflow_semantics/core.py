"""Isolated C4 clone of C3, correcting cash-flow cash balance measure kinds.

V10's validation and facade code objects run with private dependency bindings;
the imported frozen modules are never monkeypatched. Their prompt, response
schema, model, temperature, history projection, and provider lifecycle remain
the same. Only the guard and confirmed comparison's temporal choice differ.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import FunctionType

from finagent_query_dialogue import core as v10
from finagent_query_dialogue.guard import fold, _clean_label
from .semantics import build_facts, prompt_facts
from .completion import _complete_confirmed_comparison

VERSION = 'ai_cashflow_query_semantics_v1'
MODEL = v10.MODEL
MAX_REQUEST_BYTES = v10.MAX_REQUEST_BYTES
SYSTEM_PROMPT = v10.SYSTEM_PROMPT
RESPONSE_SCHEMA = deepcopy(v10.RESPONSE_SCHEMA)
ProposalValidationError = v10.ProposalValidationError
InterpreterUnavailable = v10.InterpreterUnavailable

DEPENDENCY_PINS = {
    'src/finagent_query_dialogue/core.py': 'c448ace7665e72a96e365511621740ac26511e3edea41ddfba2870bed94474ed',
    'src/finagent_query_dialogue/guard.py': '262c201891f28c85d0b5bb6048d6b032772fe4881cf0c4cdb456c0efec901bc3',
    'src/finagent_query_dialogue/state.py': 'ed232affe174c314943985575cb436a8162caca9422e542bd5b37b824cd55474',
    'src/finagent_query_ai_v2/core.py': '54263dc85838e2ef82504aca43cbe65b2f1167caa4cb1a9036e918a397a94a8f',
    'src/finagent_pilot_clarify/understanding.py': 'd6893b61aa30fcf8e0daf6a4a592d57913d55423a08dbe0e541b06fe31db08e7',
    'scripts/source_context_resolver_v1.py': '9676a495823f2849117c37cb33b54ff6cabc9698c149ae54b3ad1cc034d17944',
    'scripts/source_witness_period_catalog_v2.py': '89b6b1b35efcd876427f7554a11cbd838e69b2beecc5d3a7445c488921f28e82',
    'scripts/source_metric_binding_v1.py': '4429479ca833ab812308ad7e5d411360720b8d40a6dea91b94c85b02a4a894d7',
    'src/finagent_v11/facts.py': '69ea65d1bd60cfdea4f63c539b23751661a31028659489bc0ffddbb49ba353f4',
}


def verify_dependencies():
    root = Path(__file__).resolve().parents[2]
    for name, expected in DEPENDENCY_PINS.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError('SOURCE_QUERY_SEMANTICS_DEPENDENCY_DRIFT:' + name)
    return deepcopy(DEPENDENCY_PINS)


verify_dependencies()


def build_context(engine):
    context = v10.build_context(engine)
    context['source_semantic_facts'] = build_facts(engine, context)
    return context


def make_request(question, context, history=()):
    body = v10.make_request(question, context, history)
    packet = json.loads(body['contents'][0]['parts'][0]['text'])
    facts = prompt_facts(context)
    # Enrich the existing label row instead of repeating all 200 labels. This
    # keeps the unchanged 64 KiB request budget available to user/history text.
    for row in packet['source_context']['metric_catalog']:
        row.update(facts.get(fold(_clean_label(row['label'])), {}))
    body['contents'][0]['parts'][0]['text'] = json.dumps(packet, ensure_ascii=False, allow_nan=False)
    v10._require(len(json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf8')) <= MAX_REQUEST_BYTES,
                 'REQUEST_BUDGET_EXCEEDED')
    return body


def _apply_guard(proposal, question, context, history):
    from .guard import guard_proposal
    return guard_proposal(proposal, question, context, history=history)


_ENV = dict(v10.__dict__)
_ENV.update(VERSION=VERSION, build_context=build_context, make_request=make_request,
            _apply_guard=_apply_guard, _complete_confirmed_comparison=_complete_confirmed_comparison)


def _bind(function):
    result = FunctionType(function.__code__, _ENV, function.__name__,
                          function.__defaults__, function.__closure__)
    result.__kwdefaults__ = deepcopy(function.__kwdefaults__)
    result.__doc__ = function.__doc__
    return result


validate_reply = _bind(v10.validate_reply)
_ENV['validate_reply'] = validate_reply


class AIQuestionInterpreterCashflowSemantics(v10.AIQuestionInterpreterConfirm):
    __call__ = _bind(v10.AIQuestionInterpreterConfirm.__call__)


AIQuestionInterpreterSourceSemantics = AIQuestionInterpreterCashflowSemantics
AIQuestionInterpreterConfirm = AIQuestionInterpreterCashflowSemantics


def experiment_policy():
    policy = v10.experiment_policy()
    policy.update(version=VERSION, source_only_row_semantics=True,
        cashflow_row_measure_kind=True, cashflow_balance_date_inference=False,
        source_semantics_financial_values=False, source_semantics_can_select_metric=False,
        source_semantics_require_in_process_proof=True,
        frozen_dependency_pins=deepcopy(DEPENDENCY_PINS),
        original_validation_code_sha256=DEPENDENCY_PINS['src/finagent_query_dialogue/core.py'])
    return policy
