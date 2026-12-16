"""Frozen input-repair pipeline with explicit FX scope and true 3.1 provenance."""
from types import FunctionType, SimpleNamespace

from finagent_pilot.engine import CandidateAEngine
from finagent_pilot_input_repair.engine import SourceInputRepairEngine
from finagent_pilot.retrieval import file_hash
from finagent_statement_lane import _scope
from finagent_pilot_task_completion import complete_request

from .model import MODEL_ID


def _model_bound(function):
    """Change only model receipt constants; never mutate frozen module globals."""
    cloned = FunctionType(function.__code__,
        {**function.__globals__, 'MODEL': MODEL_ID}, function.__name__,
        function.__defaults__, function.__closure__)
    cloned.__kwdefaults__ = function.__kwdefaults__
    return cloned


class Flash31ScopeEngine(SourceInputRepairEngine):
    search = _model_bound(CandidateAEngine.search)
    answer = _model_bound(CandidateAEngine.answer)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        def parse(raw, prepared):
            return parse_source_answer(raw, prepared, self.document_id)

        self.helpers['contract'] = SimpleNamespace(parse_id_answer=parse)
        for directory in ('finagent_pilot_flash31_runtime', 'finagent_pilot_flash31_scope'):
            for path in (self.root / 'src' / directory).glob('*.py'):
                self.implementation_pins[path.relative_to(self.root).as_posix()] = file_hash(path)
        self.verify()


def parse_source_answer(raw, prepared, document_id):
    """One shared seam for exact archived replay and fresh live responses."""
    from source_id_contract_v1 import parse_id_answer
    from finagent_pilot_flash31_scope import refine_answer
    parsed = parse_id_answer(raw, prepared)
    original_proposal = parsed.get('raw_model_output')
    scope = _scope(document_id)
    if scope is not None:
        parsed, selection = refine_answer(prepared, parsed, scope[0],
            confirmed=scope[1], parse=parse_id_answer)
        parsed = {**parsed, 'statement_answer_selection': selection}
        # Keep the genuine model proposal, including rejected citations,
        # separate from the backend's deterministic primary answer.
        if selection['action'] == 'REPLACE_PRIMARY':
            parsed = {**parsed, 'raw_model_output': original_proposal}
    parsed, completion = complete_request(prepared, parsed)
    return {**parsed, 'task_completion': completion}
