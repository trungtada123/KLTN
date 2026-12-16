"""Provider decoder projection only; full application validation stays unchanged.

Synthetic API probes found the nested bounded contracts rejected with HTTP400,
while both structurally identical unbounded contracts returned HTTP200. This
projection is explicit transport compatibility, never response repair or waiver.
"""
from copy import deepcopy

REMOVED_DECODER_CONSTRAINTS = frozenset({'minItems', 'maxItems', 'uniqueItems',
    'minLength', 'maxLength', 'minimum', 'maximum'})


def provider_schema(schema):
    if isinstance(schema, list):
        return [provider_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return deepcopy(schema)
    result = {}
    for key, value in schema.items():
        if key in REMOVED_DECODER_CONSTRAINTS:
            continue
        if key in ('properties', '$defs', 'definitions'):
            result[key] = {name: provider_schema(child) for name, child in value.items()}
        else:
            result[key] = provider_schema(value)
    return result
