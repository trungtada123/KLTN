"""Pure source-only metadata and one frozen, bounded raw-pool reranker.

There is no retrieval, file I/O, model, answer, binding, or abstention path here.
The caller supplies canonical sources and the already-frozen raw pool. Returned
ranking entries are the original objects; score changes live only in the trace.
"""

from copy import deepcopy
import hashlib
import json
import math
import re

try:
    from scripts import source_context_resolver_v1 as context
    from scripts import source_metric_binding_v1 as binding
except ModuleNotFoundError:
    import source_context_resolver_v1 as context
    import source_metric_binding_v1 as binding


RULE_VERSION = "source_witness_pool_reranker_v1"
POLICY = {
    "metric_exact": 0.009,
    "heading_exact": 0.004,
    "period_match": 0.002,
    "period_mismatch": -0.004,
    "scope_match": 0.002,
    "scope_mismatch": -0.004,
    "numeric_metric_table": 0.002,
    "minimum_phrase_tokens": 2,
    "maximum_heading_characters": 180,
    "maximum_heading_tokens": 18,
    "maximum_pool_size": 40,
    "top_k": 5,
}
_NUMERIC_QUERY = re.compile(
    r"\b(?:bao nhieu|gia tri|so du|so tien|tong cong|ty le|ty trong|chenh lech|"
    r"tang|giam|binh quan|trung binh|amount|how much|how many|value|balance|"
    r"ratio|percentage|difference|growth|sum|average)\b"
)
_TEXT_TYPES = {"text", "heading", "title", "marginalia"}
_NUMBERED = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?|[ivxlcdm]+[.)])\s+", re.I)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _phrase(value):
    """Only the existing visible-text/accent/enumeration normalization."""
    return binding.metric_identity(value).strip(" #_*")


def _usable_phrase(value):
    return (len(re.findall(r"\w+", value)) >= POLICY["minimum_phrase_tokens"]
            and any(character.isalpha() for character in value))


def _proof(source, kind, *, quote=None, start=None, phrase=None):
    result = binding._witness(source, kind, quote=quote)
    raw = source.get("text", "")
    exact = result["exact_quote"]
    offset = raw.find(exact) if start is None else start
    if offset < 0 or raw[offset:offset + len(exact)] != exact:
        raise ValueError("Source witness is not an exact canonical span")
    result.update(quote_start=offset, quote_end=offset + len(exact))
    if phrase is not None:
        if phrase not in binding.fold(exact):
            raise ValueError("Normalized phrase is not in its source witness")
        result["normalized_phrase"] = phrase
    return result


def _headings(source):
    """Read only short isolated source lines, never a joined page body."""
    raw = source.get("text", "")
    result, start = [], 0
    for line in raw.splitlines(keepends=True):
        quote = line.rstrip("\r\n")
        text = binding.visible(quote).strip()
        words = re.findall(r"\w+", text)
        short = (len(text) <= POLICY["maximum_heading_characters"]
                 and len(words) <= POLICY["maximum_heading_tokens"])
        explicit = (source.get("source_type") in {"heading", "title"}
                    or bool(re.match(r"^\s*#{1,6}\s+", quote))
                    or binding._heading(text) or bool(_NUMBERED.match(text)))
        isolated = bool(text) and not re.search(r"[.!?;]\s*$", text)
        # Isolated short source blocks are subsection metadata. A short line
        # embedded in a multi-line paragraph is not promoted by this rule.
        isolated = isolated and len(raw.splitlines()) == 1 and len(words) <= 12
        if short and (explicit or isolated):
            phrase = _phrase(text)
            if _usable_phrase(phrase):
                result.append({"phrase": phrase,
                               "proof": _proof(source, "LOCAL_SOURCE_HEADING", quote=quote,
                                               start=start, phrase=phrase)})
            # Existing statement patterns identify the literal type substring
            # in this source title. They do not add translated/synonym aliases.
            for pattern in binding._STATEMENTS.values():
                match = re.search(pattern, binding.fold(text))
                if match and _usable_phrase(match[0]):
                    result.append({"phrase": match[0],
                                   "proof": _proof(source, "SOURCE_STATEMENT_TYPE", quote=quote,
                                                   start=start, phrase=match[0])})
        start += len(line)
    return _unique_features(result)


def _unique_features(features):
    seen, result = set(), []
    for feature in features:
        key = (feature["phrase"], feature["proof"]["source_unit_id"],
               feature["proof"].get("quote_start"), feature["proof"]["kind"])
        if key not in seen:
            seen.add(key)
            result.append(feature)
    return result


