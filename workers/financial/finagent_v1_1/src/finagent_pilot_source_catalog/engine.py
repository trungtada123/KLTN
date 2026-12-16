"""Reuse the measured C2 engine; replace only pure source/proof seams."""
from pathlib import Path
from types import FunctionType, SimpleNamespace
from copy import deepcopy
import json
import math

from finagent_pilot.retrieval import file_hash, canonical_hash
from finagent_statement_context.engine import ContextStatementEngine
from finagent_statement_lane import StatementLaneRetrieval, _scope
from finagent_statement_catalog_v2 import choose, VERSION


class WholeTableRetrieval(StatementLaneRetrieval):
    # Same frozen Dense/BM25/RRF and at-most-one witnessed Top5 slot. Bind the
    # new table-grain witness predicate without modifying the measured module.
    retrieve = FunctionType(StatementLaneRetrieval.retrieve.__code__,
        {**StatementLaneRetrieval.retrieve.__globals__, 'choose': choose, 'VERSION': VERSION},
        StatementLaneRetrieval.retrieve.__name__, StatementLaneRetrieval.retrieve.__defaults__,
        StatementLaneRetrieval.retrieve.__closure__)


class SourceCatalogEngine(ContextStatementEngine):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.retrieval = WholeTableRetrieval(self.retrieval.base, self.document,
            self.helpers['resolver'].resolve_source_context)
        original_prepare = self.helpers['preparer'].build_case

        def prepare(question, row, **options):
            case = original_prepare(question, row, **options)
            scope = _scope(self.document_id)
            if scope is None:
                return case
            from source_id_contract_v1 import build_id_request, validate_prepared_input
            from source_provider_schema_v1 import provider_schema
            prepared = deepcopy(case['prepared'])
            payload = prepared['evidence_payload']
            payload['user_request'] = {'original_question': scope[0],
                'confirmed_clarifications': list(scope[1]), 'resolved_search_query': payload['question'],
                'origin': 'SERVER_BOUND_SAME_DOCUMENT_USER_TEXT',
                'model_proposal_is_user_confirmation': False}
            prepared['context_sha256'] = canonical_hash(payload)
            prepared['user_prompt'] = ('CÂU HỎI:\n' + payload['question']
                + '\n\nRAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n'
                + json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))
            prepared['plain_user_prompt'] = prepared['user_prompt']
            validate_prepared_input(prepared)
            body = build_id_request(prepared)
            schema = body['generationConfig']['responseFormat']['text']
            schema['schema'] = provider_schema(schema['schema'])
            estimate = math.ceil(1.5 * sum(len(options['encoding'].encode(part['text']))
                for group in [body['systemInstruction'], *body['contents']] for part in group['parts']))
            return {**case, 'prepared': prepared, 'request_bodies': {'source_id': body},
                    'request_sha256': {'source_id': canonical_hash(body)},
                    'input_token_estimates': {'source_id': estimate}}

        self.helpers['preparer'] = SimpleNamespace(build_case=prepare)
        # Keep model contract failures visible. A malformed source ID is not
        # authority to reconstruct a different request or silently drop an
        # unrecognized second metric, currency conversion or calculation.
        for directory in ('finagent_pilot_source_catalog', 'finagent_statement_catalog_v2'):
            for path in (self.root / 'src' / directory).glob('*.py'):
                self.implementation_pins[path.relative_to(self.root).as_posix()] = file_hash(path)
        self.verify()
