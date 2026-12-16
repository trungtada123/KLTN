"""Allocation-order adapter; no tokenizer/model/scoring argument changes."""

import ast
from contextlib import contextmanager
import copy
import hashlib
import inspect
import importlib.metadata
import textwrap
import threading
import types


EXPECTED_INITIALIZER_SOURCE = "6a956752a2871f367b7f8408aad36a4ea3634bf657f621a1dc3927beacee2db1"
CONSTRUCTOR_LOCK = threading.RLock()


def reordered_initializer(original):
    source = textwrap.dedent(inspect.getsource(original))
    tree = ast.parse(source)
    method = tree.body[0]
    actual_ast = hashlib.sha256(ast.dump(method, include_attributes=False).encode()).hexdigest()
    if hashlib.sha256(source.encode()).hexdigest() != EXPECTED_INITIALIZER_SOURCE:
        raise RuntimeError("Installed Transformer initializer drift; allocation adapter is fail-closed")
    before = copy.deepcopy(method.body)
    load = [i for i, node in enumerate(method.body) if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute)
            and isinstance(node.value.func.value, ast.Name) and node.value.func.value.id == "self"
            and node.value.func.attr == "_load_model"]
    tokenizer = [i for i, node in enumerate(method.body) if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                         and target.value.id == "self" and target.attr == "tokenizer" for target in node.targets)]
    if len(load) != 1 or len(tokenizer) != 1 or load[0] >= tokenizer[0]:
        raise RuntimeError("Unexpected installed Transformer initializer; no broad source rewrite")
    load_index, token_index = load[0], tokenizer[0]
    statement = method.body.pop(load_index)
    method.body.insert(token_index, statement)
    rollback = copy.deepcopy(method.body)
    statement = rollback.pop(token_index)
    rollback.insert(load_index, statement)
    if ast.dump(ast.Module(body=rollback, type_ignores=[])) != ast.dump(ast.Module(body=before, type_ignores=[])):
        raise RuntimeError("Initializer changed more than allocation order")
    wrapper = ast.ClassDef(name="InitializerCarrier", bases=[], keywords=[], body=[method], decorator_list=[])
    namespace = {}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])), "runtime:tokenizer_before_weights", "exec"), original.__globals__, namespace)
    code = namespace["InitializerCarrier"].__init__.__code__
    if code.co_freevars != original.__code__.co_freevars:
        raise RuntimeError("Initializer closure mismatch")
    function = types.FunctionType(code, original.__globals__, original.__name__, original.__defaults__, original.__closure__)
    function.__kwdefaults__ = original.__kwdefaults__
    function.__annotations__ = original.__annotations__
    function.__qualname__ = original.__qualname__
    metadata = {"classification": "RUNTIME_ALLOCATION_ORDER_ADAPTER_NOT_RESEARCH_ALGORITHM",
                "tokenizer_constructed_before_weights": True, "original_initializer_source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                "effective_initializer_ast_sha256": hashlib.sha256(ast.dump(method, include_attributes=False).encode()).hexdigest(),
                "original_initializer_ast_sha256": actual_ast,
                "all_original_statements_preserved": True, "model_tokenizer_arguments_modified": False}
    return function, metadata


@contextmanager
def tokenizer_before_weights(transformer_class):
    if importlib.metadata.version("sentence-transformers") != "3.2.1" or transformer_class.__module__ != "sentence_transformers.models.Transformer":
        raise RuntimeError("Allocation adapter only supports pinned SentenceTransformers 3.2.1 torch constructor")
    with CONSTRUCTOR_LOCK:
        original = transformer_class.__init__
        modified, metadata = reordered_initializer(original)
        transformer_class.__init__ = modified
        try:
            yield metadata
        finally:
            transformer_class.__init__ = original
