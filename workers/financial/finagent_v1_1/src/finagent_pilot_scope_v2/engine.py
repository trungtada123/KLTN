"""Keep exact C5 request preparation; revise only source-label postprocessing."""
from types import SimpleNamespace

from finagent_pilot.retrieval import file_hash
from finagent_pilot_source_catalog_v5.engine import SourceCatalogEngineV5
from finagent_statement_lane import _scope
from finagent_primary_scope_v2 import refine_answer


class SourceScopeEngineV2(SourceCatalogEngineV5):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from source_id_contract_v1 import parse_id_answer

        def scoped_parse(raw, prepared):
            parsed = parse_id_answer(raw, prepared)
            scope = _scope(self.document_id)
            if scope is None:
                return parsed
            revised, decision = refine_answer(prepared, parsed, scope[0],
                confirmed=scope[1], parse=parse_id_answer)
            return {**revised, 'statement_answer_selection': decision}

        self.helpers['contract'] = SimpleNamespace(parse_id_answer=scoped_parse)
        for directory in ('finagent_pilot_scope_v2', 'finagent_primary_scope_v2'):
            for path in (self.root / 'src' / directory).glob('*.py'):
                self.implementation_pins[path.relative_to(self.root).as_posix()] = file_hash(path)
        self.verify()
