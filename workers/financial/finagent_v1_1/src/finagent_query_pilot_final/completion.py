"""Frozen confirmed-role merge with the final guard's calendar interpretation."""
from copy import deepcopy
from types import FunctionType

from finagent_query_cashflow_semantics import completion as previous
from .semantics import exact_metric_proofs, temporal_resolution


def _complete_confirmed_comparison(payload, question, context, history, slots):
    # The frozen helper imports C4 guard names inside its own code object. A
    # private import binding changes that single dependency without mutating
    # Python's import table or the frozen module.
    import builtins
    from . import guard
    original_import = builtins.__import__

    def private_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'finagent_query_cashflow_semantics.guard':
            return guard
        return original_import(name, globals, locals, fromlist, level)

    environment = dict(previous.__dict__)
    environment.update(exact_metric_proofs=exact_metric_proofs,
                       temporal_resolution=temporal_resolution)
    environment['__builtins__'] = {**vars(builtins), '__import__': private_import}
    function = previous._complete_confirmed_comparison
    bound = FunctionType(function.__code__, environment, function.__name__, function.__defaults__)
    return bound(payload, question, context, history, slots)
