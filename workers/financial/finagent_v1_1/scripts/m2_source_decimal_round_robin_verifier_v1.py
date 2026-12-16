"""M2/B registered-order checker; reuses all pinned A/v2 transport checks.

This is selected before any B HTTP request, never inferred from observations.
"""
from m2_round_robin_transport_verifier_v2 import (
    verify_transport as _verified_transport, _verify_registered_order,
    LEGACY_SOURCE_SHA256,
)

CLASSIFICATION='M2_B_PREGEN_REGISTERED_ROUND_ROBIN_REUSE_V1'

def verify_transport(path,expected,policy,registered_record_order):
    receipt=_verified_transport(path,expected,policy,registered_record_order)
    receipt['B_order_verifier_classification']=CLASSIFICATION
    return receipt
