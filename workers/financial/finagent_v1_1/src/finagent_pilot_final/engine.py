"""Keep measured retrieval/source contracts; complete explicit sourced tasks."""
from types import SimpleNamespace
from finagent_pilot.retrieval import file_hash
from finagent_pilot_scope_v2.engine import SourceScopeEngineV2
from finagent_pilot_task_completion import complete_request


class FinalPilotEngine(SourceScopeEngineV2):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        scoped_parse = self.helpers['contract'].parse_id_answer

        def parse(raw, prepared):
            prior = scoped_parse(raw, prepared)
            result, decision = complete_request(prepared, prior)
            return {**result, 'task_completion': decision}

        self.helpers['contract'] = SimpleNamespace(parse_id_answer=parse)
        for directory in ('finagent_pilot_final', 'finagent_query_pilot_final',
                          'finagent_pilot_task_completion'):
            for path in (self.root / 'src' / directory).glob('*.py'):
                self.implementation_pins[path.relative_to(self.root).as_posix()] = file_hash(path)
        self.verify()
