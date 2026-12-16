"""Read-only HPG PDF source review; append-only page renders, no QA or model."""

import argparse
from pathlib import Path
import hashlib
import json


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def render(pdf, output, expected, pages):
    import fitz
    pdf, output = Path(pdf).resolve(), Path(output).resolve()
    own = Path(__file__).resolve().parents[1]
    if not output.is_relative_to(own / "runs"):
        raise ValueError("HPG review renders must stay in own v1.1 runs")
    if digest(pdf) != expected:
        raise ValueError("PDF hash drift")
    output.mkdir(parents=True, exist_ok=False)
    artifacts = []
    with fitz.open(pdf) as document:
        for page_number in pages:
            page = document[page_number - 1]
            path = output / f"hpg_pdf_page_{page_number:03d}.png"
            pixmap = page.get_pixmap(matrix=fitz.Matrix(1.6, 1.6), alpha=False)
            pixmap.save(path)
            artifacts.append({"pdf_page": page_number, "path": str(path), "sha256": digest(path),
                              "width": pixmap.width, "height": pixmap.height})
        page_count = len(document)
    if digest(pdf) != expected:
        raise ValueError("PDF changed during review render")
    record = {"pdf_sha256": expected, "pdf_page_count": page_count, "renderer": "PyMuPDF",
              "renderer_version": fitz.VersionBind, "source_review_only": True,
              "page_selection": "Balance sheet, income statement and cash flow physical PDF pages",
              "artifacts": artifacts, "gold_reads": 0, "gemini_calls": 0,
              "predictions_executed": False, "fpt_content_reads": 0}
    with (output / "render_receipt.json").open("x", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    print(json.dumps({"pages": pages, "output": str(output), "pdf_sha256": expected}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--pages", type=int, nargs="+", required=True)
    args = parser.parse_args()
    render(args.pdf, args.output, args.expected_sha256, args.pages)
