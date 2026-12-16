"""A separate, source-witnessed lane for one uniquely identified flow table."""
from copy import deepcopy
from datetime import date
import re

from finagent_pilot.retrieval import require
from finagent_primary_scope import _label, _same_phrase
from finagent_query_requirements.core import _parts
from finagent_statement_lane import _scope
from source_context_resolver_v1 import fold
from source_metric_binding_v1 import metric_identity
from source_witness_period_catalog_v2 import _canonical

VERSION = "verified_flow_statement_lane_r1"
ROLES = {
    "income": re.compile(r"\bbao cao ket qua hoat dong kinh doanh\b"),
    "cashflow": re.compile(r"\bbao cao luu chuyen tien te\b"),
}
OTHER = re.compile(r"\b(?:thuyet minh|rui ro tien te|bang can doi|tinh hinh tai chinh|phan tich ngoai te)\b")
CODE = re.compile(r"\bma(?: so)?\s+([0-9]{1,3}[a-z]?)\b")
COLUMN = re.compile(r"\bcot\s+(ky nay|ky truoc|nam nay|nam truoc|so cuoi ky|so dau ky)\b")
DATE = re.compile(
    r"(?<!\d)(\d{1,2})(?:[./-]|\s+thang\s+)(\d{1,2})(?:[./-]|\s+nam\s+)(20\d\d)(?!\d)"
)
ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
NUMERIC = re.compile(r"^\(?-?\d[\d.,\s]*\)?$")


def calendar_dates(text):
    value = fold(text)
    dates = set()
    for regex, reverse in ((DATE, True), (ISO, False)):
        for match in regex.finditer(value):
            values = [int(part) for part in match.groups()]
            try:
                dates.add(date(*(values[::-1] if reverse else values)).isoformat())
            except ValueError:
                continue
    return dates


def affirmative(text):
    return " ".join(part["text"] for part in _parts(text, "USER_TEXT")[0])


def preserve_fields(result, question):
    """The guard remains authoritative; retain only affirmative user literals."""
    if result.get("action") != "SEARCH":
        return result
    original = fold(affirmative(question))
    query = result["resolved_question"]
    present = fold(query)
    extras = []
    for pattern in (CODE, COLUMN):
        for match in pattern.finditer(original):
            if not re.search(r"(?<!\w)" + re.escape(match[0]) + r"(?!\w)", present):
                extras.append(match[0])
    if not extras or len(query) + sum(len(x) + 2 for x in extras) > 4000:
        return result
    revised = dict(result)
    revised["resolved_question"] = "; ".join((query, *dict.fromkeys(extras)))
    facts = deepcopy(revised.get("facts") or {})
    facts["statement_literal_revision"] = {
        "version": VERSION, "retained_user_literals": list(dict.fromkeys(extras)),
    }
    import json
    if len(json.dumps(facts, ensure_ascii=False)) > 16000:
        return result
    revised["facts"] = facts
    return revised


def _code(code):
    return code.lstrip("0") or "0"


def cell_id(cell):
    return cell.get("id", cell.get("cell_id"))


def metric_label(text):
    label = _label(metric_identity(text))
    return re.sub(r"\s*\([0-9()+*/ .-]+=[0-9()+*/ .-]+\)\s*$", "", label).strip()


