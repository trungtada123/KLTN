"""Saved parser boundary mặc định; API adapter chỉ chạy khi được gọi tường minh."""

from copy import deepcopy
from pathlib import Path
import hashlib
import json
import os


PARSER_CONTRACT = {
    "source_notebook": "phase_1_2.ipynb",
    "source_cell_index": 1,
    "sdk": "landingai_ade",
    "sdk_historical_version": "1.18.1",
    "api": "LandingAIADE.v2.parse",
    "requested_model": "dpt-3-pro-latest",
    "historical_actual_model_version": "dpt-3-pro-20260710",
    "options": {"inline_markdown": True, "atomic_grounding": True,
                "blocks": {"table": {"format": "html"}}},
}


def load_saved_report_structure(path):
    """Đọc boundary đã lưu, không gọi external parser để làm mới benchmark."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError("Saved report_structure phải là JSON object.")
    structure = data.get("structure", data)
    if not isinstance(structure, dict) or structure.get("type") != "document":
        raise ValueError("Saved parser boundary thiếu document structure.")
    return structure


def parse_pdf(pdf_path, *, api_key=None, client_factory=None):
    """Adapter production tương lai; không được gọi trong benchmark saved-boundary."""
    secret = api_key if api_key is not None else os.environ.get("LANDINGAI_API_KEY")
    if not isinstance(secret, str) or not secret.strip():
        raise RuntimeError("WAITING_FOR_LANDINGAI_SECRET: LANDINGAI_API_KEY chưa có.")
    if client_factory is None:
        from landingai_ade import LandingAIADE
        client_factory = LandingAIADE
    document = Path(pdf_path)
    client = client_factory(apikey=secret)
    response = client.v2.parse(
        document=document,
        model=PARSER_CONTRACT["requested_model"],
        options=deepcopy(PARSER_CONTRACT["options"]),
    )
    full_response = response.model_dump(mode="json")
    structure = response.structure.model_dump(mode="json")
    metadata = full_response.get("metadata") or {}
    actual_model = metadata.get("model_version")
    manifest = {
        "requested_model": PARSER_CONTRACT["requested_model"],
        "actual_returned_model_version": actual_model,
        "phase1_options": deepcopy(PARSER_CONTRACT["options"]),
        "pdf_sha256": hashlib.sha256(document.read_bytes()).hexdigest(),
        "metadata": metadata,
        "model_revision_matches_historical": (
            actual_model == PARSER_CONTRACT["historical_actual_model_version"]),
        "status": "HUMAN_REVIEW_REQUIRED_FOR_NEW_EXTERNAL_PARSER_RUN",
        "api_key_persisted": False,
    }
    return {"report_structure": structure, "report_response": full_response,
            "report_markdown": response.markdown,
            "parser_compatibility_manifest": manifest}
