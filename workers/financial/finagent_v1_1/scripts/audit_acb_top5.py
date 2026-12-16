"""Compile source-reviewed post-lock annotations, never run inference."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
from html import escape, unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re


LABELS = {"COMPLETE_DIRECT", "COMPLETE_ALTERNATE", "PARTIAL", "NO_SUPPORT", "UNCERTAIN"}
STAGES = {"retrieval", "representation", "ranking", "binding", "routing", "narrative", "multiple", "none", "uncertain"}
CLASSIFICATION = "MODEL_ASSISTED_SOURCE_REVIEW_PENDING_HUMAN"
R6_LOCK = "57ef8faa60751b728e85652c1622e8df2e217fea6608078e4c8943a079bf6d38"
BASELINE_LOCK = "7065a8a8d9ab6c189e44da673bc5bca666e20afb420ac11514c1b86d674285af"
GOLD_SHA = "a909218b0e68db596ff6fdd6c783f573fba15a1e258fc249c13c0379b13933b0"


def require(value, message):
    if not value:
        raise ValueError(message)


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain(text):
    parser = PlainText()
    parser.feed(str(text))
    return re.sub(r"\s+", " ", unescape(" ".join(parser.parts))).strip()


def compile_rows(raw, annotations, raw_metrics, *, expected_count=50):
    def index(rows, field):
        require(len(rows) == expected_count, "record count mismatch")
        ids = [row[field] for row in rows]
        require(len(set(ids)) == expected_count, "duplicate identifiers")
        return dict(zip(ids, rows))

    source = index(raw, "qa_id")
    notes = index(annotations, "qa_id")
    metrics = index(raw_metrics, "qa_id")
    require(set(source) == set(notes) == set(metrics), "review ID set mismatch")
    result = []
    for qa_id, record in source.items():
        note = notes[qa_id]
        chunks = record["results"]
        require(len(chunks) == 5 and [c["rank"] for c in chunks] == [1, 2, 3, 4, 5]
                and len({c["chunk_id"] for c in chunks}) == 5, "five ordered distinct chunks required")
        require(note.get("classification") == CLASSIFICATION, "model review must not be called human acceptance")
        label = note.get("top5_support_label")
        require(label in LABELS and note.get("baseline_loss_stage") in STAGES, "unregistered review label or stage")
        for field in ("information_required", "observed_information", "missing_or_conflicting_information",
                      "reviewer_reasoning", "baseline_trace_note"):
            require(isinstance(note.get(field), str) and note[field].strip(), "missing review explanation: " + field)
        support, quotes = note.get("support_chunk_ids"), note.get("exact_support_quotes")
        require(isinstance(support, list) and len(set(support)) == len(support)
                and set(support) <= {c["chunk_id"] for c in chunks}, "support chunk not in Top5")
        require(isinstance(quotes, list) and all(isinstance(q, str) and plain(q) for q in quotes), "quote schema")
        texts = [plain(c["content"]) for c in chunks if c["chunk_id"] in support]
        require(all(any(plain(quote) in text for text in texts) for quote in quotes), "support quote does not resolve")
        require(not label.startswith("COMPLETE") or bool(support) and bool(quotes), "complete support needs quotes")
        outside = note.get("source_context_outside_top5")
        context = note.get("source_context_ids")
        require(type(outside) is bool and isinstance(context, list)
                and all(isinstance(v, str) and v for v in context)
                and (not outside or bool(context)), "outside context must be declared")
        result.append({**note, "question": record["question"], "top5": chunks,
                       "canonical_complete_at_5": metrics[qa_id]["CompleteCoverage@5"] == 1,
                       "human_verdict": None})
    return result


def render_html(rows):
    out = ["<!doctype html><html lang='vi'><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width,initial-scale=1'>",
           "<title>ACB: Query - Top5 - Nguồn - Điểm mất</title>",
           "<style>body{font:15px/1.5 system-ui;margin:24px;color:#20252a;max-width:1400px}"
           "table{border-collapse:collapse;width:100%;table-layout:fixed}td,th{padding:8px;border:1px solid #ccd2d7;"
           "vertical-align:top;text-align:left;overflow-wrap:anywhere}th{background:#e8f1ee}"
           "pre{white-space:pre-wrap;overflow-wrap:anywhere}details{margin:12px 0;border-bottom:1px solid #ccd2d7}"
           "summary{cursor:pointer;padding:10px 0;font-weight:600}blockquote{border-left:3px solid #718d7b;padding-left:12px}"
           "a{color:#17644f}h2{font-size:19px}</style>",
           "<h1>ACB: Query → Top5 → nguồn → điểm mất</h1>",
           f"<p>{CLASSIFICATION}. Đã đọc đủ 50 câu; nhãn trợ lý chưa được human adjudication. "
           "Không thay Gold hoặc điểm strict; không gọi model/API mới.</p>",
           "<p>Các nhãn COMPLETE có thể cần context ngoài Top5; xem cờ bên dưới. "
           "Canonical complete và nhận định ngữ nghĩa được giữ riêng.</p>",
           "<table><thead><tr><th>ID / Query</th><th>Top5</th><th>Cần tìm / thực có</th><th>Nhãn / điểm mất</th></tr></thead><tbody>"]
    for row in rows:
        chunks = "<br>".join(f"{c['rank']}. {escape(c['chunk_id'])} (p{c.get('page')})" for c in row["top5"])
        out.append(f"<tr><td><a href='#{escape(row['qa_id'])}'>{escape(row['qa_id'])}</a><br>{escape(row['question'])}</td>"
                   f"<td>{chunks}</td><td>{escape(row['information_required'])}<hr>{escape(row['observed_information'])}</td>"
                   f"<td>{escape(row['top5_support_label'])}<br>{escape(row['baseline_loss_stage'])}<br>"
                   f"Canonical complete: {row['canonical_complete_at_5']}<br>Context ngoài Top5: {row['source_context_outside_top5']}</td></tr>")
    out.append("</tbody></table>")
    for row in rows:
        out.append(f"<section id='{escape(row['qa_id'])}'><h2>{escape(row['qa_id'])}: {escape(row['question'])}</h2>")
        for field in ("reviewer_reasoning", "missing_or_conflicting_information", "baseline_trace_note"):
            out.append(f"<p><strong>{field}</strong>: {escape(row[field])}</p>")
        out.append(f"<p>Context IDs ngoài/đối chiếu nguồn: {escape(', '.join(row['source_context_ids']))}</p>")
        for quote in row["exact_support_quotes"]:
            out.append(f"<blockquote>{escape(quote)}</blockquote>")
        for chunk in row["top5"]:
            out.append(f"<details><summary>Rank {chunk['rank']}: {escape(chunk['chunk_id'])}, page {chunk.get('page')}</summary>"
                       f"<pre>{escape(plain(chunk['content']))}</pre></details>")
        out.append("</section>")
    return "\n".join(out) + "</html>\n"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, required=True)
    args = parser.parse_args()
    project = args.project_root.resolve()
    own = project / "finagent_v1_1"
    directory = own / "runs/acb_top5_audit_20261021_a"
    destination = directory / "compiled"
    require(not destination.exists(), "audit output already exists; do not overwrite")
    accessed = []

    def read(path, jsonl=False):
        value = path.read_bytes()
        accessed.append({"path": str(path), "sha256": hashlib.sha256(value).hexdigest(), "size_bytes": len(value),
                         "stage": "POST_LOCK_AUDIT_NOT_INFERENCE"})
        return [json.loads(line) for line in value.decode("utf-8").splitlines() if line.strip()] if jsonl else json.loads(value)

    run = own / "runs/capability_r6_20261021_b"
    baseline = own / "runs/live_baseline_r5_outcomes_20261021_a"
    for root, expected in ((run, R6_LOCK), (baseline, BASELINE_LOCK)):
        require(sha(root / "prediction_lock.json") == expected, "accepted prediction lock drift")
        lock = read(root / "prediction_lock.json")
        require(lock["PREDICTIONS_LOCKED"] is True, "predictions not locked")
        manifest = read(root / "report_manifest.json")
        require(manifest["prediction_lock_sha256"] == expected, "report/lock mismatch")
        for relative, pin in manifest["artifacts"].items():
            path = (root / relative).resolve()
            require(path.is_relative_to(root) and sha(path) == pin["sha256"]
                    and path.stat().st_size == pin["size_bytes"], "report artifact drift")
        if root == run:
            for name in ("r2.jsonl", "raw_mapping.jsonl", "rrf_rankings.jsonl"):
                relative = "acb_dev2/raw_live/" + name
                require(sha(root / relative) == lock["attempt_artifacts"][relative]["sha256"], "raw lock drift")
    gold = project / "heldout_acb_2025_h1/QA/qa_gold_heldout.jsonl"
    require(sha(gold) == GOLD_SHA, "accepted Gold drift")
    raw = read(run / "acb_dev2/raw_live/r2.jsonl", True)
    mapping = read(run / "acb_dev2/raw_live/raw_mapping.jsonl", True)
    report = read(baseline / "evaluation/acb_dev2.json")
    annotations = read(directory / "annotations_001_025.jsonl", True) + read(directory / "annotations_026_050.jsonl", True)
    rows = compile_rows(raw, annotations, report["notebook_layers"]["raw_retrieval"]["per_question"])
    registry = read(project / "heldout_acb_2025_h1/phase8/source_registry/source_registry.jsonl", True)
    valid_context = {r["source_unit_id"] for r in registry} | {c["chunk_id"] for c in mapping}
    for row in rows:
        require(set(row["source_context_ids"]) <= valid_context, "unknown source context ID")
    summary = {"status": "ACB_50_TOP5_REVIEW_DRAFT_COMPLETE_NOT_HUMAN_ADJUDICATED", "qa_count": len(rows),
               "classification": CLASSIFICATION, "labels": dict(Counter(row["top5_support_label"] for row in rows)),
               "outside_context_count": sum(row["source_context_outside_top5"] for row in rows),
               "stage_annotations": dict(Counter(row["baseline_loss_stage"] for row in rows)),
               "canonical_complete_at_5": sum(row["canonical_complete_at_5"] for row in rows),
               "semantic_accuracy": None, "human_accepted_count": 0, "model_api_calls": 0,
               "old_gold_or_scores_modified": False, "annotations_are_inference_inputs": False,
               "timestamp": datetime.now(timezone.utc).isoformat()}
    destination.mkdir()

    def write(name, value):
        with (destination / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(value)

    write("query_top5_audit.jsonl", "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    write("query_top5_audit.html", render_html(rows))
    write("summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    write("access_log.json", json.dumps({"compiler_reads": accessed, "model_api_calls": 0,
          "limitation": "Compiler read log; agent source inspection is declared separately, not an OS audit of prior reads."},
          ensure_ascii=False, indent=2) + "\n")
    for entry in accessed:
        require(sha(entry["path"]) == entry["sha256"], "input changed during compilation")
    pins = {path.name: {"sha256": sha(path), "size_bytes": path.stat().st_size} for path in destination.iterdir()}
    write("manifest.json", json.dumps({"classification": CLASSIFICATION, "artifacts": pins,
          "script_sha256": sha(__file__), "self_reference": False}, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