def _scope(rows, covers):
    def declarations(items):
        result = []
        for row in items:
            # Scope must belong to a report title, not a prose mention.
            if not (binding._heading(row.get("text"))
                    or binding._cover_report_title(row.get("text"))):
                continue
            value = binding._scope(row.get("text"))
            if value is not None:
                result.append((value, _proof(row, "EXPLICIT_REPORT_SCOPE")))
            elif re.search(r"\bhop nhat\b", binding.fold(row.get("text"))) and re.search(
                    r"\brieng\b", binding.fold(row.get("text"))):
                return {"status": "CONTRADICTED", "value": None,
                        "witnesses": [_proof(row, "EXPLICIT_REPORT_SCOPE_CONFLICT")]}
        values = {value for value, _ in result}
        if len(values) > 1:
            return {"status": "CONTRADICTED", "value": None,
                    "witnesses": [proof for _, proof in result]}
        if values:
            return {"status": "VERIFIED", "value": next(iter(values)),
                    "witnesses": [proof for _, proof in result]}
        return None
    return declarations(rows) or declarations(covers) or {
        "status": "UNRESOLVED", "value": None, "witnesses": []}


def _table_metadata(table, index, covers):
    table_id = table["table_id"]
    local = index["contexts"][table_id]["rows"]
    headers = {cell.get("id", cell.get("cell_id")) for cell in context._header_cells(index, table)}
    canonical = [cell for cell in table.get("cells", []) if context._canonical_cell(index, cell, table)]
    by_row = {}
    for cell in canonical:
        if cell.get("id", cell.get("cell_id")) not in headers:
            by_row.setdefault(cell["row"], []).append(cell)
    metrics, states, numeric_ids = [], [], []
    for _, cells in sorted(by_row.items()):
        # Column 1 is often a code/note when a later value column exists.
        # Prefer later numeric columns structurally; support two-column tables.
        values = [cell for cell in cells if cell["col"] >= 2 and context._numeric(cell.get("markdown"))]
        if not values:
            values = [cell for cell in cells if cell["col"] >= 1 and context._numeric(cell.get("markdown"))]
        if not values:
            continue
        first_value = min(cell["col"] for cell in values)
        labels = [cell for cell in cells if cell["col"] < first_value
                  and any(character.isalpha() for character in binding.visible(cell.get("markdown")))]
        if not labels:
            continue
        for label in labels:
            phrase = _phrase(label.get("markdown"))
            if _usable_phrase(phrase):
                source = index["registry"][label.get("id", label.get("cell_id"))]
                metrics.append({"phrase": phrase, "proof": _proof(source, "CANONICAL_ROW_LABEL", phrase=phrase)})
        for cell in values:
            identity = cell.get("id", cell.get("cell_id"))
            numeric_ids.append(identity)
            candidate = {"candidate_id": identity, "source_document_id": index["source_document_id"],
                         "table_id": table_id, "page": table["page"], "row": cell["row"],
                         "col": cell["col"], "value": cell.get("markdown")}
            states.append(context.resolve_source_context(candidate, index))
    periods, units, seen_periods, seen_units = [], [], set(), set()
    for state in states:
        for key, output, seen in (("period", periods, seen_periods), ("unit", units, seen_units)):
            item = state[key]
            identity = _hash({"status": item["status"], "value": item["value"], "reason": item["reason"]})
            if identity not in seen:
                seen.add(identity)
                output.append(deepcopy(item))
    period_status = ("VERIFIED" if states and all(state["period"]["status"] == "VERIFIED" for state in states)
                     else "UNRESOLVED")
    return {"status": "VERIFIED" if canonical else "UNRESOLVED", "table_id": table_id,
            "metrics": _unique_features(metrics),
            "headings": _unique_features([feature for row in local for feature in _headings(row)]),
            "numeric_source_ids": list(dict.fromkeys(numeric_ids)),
            "period": {"status": period_status, "states": periods},
            "scope": _scope(local, covers), "source_units": units}


