"""Build a local exact-lookup index from the research bundle's verified source cells."""

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

_FLOW_TITLE = {
    "income": re.compile(r"^bao cao ket qua (?:hoat dong )?kinh doanh\b"),
    "cash_flow": re.compile(r"^bao cao luu chuyen tien te\b"),
}
_OTHER_PERIOD = re.compile(r"\b(?:ky|quy|thang|nam|year|period|quarter|month)\b|\d{4}")
_BALANCE_SCOPE = re.compile(
    r"^(?:bao cao tinh hinh tai chinh|bang can doi ke toan) "
    r"(?:giua nien do )?(hop nhat|rieng|cong ty me)\b"
)
_UNIT_WITNESSES = Path(__file__).resolve().parents[2] / "data/manifests/financial-unit-witnesses.json"


def _reviewed_column_unit(witnesses, index, table, value, heading, canonical, normalized_box):
    """Recover a printed column unit omitted by OCR, bound to this PDF's reviewed region."""
    if heading is None:
        return None
    matches = []
    for witness in witnesses:
        if (
            witness.get("table_id") != table["table_id"]
            or witness.get("title_source_id") != heading["source_id"]
            or witness.get("page") != table["page"] or witness.get("quote") not in {"VND", "VNĐ"}
        ):
            continue
        header_id = witness.get("column_source_id")
        header = next((cell for cell in table["cells"] if cell["id"] == header_id), None)
        if not header or header["row"] >= value["row"] or header["col"] != value["col"]:
            continue
        if header.get("colspan", 1) != 1 or not canonical(index, header, table):
            continue
        box = witness.get("box")
        header_box = index["registry"][header_id]["grounding"]["box"]
        if normalized_box(box) and normalized_box(header_box) and all(
            header_box[low] <= box[low] < box[high] <= header_box[high] + 0.002
            for low, high in (("xmin", "xmax"), ("ymin", "ymax"))
        ):
            matches.append(witness)
    return matches[0] if len(matches) == 1 else None


def _balance_scope(heading, fold):
    """Read a missing scope from the table's own canonical report heading."""
    if heading["scope"] is not None:
        return heading["scope"]
    text = " ".join(fold(heading["quote"]).strip(" #*_").split())
    match = _BALANCE_SCOPE.match(text)
    if not match:
        return None
    return "consolidated" if match[1] == "hop nhat" else "separate"


def _relative_period(index, table, value, identity, heading, resolve, source_period):
    period = source_period(index, table, value, identity, resolve)
    if not period or period["reason"] != "CURRENT_END_COLUMN_PLUS_OWNED_STATEMENT_DATE":
        return None
    titles = [witness for witness in period["witnesses"] if witness["kind"] == "LOCAL_REPORT_TITLE"]
    if len(titles) != 1:
        return None
    title = titles[0]
    if title["source_unit_id"] != heading["source_id"] or title["page"] != table["page"]:
        return None
    return period


def _flow_heading(index, table, item, fold, caption_period, duration_start):
    """Only an adjacent, source-proved statement title can own the current column."""
    scope = item["scope"]
    context = index["contexts"][table["table_id"]]
    if (
        scope["status"] != "VERIFIED"
        or scope["value"] not in {"separate", "consolidated"}
        or context["scope_conflict"]
    ):
        return None
    local_sources = {row["source_unit_id"] for row in context["rows"]}
    table_start = (table.get("grounding") or {}).get("range", {}).get("start")
    candidates = {}
    for feature in item["headings"]:
        proof = feature["proof"]
        if proof["kind"] != "LOCAL_SOURCE_HEADING" or proof["source_unit_id"] not in local_sources:
            continue
        source = index["registry"].get(proof["source_unit_id"])
        if not source or source["page"] != table["page"] or proof["page"] != table["page"]:
            continue
        if source["source_document_id"] != index["source_document_id"]:
            continue
        heading, _, _ = source["text"].partition("\n")
        if heading != proof["exact_quote"]:
            continue
        role = next((name for name, rule in _FLOW_TITLE.items()
                     if rule.match(fold(heading).strip(" #*_"))), None)
        title_end = (source.get("grounding") or {}).get("range", {}).get("end")
        if not role or not (
            type(table_start) is int and type(title_end) is int
            and 0 <= table_start - title_end <= 10
        ):
            continue
        if not any(
            w["source_unit_id"] == source["source_unit_id"] and w["page"] == table["page"]
            and w["exact_quote"] == source["text"] for w in scope["witnesses"]
        ):
            continue
        day, months, conflict = caption_period(source["text"])
        start = duration_start(day, months) if not conflict and day and months else None
        if start:
            candidates[source["source_unit_id"]] = {
                "scope": scope["value"], "quote": heading, "day": day,
                "start": start, "duration_months": months, "statement": role,
            }
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def _flow_column(headers, fold):
    current = [cell for cell in headers if fold(cell["markdown"]).strip() == "ky nay"]
    if len(current) != 1 or current[0].get("colspan", 1) != 1:
        return None
    column = current[0]["col"]
    if any(
        cell is not current[0] and cell["col"] <= column < cell["col"] + cell.get("colspan", 1)
        and _OTHER_PERIOD.search(fold(cell["markdown"])) for cell in headers
    ):
        return None
    return column


