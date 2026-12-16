"""Statement-lane engine with explicitly witnessed period/unit context."""
from types import SimpleNamespace
from pathlib import Path
import math

from finagent_pilot.retrieval import canonical_hash, file_hash
from finagent_statement_lane import StatementEngine


class ContextStatementEngine(StatementEngine):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        original = self.helpers['preparer'].build_case

        def prepare(question, row, **options):
            from .enrich import enrich
            from source_id_contract_v1 import build_id_request, validate_prepared_input
            from source_provider_schema_v1 import provider_schema
            case = original(question, row, **options)
            prepared = enrich(self.document, case['prepared'])
            validate_prepared_input(prepared)
            body = build_id_request(prepared)
            schema = body['generationConfig']['responseFormat']['text']
            schema['schema'] = provider_schema(schema['schema'])
            encoding = options['encoding']
            estimate = math.ceil(1.5 * sum(len(encoding.encode(part['text']))
                                for group in [body['systemInstruction'], *body['contents']] for part in group['parts']))
            return {**case, 'prepared': prepared, 'request_bodies': {'source_id': body},
                    'request_sha256': {'source_id': canonical_hash(body)}, 'input_token_estimates': {'source_id': estimate}}

        self.helpers['preparer'] = SimpleNamespace(build_case=prepare)
        source_dir = Path(__file__).parent
        self.implementation_pins.update({p.relative_to(self.root).as_posix(): file_hash(p)
                                         for p in source_dir.glob('*.py')})
        self.verify()