def build_pool_metadata(chunks, *, tables, source_registry, document_manifest):
    """Build a question-independent JSON catalog from exact canonical links.

    Chunk content is never used as a ranking representation. Missing links stay
    unresolved; source IDs are never recovered by parsing/inventing chunk IDs.
    """
    index = context.build_context_index(tables, source_registry, document_manifest)
    chunk_index = binding._index_unique(chunks, "chunk_id", "canonical chunk ID")
    covers = [row for row in index["registry"].values() if row.get("page") == 1
              and row.get("source_type") in _TEXT_TYPES
              and binding._cover_report_title(row.get("text"))]
    block_sources = {}
    for source in index["registry"].values():
        if source.get("source_type") in _TEXT_TYPES and isinstance(source.get("block_id"), str):
            block_sources.setdefault(source["block_id"], []).append(source)
    table_cache, candidates = {}, {}
    for identity, chunk in chunk_index.items():
        base = {"chunk_id": identity, "source_document_id": index["source_document_id"],
                "source_type": chunk.get("source_type"), "page": chunk.get("page"),
                "status": "UNRESOLVED", "metrics": [], "headings": [], "numeric_source_ids": [],
                "period": {"status": "UNRESOLVED", "states": []},
                "scope": {"status": "UNRESOLVED", "value": None, "witnesses": []}, "source_units": []}
        if chunk.get("source_document_id", index["source_document_id"]) != index["source_document_id"]:
            raise ValueError("Chunk document identity mismatch")
        if chunk.get("source_type") == "table":
            table_id = chunk.get("table_id", chunk.get("block_id"))
            table = index["tables"].get(table_id)
            links_agree = (chunk.get("table_id") is None or chunk.get("block_id") is None
                           or chunk["table_id"] == chunk["block_id"])
            if table is not None and links_agree and type(chunk.get("page")) is int and chunk["page"] == table.get("page"):
                if table_id not in table_cache:
                    table_cache[table_id] = _table_metadata(table, index, covers)
                base.update(deepcopy(table_cache[table_id]))
        elif chunk.get("source_type") in _TEXT_TYPES:
            block_ids = chunk.get("source_block_ids")
            if block_ids is None:
                block_ids = [chunk["block_id"]] if isinstance(chunk.get("block_id"), str) else []
            if not isinstance(block_ids, list) or any(not isinstance(block_id, str) for block_id in block_ids):
                raise ValueError("Invalid canonical text block links")
            sources = [source for block_id in dict.fromkeys(block_ids) for source in block_sources.get(block_id, [])
                       if type(chunk.get("page")) is int and source.get("page") == chunk["page"]]
            if sources and all(any(source.get("block_id") == block_id for source in sources) for block_id in block_ids):
                base.update(status="VERIFIED", headings=_unique_features(
                    [feature for source in sources for feature in _headings(source)]),
                    scope=_scope(sources, covers))
        base["source_proof_sha256"] = _hash(base)
        candidates[identity] = base
    result = {"rule_version": RULE_VERSION, "policy": deepcopy(POLICY),
              "source_document_id": index["source_document_id"], "candidates": candidates,
              "question_independent": True, "chunk_content_used_for_ranking": False}
    result["catalog_sha256"] = _hash(result)
    return result


def _mentions(question, phrases):
    text = binding.fold(question)
    matches = []
    for phrase in sorted(set(phrases)):
        for match in re.finditer(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text):
            matches.append({"start": match.start(), "end": match.end(), "phrase": phrase})
    return sorted([item for item in matches if not any(
        other["start"] <= item["start"] and other["end"] >= item["end"]
        and (other["start"], other["end"]) != (item["start"], item["end"])
        for other in matches)], key=lambda item: (item["start"], item["end"], item["phrase"]))


def _period_relation(required, actual):
    dimensions = ("dates", "years", "quarters", "relative")
    active = [key for key in dimensions if required[key]]
    if not active or actual.get("status") != "VERIFIED":
        return "UNKNOWN"
    values = [state["value"] for state in actual["states"] if state["status"] == "VERIFIED"]
    if not values:
        return "UNKNOWN"
    # Explicit dates take precedence over incidental year tokens, as in the
    # existing binding helper. Unknown source dimensions never contradict.
    if required["dates"]:
        active = ["dates"]
    for value in values:
        if all(not value.get(key) or bool(set(required[key]) & set(value[key])) for key in active):
            if all(value.get(key) for key in active):
                return "MATCH"
            return "UNKNOWN"
    if all(all(value.get(key) for key in active) for value in values):
        return "MISMATCH"
    return "UNKNOWN"


