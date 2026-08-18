class FinAgentError(Exception):
    """Base exception mapped to a stable API error code."""


class InsufficientEvidenceError(FinAgentError):
    code = "FINANCIAL_EVIDENCE_INSUFFICIENT"
