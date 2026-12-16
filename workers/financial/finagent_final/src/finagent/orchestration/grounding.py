"""Exact cell17 inference-supporting grounding predicate."""
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/blocker_resolution/verified_component_bundle.json', 'artifact_sha256': 'c1d1dd19364802b4f60a2b7162abaf0c1a7712dd5e05555f660ee4451cb4cdd9', 'fragments': [{'name': 'candidate_has_grounding', 'kind': 'FunctionDef', 'source_line': 798, 'sha256': '82b5082d31d22c9c462c58ee179e0c2b05384842b51b9ebbf5530e8eeaa2e1db'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def grounding_predicate(CANDIDATE_META_BY_QA):

    def candidate_has_grounding(qa_id, evidence_id):
        meta = CANDIDATE_META_BY_QA.get(qa_id, {}).get(evidence_id)
        if meta is None:
            return False
        for field in ['page', 'page_number', 'grounding', 'source_grounding', 'source_groundings', 'table_id', 'block_id', 'source_unit_id']:
            if meta.get(field) is not None:
                return True
        return False
    return candidate_has_grounding
