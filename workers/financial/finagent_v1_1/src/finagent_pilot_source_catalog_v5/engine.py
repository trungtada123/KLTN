"""Reuse C4 while changing only table admission and citation decoder schema."""
from copy import deepcopy
import json
import math
from types import FunctionType, SimpleNamespace

from finagent_pilot.retrieval import canonical_hash, file_hash
from finagent_pilot_source_catalog.engine import SourceCatalogEngine
from finagent_statement_lane import StatementLaneRetrieval
from finagent_statement_catalog_v3 import VERSION, choose
from finagent_input_citation_v2 import constrain_request, constraint_record


class ScopedWholeTableRetrieval(StatementLaneRetrieval):
    retrieve = FunctionType(StatementLaneRetrieval.retrieve.__code__,
        {**StatementLaneRetrieval.retrieve.__globals__, 'choose': choose, 'VERSION': VERSION},
        StatementLaneRetrieval.retrieve.__name__, StatementLaneRetrieval.retrieve.__defaults__,
        StatementLaneRetrieval.retrieve.__closure__)


class SourceCatalogEngineV5(SourceCatalogEngine):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.retrieval = ScopedWholeTableRetrieval(self.retrieval.base, self.document,
            self.helpers['resolver'].resolve_source_context)
        prior_prepare = self.helpers['preparer'].build_case

        def prepare(question, row, **options):
            case = prior_prepare(question, row, **options)
            prepared = deepcopy(case['prepared'])
            body = constrain_request(prepared, case['request_bodies']['source_id'])
            # This is backend provenance, not an extra model instruction or a
            # change to the factual evidence payload/context fingerprint.
            prepared['citation_id_constraint'] = constraint_record(prepared, body)
            serialized = json.dumps(body, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False)
            estimate = math.ceil(1.5 * len(options['encoding'].encode(serialized)))
            return {**case, 'prepared': prepared,
                'request_bodies': {'source_id': body},
                'request_sha256': {'source_id': canonical_hash(body)},
                'input_token_estimates': {'source_id': estimate}}

        self.helpers['preparer'] = SimpleNamespace(build_case=prepare)
        for directory in ('finagent_pilot_source_catalog_v5',
                          'finagent_statement_catalog_v3', 'finagent_input_citation_v2'):
            for path in (self.root / 'src' / directory).glob('*.py'):
                self.implementation_pins[path.relative_to(self.root).as_posix()] = file_hash(path)
        self.verify()