def select(document, original, confirmed, resolved, parse_periods):
    """Require exact registry witnesses, one scope, period, row and column."""
    requested = fold(affirmative(" ; ".join((original, *confirmed))))
    roles = {name for name, rule in ROLES.items() if rule.search(requested)}
    if OTHER.search(requested) or len(roles) > 1:
        return None
    # A short selection can find a statement when its exact metric is verified.
    # A general open-ended query must not be turned into a flow statement.
    selected_names = {metric_label(text) for text in confirmed
                      if len(text) <= 115 and not OTHER.search(fold(text))}
    if not roles and not selected_names:
        return None
    intent = fold(resolved)
    scopes = set(re.findall(r"\b(rieng|hop nhat)\b", requested + " " + intent))
    codes = {_code(m[1]) for m in CODE.finditer(requested)}
    columns = {m[1] for m in COLUMN.finditer(requested)}
    if len(scopes) > 1 or len(codes) > 1 or len(columns) > 1:
        return None
    periods = {(x.get("start"), x.get("end")) for x in parse_periods(resolved, flow=True)
               if x.get("kind") == "duration"}
    if len(periods) != 1:
        return None
    start, end = next(iter(periods))
    if not start or not end:
        return None
    if calendar_dates(requested) - {start, end}:
        return None
    # Don't admit one table on a comparative/multi-operand request.
    if re.search(r"\b(?:tru|chenh lech|so sanh|tang truong|doi chieu)\b", requested):
        return None
    index = document.index
    matches = []
    for chunk_id, meta in document.metadata["candidates"].items():
        table = index["tables"].get(meta.get("table_id"))
        if meta.get("status") != "VERIFIED" or not table or meta.get("source_type") != "table":
            continue
        heading_proofs = {}
        for heading in meta.get("headings", []):
            proof = heading.get("proof") or {}
            src = index["registry"].get(proof.get("source_unit_id"))
            if (not src or src.get("page") != table["page"]
                    or src.get("source_document_id") != index["source_document_id"]
                    or not proof.get("exact_quote") or proof["exact_quote"] not in src["text"]):
                continue
            title = fold(src["text"]).strip("*_ ")
            for role, pattern in ROLES.items():
                if pattern.match(title) and (not roles or role in roles):
                    heading_proofs[role, src["source_unit_id"]] = src
        if len(heading_proofs) != 1:
            continue
        (role, _), heading = next(iter(heading_proofs.items()))
        scope = meta.get("scope") or {}
        if scope.get("status") != "VERIFIED" or (scopes and scope.get("value") != (
            "separate" if "rieng" in scopes else "consolidated"
        )):
            continue
        scope_witnesses = [w.get("source_unit_id") for w in scope.get("witnesses", [])
                           if w.get("source_unit_id") in index["registry"]
                           and w.get("exact_quote") == index["registry"][w["source_unit_id"]]["text"]]
        if not scope_witnesses:
            continue
        units = {item["value"] for item in meta.get("source_units", [])
                 if item.get("status") == "VERIFIED" and isinstance(item.get("value"), str)
                 and any(w.get("source_unit_id") in index["registry"]
                         and w.get("exact_quote") == index["registry"][w["source_unit_id"]]["text"]
                         and w.get("kind") != "VALUE_CELL" for w in item.get("witnesses", []))}
        if len(units) != 1:
            continue
        cells = _canonical(index, table)
        boundary = (meta.get("period_revision_proof") or {}).get("header_band_end_row_exclusive")
        if type(boundary) is not int:
            continue
        headers = [c for c in cells if c["row"] < boundary]
        code_cols = {c["col"] for c in headers if fold(c["markdown"]).strip() in {"ma", "ma so"}}
        rows = {}
        for metric in meta.get("metrics", []):
            proof = metric.get("proof") or {}
            sid = proof.get("source_unit_id")
            loc = index["cells"].get(sid)
            if not loc or loc[0] != table["table_id"] or proof.get("exact_quote") != index["registry"][sid]["text"]:
                continue
            label = metric_label(proof["exact_quote"])
            if (not roles and label not in selected_names) or not _same_phrase(label, requested):
                continue
            row = loc[1]["row"]
            row_codes = [c for c in cells if c["row"] == row and c["col"] in code_cols
                         and re.fullmatch(r"[0-9]{1,3}[a-z]?", fold(c["markdown"]).strip())]
            if codes and not any(_code(fold(c["markdown"]).strip()) in codes for c in row_codes):
                continue
            rows[row] = (sid, row_codes)
        if len(rows) != 1:
            continue
        row, (label_id, row_codes) = next(iter(rows.items()))
        heading_text = heading["text"].replace("*", "").replace("_", "")
        heading_periods = {(p.get("start"), p.get("end"))
                           for p in parse_periods(heading_text, flow=True) if p.get("kind") == "duration"}
        for cell in cells:
            if cell["row"] != row or not NUMERIC.fullmatch(cell["markdown"].strip()):
                continue
            covering = [c for c in headers if c["col"] <= cell["col"] < c["col"] + c.get("colspan", 1)]
            header_text = " ".join(re.sub(r"<br\s*/?>", " ", c["markdown"], flags=re.I)
                                   for c in covering)
            folded = fold(header_text)
            if re.search(r"\b(?:ma so|thuyet minh)\b", folded):
                continue
            if columns and not all(re.search(r"\b" + name + r"\b", folded) for name in columns):
                continue
            column_periods = {(p.get("start"), p.get("end"))
                              for p in parse_periods(header_text, flow=True) if p.get("kind") == "duration"}
            if ((start, end) not in column_periods
                and not ((start, end) in heading_periods and re.search(r"\bky nay\b", folded))):
                continue
            matches.append({"chunk_id": chunk_id, "table_id": table["table_id"], "page": table["page"],
                "role": role, "heading_source_id": heading["source_unit_id"], "metric_source_id": label_id,
                "code_source_ids": [cell_id(c) for c in row_codes],
                "header_source_ids": [cell_id(c) for c in covering], "period": [start, end],
                "unit": next(iter(units)),
                "candidate_cell": cell_id(cell)})
    return matches[0] if len(matches) == 1 else None


class FlowStatementRetrieval:
    def __init__(self, base, document, parse_periods):
        self.base, self.document, self.parse_periods = base, document, parse_periods
        self.positions = {c["chunk_id"]: i for i, c in enumerate(document.chunks)}

    def __getattr__(self, name):
        return getattr(self.base, name)

    def retrieve(self, question, request_id):
        result = self.base.retrieve(question, request_id)
        scope = _scope(self.document.document_id)
        if scope is None:
            return result
        selection = select(self.document, *scope, question, self.parse_periods)
        if selection is None:
            return result
        row, trace = result["retrieval_row"], result["retrieval_trace"]
        before = row["results"]
        old_ids = [item["chunk_id"] for item in before]
        require(trace["top5_ids"] == old_ids and len(before) == 5, "revision baseline identity drift")
        added = selection["chunk_id"]
        if added in old_ids:
            return result
        pos = self.positions[added]
        source = self.document.chunks[pos]
        require(source["source_type"] == "table" and source["page"] == selection["page"]
                and (source.get("table_id") or source.get("block_id")) == selection["table_id"],
                "revision source witness drift")
        hits = [*before[:4], {"rank": 5, "chunk_id": added, "source_type": "table", "page": source["page"],
            "table_id": selection["table_id"], "row": source.get("row"), "position": pos,
            "content": source["content"], "score": None, "score_type": "FLOW_STATEMENT_WITNESS_NO_RRF",
            "dense_rank": None, "bm25_rank": None, "dense_score": None, "bm25_score": None}]
        return {**result, "retrieval_row": {**row, "results": hits}, "retrieval_trace": {
            **trace, "top5_ids": [item["chunk_id"] for item in hits],
            "flow_statement_lane": {"version": VERSION, "selection": selection,
                "baseline_top5_ids": old_ids, "added_chunk_id": added, "displaced_chunk_id": old_ids[-1]},
        }}