def build(bundle: Path) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(bundle))
    from integration.portability import activate_bundle

    root = activate_bundle(bundle)
    from app.integrations.financial_exact_lookup import indexed_report_end
    from app.integrations.financial_interim_primary_rows import recover_interim_rows
    from finagent_pilot.retrieval import SourceDocument
    from finagent_pilot_clarify.understanding import make_context
    from finagent_pilot_visual.geometry import normalized_box
    from finagent_statement_catalog_v2.lookup import _source_period
    from finagent_statement_context.enrich import _headers
    from finagent_statement_lane.lookup import _title
    from finagent_v11.facts import _caption_period_state, _duration_start
    from scripts.financial_balance_reconciliation import reconcile_balance_units
    from scripts.financial_dated_statement_rows import recover_dated_statement_rows
    from source_context_resolver_v1 import _canonical_cell, fold, resolve_source_context

    path = root / "configs/pilot_source_manifest.json"
    raw_manifest = path.read_bytes()
    reviewed_units = json.loads(_UNIT_WITNESSES.read_text(encoding="utf-8"))
    documents = {}
    issuer_by_document = {}
    unscaled_balances = defaultdict(list)
    for doc_id, manifest in json.loads(raw_manifest)["documents"].items():
        issuer = (manifest.get("disclosure") or {}).get("ticker")
        issuer_by_document[doc_id] = issuer
        document = SourceDocument(root, doc_id)
        unit_witnesses = reviewed_units.get(document.document_pdf_sha256, ())
        report_context = make_context(SimpleNamespace(
            document=document, document_id=doc_id, source_document_id=document.source_document_id,
        ))
        index = document.index
        rows, duration_rows = [], []
        for item in document.metadata["candidates"].values():
            table = index["tables"].get(item.get("table_id"))
            if not table or item["source_type"] != "table" or item["status"] != "VERIFIED":
                continue
            heading = _title(index, table, item)
            flow = None
            flow_column = None
            if heading:
                heading = {**heading, "scope": _balance_scope(heading, fold)}
            else:
                flow = _flow_heading(
                    index, table, item, fold, _caption_period_state, _duration_start,
                )
                if not flow:
                    continue
                flow_column = _flow_column(_headers(index, table), fold)
                if flow_column is None:
                    continue
                heading = flow
            cells = table["cells"]
            code_columns = {
                cell["col"] for cell in cells if cell["row"] < 3
                and " ".join(fold(cell["markdown"]).replace("<br>", " ").split()) in {"ma so", "ms"}
            }
            if len(code_columns) > 1:
                continue
            code_column = next(iter(code_columns), -1)
            metric_ids = {metric["proof"]["source_unit_id"] for metric in item["metrics"]}
            for sid in item["numeric_source_ids"]:
                table_id, value = index["cells"][sid]
                if table_id != table["table_id"] or value["col"] <= code_column:
                    continue
                if flow and value["col"] != flow_column:
                    continue
                row = [cell for cell in cells if cell["row"] == value["row"]]
                codes = [cell["markdown"] for cell in row if cell["col"] == code_column
                         and re.fullmatch(r"\d{2,4}[a-zA-Z]?", cell["markdown"])]
                metrics = [cell for cell in row if cell["id"] in metric_ids
                           and cell["col"] < value["col"] and cell["col"] != code_column]
                if len(codes) > 1 or len(metrics) != 1:
                    continue
                identity = {
                    "candidate_id": sid, "source_document_id": index["source_document_id"],
                    "table_id": table_id, "page": table["page"], "row": value["row"],
                    "col": value["col"], "value": value["markdown"],
                }
                state = resolve_source_context(identity, index)
                period, unit = state["period"], state["unit"]
                reviewed = None
                if not flow and unit["status"] == "UNRESOLVED":
                    reviewed = _reviewed_column_unit(
                        unit_witnesses, index, table, value, heading, _canonical_cell, normalized_box,
                    )
                needs_balance_unit = (
                    not flow and not reviewed and issuer and heading["scope"]
                    and unit["status"] == "UNRESOLVED"
                    and unit["reason"] == "MISSING_SOURCE_UNIT_OWNERSHIP"
                    and period["status"] == "VERIFIED"
                    and period["reason"] == "EXPLICIT_SOURCE_INSTANT"
                    and codes and _canonical_cell(index, value, table)
                    and _canonical_cell(index, metrics[0], table)
                    and any(c["col"] == code_column and _canonical_cell(index, c, table) for c in row)
                )
                if not (needs_balance_unit or reviewed) and (unit["status"] != "VERIFIED" or not any(
                    w["kind"] != "VALUE_CELL" for w in unit["witnesses"]
                )):
                    continue
                if flow:
                    if unit["value"] not in {"vnd", "million_vnd"}:
                        continue
                    if period["status"] == "VERIFIED":
                        verified = period["value"]
                        if (verified.get("period_kind"), verified.get("period_start"),
                            verified.get("period_end")) != ("duration", flow["start"], flow["day"]):
                            continue
                    elif period["reason"] != "MISSING_SOURCE_PERIOD":
                        continue
                    if not _canonical_cell(index, metrics[0], table):
                        continue
                    day = flow["day"]
                elif period["status"] == "UNRESOLVED":
                    # V3 table admission uses V2's owned-title period proof. The
                    # current-end column may inherit that date from its own
                    # balance-sheet title without using the query or catalog date.
                    period = _relative_period(
                        index, table, value, identity, heading,
                        resolve_source_context, _source_period,
                    )
                if not flow:
                    if not period or period["status"] != "VERIFIED":
                        continue
                    day = period["value"].get("period_end")
                    if period["value"].get("period_kind") != "instant" or not day:
                        continue
                    if not any(w["kind"] == "CANONICAL_COLUMN_HEADER" for w in period["witnesses"]):
                        continue
                if not all(index["registry"][w["source_unit_id"]]["text"] == w["exact_quote"]
                           for field in (period, unit) for w in field["witnesses"]):
                    continue
                source = index["registry"][sid]
                ground = source.get("grounding") or {}
                context = table.get("grounding") or {}
                if source["page"] != table["page"] or ground.get("page") != source["page"]:
                    continue
                record = {
                    "code": codes[0].casefold() if codes else None,
                    "label": metrics[0]["markdown"],
                    "day": day, "unit": "vnd" if reviewed else unit["value"], "scope": heading["scope"],
                    "heading": heading["quote"],
                    "source_id": sid, "page": source["page"], "table_id": table_id,
                    "row": value["row"], "col": value["col"], "quote": source["text"],
                    "box": ground.get("box"), "table_box": context.get("box"),
                }
                if needs_balance_unit:
                    unscaled_balances[doc_id, table_id].append({
                        **record, "document_id": doc_id, "ticker": issuer,
                        "document_sha256": document.document_pdf_sha256,
                    })
                elif flow:
                    if not normalized_box(record["box"]) or not normalized_box(record["table_box"]):
                        continue
                    duration_rows.append({**record, "statement": flow["statement"],
                                          "duration_months": flow["duration_months"]})
                else:
                    rows.append({**record, "reviewed_unit": reviewed} if reviewed else record)
        indexed = {row["source_id"] for row in [*rows, *duration_rows]}
        # Local statement and report-note witnesses are also available during
        # indexing. Use the same checks as online recovery for these statements.
        for row in recover_interim_rows(
            index, [], document.metadata["candidates"].values(), resolve_source_context,
        ):
            if row["source_id"] in indexed or row["period_status"] != "VERIFIED":
                continue
            if row.get("period_kind") == "instant":
                rows.append(row)
            elif row.get("statement") == "income_statement" and row.get("period_start"):
                duration_rows.append({**row, "statement": "income"})
            indexed.add(row["source_id"])
        duration_rows.extend(
            row for row in recover_dated_statement_rows(index) if row["source_id"] not in indexed
        )
        documents[doc_id] = {
            "sha256": document.document_pdf_sha256,
            "pdf": document.document_pdf_path.relative_to(bundle).as_posix(),
            "rows": rows,
            "duration_rows": duration_rows,
            "report_period": report_context["report_period"],
        }
        if indexed_report_end(documents[doc_id], document.document_pdf_sha256) is None:
            documents[doc_id]["report_period"] = None
    reference_balances = [
        {**row, "document_id": doc_id, "ticker": issuer, "document_sha256": record["sha256"]}
        for doc_id, record in documents.items()
        if (issuer := issuer_by_document[doc_id])
        for row in record["rows"]
    ]
    for (doc_id, table_id), candidates in unscaled_balances.items():
        rows = documents[doc_id]["rows"]
        if not any(row["table_id"] == table_id for row in rows):
            rows.extend(reconcile_balance_units(candidates, reference_balances))
    return {"source_manifest_sha256": hashlib.sha256(raw_manifest).hexdigest(),
            "documents": documents}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = build(args.bundle.resolve(strict=True))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False)
