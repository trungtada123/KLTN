"""Pin the transport and interpretation receipts without altering frozen code.

Prompt, generation limits, rate limits, intent guard and source constraints are
reused unchanged. No model fallback or shared module-global monkeypatching.
"""
from copy import deepcopy
from types import FunctionType

from finagent_pilot import provider as frozen_provider
from finagent_query_pilot_final import core as frozen_interpreter
from finagent_query_requirements import core as requirements

MODEL_ID = MODEL = 'gemini-3.1-flash-lite'


def _bind(function, environment=None):
    namespace = environment if environment is not None else {
        **function.__globals__, 'MODEL': MODEL_ID}
    result = FunctionType(function.__code__, namespace, function.__name__,
        function.__defaults__, function.__closure__)
    result.__kwdefaults__ = deepcopy(function.__kwdefaults__)
    result.__doc__ = function.__doc__
    return result


class CandidateAProvider(frozen_provider.CandidateAProvider):
    __init__ = _bind(frozen_provider.CandidateAProvider.__init__)
    status = _bind(frozen_provider.CandidateAProvider.status)


_INTERPRETER_ENV = {**frozen_interpreter._ENV, 'MODEL': MODEL_ID}
_validate_reply = _bind(frozen_interpreter.validate_reply, _INTERPRETER_ENV)
_INTERPRETER_ENV['validate_reply'] = _validate_reply
_interpret = _bind(frozen_interpreter.AIQuestionInterpreterConfirm.__call__,
    _INTERPRETER_ENV)


class AIQuestionInterpreterRequirements:
    interpreter_model = MODEL_ID
    __init__ = _bind(frozen_interpreter.AIQuestionInterpreterConfirm.__init__)

    def __call__(self, question, engine_or_context, history=(), *, record_id=None):
        context = (engine_or_context if isinstance(engine_or_context, dict)
            else requirements.build_context(engine_or_context))
        result = _interpret(self, question, context, history, record_id=record_id)
        try:
            return requirements.preserve_requirements(result, question, context, history)
        except requirements.ProposalValidationError as error:
            raise requirements.InterpreterUnavailable(
                'AI_INTERPRETER_CONTRACT_REJECTED:' + str(error)) from None


AIQuestionInterpreterConfirm = AIQuestionInterpreterRequirements
