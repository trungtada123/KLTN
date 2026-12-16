"""Keep raw Top5; add only proven canonical sibling-table context to the input."""
from types import SimpleNamespace
import json
import math

from finagent_pilot_final.engine import FinalPilotEngine
from finagent_pilot.retrieval import canonical_hash, file_hash
from finagent_statement_lane import _scope
from finagent_pilot_task_completion import complete_request


class SourceInputRepairEngine(FinalPilotEngine):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        previous = self.helpers['preparer'].build_case

        def prepare(question, row, **options):
            from finagent_table_input_recovery import enrich
            from finagent_explicit_source_context import enrich as enforce_required_source
            from source_id_contract_v1 import build_id_request, validate_prepared_input
            from source_provider_schema_v1 import provider_schema
            from finagent_input_citation_v2 import constrain_request, constraint_record
            case = previous(question, row, **options)
            prepared = enrich(self.document, case['prepared'])
            prepared = enforce_required_source(self.document, prepared)
            if prepared == case['prepared']:
                return case
            validate_prepared_input(prepared)
            body = build_id_request(prepared)
            text_format = body['generationConfig']['responseFormat']['text']
            text_format['schema'] = provider_schema(text_format['schema'])
            body = constrain_request(prepared, body)
            prepared['citation_id_constraint'] = constraint_record(prepared, body)
            serialized = json.dumps(body, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False)
            estimate = math.ceil(1.5 * len(options['encoding'].encode(serialized)))
            return {**case, 'prepared': prepared, 'request_bodies': {'source_id': body},
                    'request_sha256': {'source_id': canonical_hash(body)},
                    'input_token_estimates': {'source_id': estimate}}

        self.helpers['preparer'] = SimpleNamespace(build_case=prepare)
        # Parse the raw proposal once. A pre-context scope pass could otherwise
        # discard it before the separately admitted source is inspected.
        def parse(raw, prepared):
            from source_id_contract_v1 import parse_id_answer
            from .scope import refine_answer
            parsed = parse_id_answer(raw, prepared)
            original_proposal = parsed.get('raw_model_output')
            scope = _scope(self.document_id)
            if scope is not None:
                parsed, selection = refine_answer(prepared, parsed, scope[0],
                    confirmed=scope[1], parse=parse_id_answer)
                parsed = {**parsed, 'statement_answer_selection': selection}
                if selection['action'] == 'REPLACE_PRIMARY' and prepared.get('explicit_source_context_recovery'):
                    parsed = {**parsed, 'raw_model_output': original_proposal}
            parsed, completion = complete_request(prepared, parsed)
            return {**parsed, 'task_completion': completion}
        self.helpers['contract'] = SimpleNamespace(parse_id_answer=parse)
        for directory in ('finagent_pilot_input_repair', 'finagent_table_input_recovery',
                          'finagent_query_requirements', 'finagent_explicit_source_context'):
            for path in (self.root / 'src' / directory).glob('*.py'):
                self.implementation_pins[path.relative_to(self.root).as_posix()] = file_hash(path)
        self.verify()
