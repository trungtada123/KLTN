"""Mechanical AST export: exact verified raw functions into cohesive modules."""

import ast
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "finagent_final/src/finagent/retrieval"
BUNDLE_PATH = ROOT / "phase9_9_reconstruction_audit/colab_runtime_regression/raw_source_bundle.json"


def factory(name, arguments, body, return_expression):
    return ast.FunctionDef(name=name, args=ast.arguments(posonlyargs=[], args=[ast.arg(arg=n) for n in arguments],
                           kwonlyargs=[], kw_defaults=[], defaults=[]),
                           body=[*body, ast.Return(value=ast.parse(return_expression, mode="eval").body)], decorator_list=[])


def main():
    data = BUNDLE_PATH.read_bytes()
    assert hashlib.sha256(data).hexdigest() == "34e730821337062e7593b290ec9609283006649443fc3fa7f5cb79f70e477072"
    bundle = json.loads(data)
    trees = {}
    for name, record in bundle["sections"].items():
        assert hashlib.sha256(record["source"].encode("utf-8")).hexdigest() == record["sha256"]
        trees[name] = ast.parse(record["source"]).body
    token = trees["phase6_tokenizer"]
    search = factory("create_search_functions", ["DENSE_INDEX", "BM25_INDEX", "DENSE_MAPPING", "BM25_MAPPING"],
                     trees["phase6_retrieval_functions"], "{'dense_search':dense_search,'bm25_search':bm25_search,'rrf':reciprocal_rank_fusion,'make_result':make_result}")
    functions = [node for node in trees["phase5_corpus"] if isinstance(node, ast.FunctionDef)]
    encode = factory("create_embedding_functions", ["model"], [ast.parse("BATCH_SIZE=8").body[0], *functions],
                     "{'encode_corpus':encode_corpus,'build_faiss_index':build_faiss_index,'save_mapping':save_mapping}")
    queries = factory("encode_questions", ["model", "questions"], trees["phase5_query"], "(QUERY_EMBEDDINGS,query_embed_elapsed)")
    loop = factory("predict_raw", ["qa_ids", "questions", "QUERY_EMBEDDINGS", "DENSE_MAPPING", "BM25_MAPPING", "dense_search", "bm25_search", "reciprocal_rank_fusion", "make_result"],
                   [*ast.parse("FINAL_TOP_K=5\nCANDIDATE_TOP_K=20\nRRF_K=60").body, *trees["phase6_prediction_loop"]],
                   "{'r0':R0_RECORDS,'r1':R1_RECORDS,'r2':R2_RECORDS}")
    definitions = {
        "tokenizer.py": ("import re\nimport html", token),
        "scoring.py": ("import numpy as np\nimport re\nimport html", [search]),
        "embedding.py": ("import numpy as np\nimport faiss\nimport json\nimport time", [encode, queries]),
        "raw_loop.py": ("import time", [loop]),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    lineage = {}
    for filename, (imports, nodes) in definitions.items():
        module = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
        text = '"""Exact AST export from verified Phase5/6 source; no Gold IO."""\n\n' + imports + "\n\n" + ast.unparse(module) + "\n"
        ast.parse(text)
        (OUT / filename).write_text(text, encoding="utf-8")
        lineage[filename] = {"sha256": hashlib.sha256(text.encode()).hexdigest(), "classification": "AST_EQUIVALENT_EXACT_FUNCTIONS_WITH_EXPLICIT_BOUNDARIES"}
    report = {"original_bundle_sha256": hashlib.sha256(data).hexdigest(), "source_section_hashes": {
              key: value["sha256"] for key, value in bundle["sections"].items()}, "modules": lineage}
    path = ROOT / "finagent_final/configs/raw_source_lineage.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