def rerank_pool(question, *, pool, metadata):
    """Return one complete permutation of the frozen max-40 raw union.

    Unknown or unsupported source evidence contributes zero. Nothing is removed,
    selected as an operand, relabelled, or inserted; Top5 remains a prefix only.
    """
    if not isinstance(question, str):
        raise ValueError("Question must be a string")
    if metadata.get("rule_version") != RULE_VERSION or metadata.get("policy") != POLICY:
        raise ValueError("Source catalog policy/version mismatch")
    if len(pool) > POLICY["maximum_pool_size"]:
        raise ValueError("Frozen raw union exceeds max40")
    binding._index_unique(pool, "chunk_id", "pool chunk ID")
    catalog = metadata["candidates"]
    if any(entry["chunk_id"] not in catalog for entry in pool):
        raise ValueError("Pool contains a non-canonical chunk ID")
    for entry in pool:
        if not isinstance(entry.get("rrf_score"), (int, float)) or not math.isfinite(entry["rrf_score"]):
            raise ValueError("Finite frozen RRF score required")
    quantitative = bool(_NUMERIC_QUERY.search(binding.fold(question)))
    metric_mentions = _mentions(question, [feature["phrase"] for item in catalog.values() for feature in item["metrics"]])
    heading_mentions = _mentions(question, [feature["phrase"] for item in catalog.values() for feature in item["headings"]])
    metrics, headings = ({item["phrase"] for item in mentions} for mentions in (metric_mentions, heading_mentions))
    required_period, requested_scope = binding.period_features(question), binding._scope(question)
    traces = []
    for original_rank, entry in enumerate(pool, 1):
        source = catalog[entry["chunk_id"]]
        metric_hits = [deepcopy(feature) for feature in source["metrics"] if feature["phrase"] in metrics]
        heading_hits = [deepcopy(feature) for feature in source["headings"] if feature["phrase"] in headings]
        period_relation = _period_relation(required_period, source["period"])
        scope_relation = "UNKNOWN"
        if requested_scope and source["scope"]["status"] == "VERIFIED":
            scope_relation = "MATCH" if requested_scope == source["scope"]["value"] else "MISMATCH"
        components = {
            "metric_exact": POLICY["metric_exact"] if quantitative and metric_hits else 0.0,
            "heading_exact": POLICY["heading_exact"] if heading_hits else 0.0,
            "period": POLICY.get("period_" + period_relation.lower(), 0.0),
            "scope": POLICY.get("scope_" + scope_relation.lower(), 0.0),
            "numeric_metric_table": (POLICY["numeric_metric_table"] if quantitative and metric_hits
                                     and source["source_type"] == "table" and source["numeric_source_ids"] else 0.0),
        }
        delta = sum(components.values())
        traces.append({"chunk_id": entry["chunk_id"], "original_rank": original_rank,
                       "frozen_rrf_score": entry["rrf_score"], "source_score_delta": delta,
                       "rerank_score": entry["rrf_score"] + delta, "components": components,
                       "metric_matches": metric_hits, "heading_matches": heading_hits,
                       "period_relation": period_relation, "scope_relation": scope_relation,
                       "source_metadata": deepcopy(source),
                       "source_proof_sha256": source["source_proof_sha256"]})
    # Original raw RRF uses score, best available component rank, position.
    # The input order remains the last tie key, preserving identical duplicates
    # of score/ranks without ever breaking a tie by a new source/ID preference.
    def key(index):
        entry, trace = pool[index], traces[index]
        best = entry.get("_best_rank")
        if best is None:
            best = min((entry[name] for name in ("dense_rank", "bm25_rank")
                        if type(entry.get(name)) is int), default=10**9)
        return (-trace["rerank_score"], -entry["rrf_score"], best, entry.get("position", index), index)
    order = sorted(range(len(pool)), key=key)
    ranking = [pool[index] for index in order]
    for new_rank, index in enumerate(order, 1):
        traces[index]["reranked_rank"] = new_rank
    return {"rule_version": RULE_VERSION, "ranking": ranking,
            "top5_ids": [entry["chunk_id"] for entry in ranking[:POLICY["top_k"]]],
            "trace": [traces[index] for index in order],
            "query_features": {"explicit_quantitative": quantitative, "metric_mentions": metric_mentions,
                               "heading_mentions": heading_mentions, "requested_period": required_period,
                               "requested_scope": requested_scope},
            "catalog_sha256": metadata["catalog_sha256"], "policy": deepcopy(POLICY),
            "pool_permutation_preserved": True, "original_pool_values_unchanged": True,
            "question_used_to_assign_source_metadata": False}
