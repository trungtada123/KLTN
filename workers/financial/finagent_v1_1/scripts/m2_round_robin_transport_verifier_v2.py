"""Explicit operations correction for M2's preregistered round-robin order.

Only the legacy sorted-ID assertion changes, to require the registered logical
order with contiguous transport retries. All journal, deadline, source-body,
response, model, retry, pacing, RPM and token checks remain the legacy code.
No request, prediction, parser, Gold or semantic evaluation is changed here.
"""
import ast
import hashlib
import inspect
from pathlib import Path
import textwrap

try:
    from scripts import verify_citation_answer_run_v1 as legacy
except ModuleNotFoundError:
    import verify_citation_answer_run_v1 as legacy


CLASSIFICATION = 'M2_POSTGEN_PRE_GOLD_REGISTERED_ORDER_VERIFIER_CORRECTION_NOT_ALGORITHM_TUNING'
LEGACY_SOURCE_SHA256 = '334e91ab8ebb80621c4ecd49512906f59220120e13dacb1da5c7686018731baa'


def _verify_registered_order(starts, registered_record_order):
    """Same exact logical matrix, no skipped/revisited/reordered completed IDs."""
    if (not isinstance(registered_record_order, list) or not registered_record_order
            or any(not isinstance(x, str) or not x for x in registered_record_order)
            or len(registered_record_order) != len(set(registered_record_order))):
        return False
    compressed = []
    for start in starts:
        identity = start.get('record_id')
        if not compressed or compressed[-1] != identity:
            compressed.append(identity)
    return compressed == registered_record_order


class _ReplaceOrderAssertion(ast.NodeTransformer):
    def __init__(self):
        self.changes = 0

    def visit_Call(self, node):
        node = self.generic_visit(node)
        if (isinstance(node.func, ast.Name) and node.func.id == 'require'
                and len(node.args) == 2 and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == 'selective out-of-order record retry'):
            expected = ast.parse("[s['record_id'] for s in starts] == sorted(s['record_id'] for s in starts)",
                                 mode='eval').body
            if ast.dump(node.args[0], include_attributes=False) != ast.dump(expected, include_attributes=False):
                raise ValueError('M2_REGISTERED_ORDER: legacy assertion changed; new source review required')
            node.args[0] = ast.Call(func=ast.Name(id='_verify_registered_order', ctx=ast.Load()),
                                    args=[ast.Name(id='starts', ctx=ast.Load()),
                                          ast.Name(id='_registered_record_order', ctx=ast.Load())], keywords=[])
            node.args[1] = ast.Constant(value='starts differ from preregistered epoch record order')
            self.changes += 1
        return node


def verify_transport(path, expected, policy, registered_record_order):
    """Read-only legacy verifier with one explicit source-hash-bound predicate fix.

Caller must supply the already-pinned epoch's record order. This function never
sorts that order to fit observations and will not accept a different exact set.
"""
    path = Path(path).resolve()
    if hashlib.sha256(Path(legacy.__file__).read_bytes()).hexdigest() != LEGACY_SOURCE_SHA256:
        raise ValueError('M2_REGISTERED_ORDER: legacy verifier source hash drift')
    if (not isinstance(registered_record_order, list) or not registered_record_order
            or len(registered_record_order) != len(set(registered_record_order))
            or len(registered_record_order) != len(expected)
            or set(registered_record_order) != set(expected)):
        raise ValueError('M2_REGISTERED_ORDER: exact unique registered epoch matrix required')
    tree = ast.parse(textwrap.dedent(inspect.getsource(legacy.verify_transport)))
    transform = _ReplaceOrderAssertion()
    tree = transform.visit(tree)
    if transform.changes != 1:
        raise ValueError('M2_REGISTERED_ORDER: exactly one explicit ordering assertion required')
    ast.fix_missing_locations(tree)
    environment = dict(legacy.verify_transport.__globals__)
    environment['_verify_registered_order'] = _verify_registered_order
    environment['_registered_record_order'] = list(registered_record_order)
    exec(compile(tree, str(Path(__file__)) + ':registered-order-composition', 'exec'), environment)
    report = environment['verify_transport'](path, expected, policy)
    report.update(ordering_authority='EXACT_PREREGISTERED_EPOCH_ORDER_WITH_CONTIGUOUS_TRANSPORT_RETRIES',
                  operations_classification=CLASSIFICATION,
                  legacy_source_sha256=LEGACY_SOURCE_SHA256,
                  explicit_legacy_predicates_changed=1, other_legacy_checks_retained=True)
    return report
