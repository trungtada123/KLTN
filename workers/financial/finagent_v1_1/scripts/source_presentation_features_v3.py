"""Đọc nhãn/heading nguồn có ký hiệu trình bày; không sửa canonical C1.

Chỉ tạo thêm phrase để xếp hạng. Quote, chú thích, basis, kỳ, đơn vị và
source IDs gốc được giữ nguyên; một phrase khớp không xác minh operand.
Không file I/O, model, câu hỏi, Gold, hoặc thay trọng số.
"""
from copy import deepcopy
import re

try:
    from scripts import source_witness_pool_reranker_v1 as base
except ModuleNotFoundError:
    import source_witness_pool_reranker_v1 as base


REVISION = "source_presentation_features_v3"
_NOTE_SUFFIX = re.compile(r"\s+(\((?:[ivxlcdm]+|\d+)\))\s*$", re.I)
_FORMULA_SUFFIX = re.compile(r"\s+\((\d+[\d\s+*/=().−–-]*=\s*[\d\s+*/=().−–-]+)\)\s*$")
_ENUMERATION = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?|[ivxlcdm]+[.)]|[a-z][.)]|\([ivxlcdm]+\)|\([a-z]\))\s+", re.I)
_CONTINUED = re.compile(r"\s*\((?:tiep theo|continued)\)\s*$")


def _start(source):
    return (source.get("grounding") or {}).get("range", {}).get("start")


def _end(source):
    return (source.get("grounding") or {}).get("range", {}).get("end")


def _note_definition(table, marker, index):
    """Chỉ note cùng trang sau bảng, trước bảng kế; không mượn note trang khác."""
    end = _end(table)
    if type(end) is not int:
        return None
    page = table.get("page")
    following = [t for t in index["tables"].values() if t.get("page") == page
                 and type(_start(t)) is int and _start(t) > end]
    upper = min((_start(t) for t in following), default=float("inf"))
    pattern = re.compile(r"^\s*" + re.escape(marker) + r"\s+\S", re.I)
    sources = sorted((s for s in index["registry"].values()
                      if s.get("source_type") in base._TEXT_TYPES
                      and s.get("page") == page and type(_start(s)) is int
                      and end <= _start(s) < upper), key=_start)
    for source in sources:
        offset = 0
        for line in source.get("text", "").splitlines(keepends=True):
            quote = line.rstrip("\r\n")
            if pattern.match(base.binding.visible(quote)):
                return base._proof(source, "OWNED_POST_TABLE_FOOTNOTE_DEFINITION",
                                   quote=quote, start=offset)
            offset += len(line)
    return None


def _feature(source, phrase, kind, *, quote=None, start=None, **extras):
    if not base._usable_phrase(phrase):
        return None
    result = {"phrase": phrase, "proof": base._proof(source, kind, quote=quote,
                                                    start=start, phrase=phrase)}
    result.update(extras)
    return result


def _label_features(item, index):
    table = index["tables"].get(item.get("table_id"))
    if table is None:
        return []
    output = []
    for feature in item["metrics"]:
        proof = feature["proof"]
        source = index["registry"][proof["source_unit_id"]]
        text = base.binding.fold(proof["exact_quote"])
        match = _NOTE_SUFFIX.search(text)
        if match:
            definition = _note_definition(table, match[1], index)
            if definition:
                result = _feature(source, text[:match.start()].strip(),
                                  "ROW_IDENTITY_WITH_SOURCE_DEFINED_FOOTNOTE",
                                  quote=proof["exact_quote"], start=proof.get("quote_start"),
                                  footnote_definition=definition,
                                  semantic_qualifications_preserved=True)
                if result:
                    output.append(result)
        match = _FORMULA_SUFFIX.search(text)
        if match:
            result = _feature(source, text[:match.start()].strip(),
                              "ROW_IDENTITY_WITH_LITERAL_CROSS_SUM_FORMULA",
                              quote=proof["exact_quote"], start=proof.get("quote_start"),
                              literal_formula=match[1])
            if result:
                output.append(result)
    return output


def _clean_heading(quote):
    return _CONTINUED.sub("", _ENUMERATION.sub("", base.binding.fold(quote))).strip(" #_*")


def _heading_features(item, index):
    output = []
    for feature in item["headings"]:
        proof = feature["proof"]
        phrase = _clean_heading(proof["exact_quote"])
        if phrase != feature["phrase"]:
            result = _feature(index["registry"][proof["source_unit_id"]], phrase,
                              "NORMALIZED_SOURCE_HEADING_ENUMERATION",
                              quote=proof["exact_quote"], start=proof.get("quote_start"))
            if result:
                output.append(result)
    table = index["tables"].get(item.get("table_id"))
    if table is None:
        return output
    # Only bounded local sources owned by this table, not a bag of page text.
    for source in index["contexts"][table["table_id"]]["rows"]:
        offset = 0
        for line in source.get("text", "").splitlines(keepends=True):
            quote = line.rstrip("\r\n")
            visible = base.binding.visible(quote)
            phrase = _clean_heading(quote)
            explicit = _ENUMERATION.match(base.binding.fold(quote))
            if (explicit and base.binding._heading(phrase)
                    and len(visible) <= base.POLICY["maximum_heading_characters"]
                    and len(re.findall(r"\w+", visible)) <= base.POLICY["maximum_heading_tokens"]):
                result = _feature(source, phrase, "OWNED_ENUMERATED_SECTION_HEADING",
                                  quote=quote, start=offset)
                if result:
                    output.append(result)
            offset += len(line)
    boundary = item.get("period_revision_proof", {}).get("header_band_end_row_exclusive")
    if type(boundary) is int:
        for cell in table.get("cells", []):
            if cell["row"] >= boundary or not base.context._canonical_cell(index, cell, table):
                continue
            quote = cell.get("markdown", "")
            phrase = _clean_heading(quote)
            if (base.binding._heading(phrase)
                    and len(phrase) <= base.POLICY["maximum_heading_characters"]
                    and len(re.findall(r"\w+", phrase)) <= base.POLICY["maximum_heading_tokens"]):
                source = index["registry"][cell.get("id", cell.get("cell_id"))]
                result = _feature(source, phrase, "CANONICAL_TABLE_HEADER_SECTION")
                if result:
                    output.append(result)
    return output


def enrich_presentation_metadata(metadata, *, tables, source_registry, document_manifest,
                                 labels=True, headings=True):
    """Add source-backed lexical features; original features and fields survive."""
    result = deepcopy(metadata)
    index = base.context.build_context_index(tables, source_registry, document_manifest)
    if result["source_document_id"] != index["source_document_id"]:
        raise ValueError("Presentation metadata document identity drift")
    for item in result["candidates"].values():
        if labels:
            item["metrics"] = base._unique_features(item["metrics"] + _label_features(item, index))
        if headings:
            item["headings"] = base._unique_features(item["headings"] + _heading_features(item, index))
        item.pop("source_proof_sha256", None)
        item["source_proof_sha256"] = base._hash(item)
    result["presentation_feature_revision"] = {"revision": REVISION, "labels": labels,
                                                "headings": headings}
    result.pop("catalog_sha256", None)
    result["catalog_sha256"] = base._hash(result)
    return result
