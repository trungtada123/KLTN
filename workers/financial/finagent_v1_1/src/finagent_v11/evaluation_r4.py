"""Explicit post-lock status projection; numeric rubric remains V2 unchanged."""

from copy import deepcopy


def numeric_protocol_view(predictions):
    rows = deepcopy(predictions)
    for row in rows:
        if row.get("status") in {"MODEL_GROUNDED_DRAFT_REQUIRES_REVIEW", "MODEL_NUMERIC_DRAFT_REQUIRES_REVIEW"}:
            if row.get("automatic_release_authorized") is not False or row.get("human_review_required") is not True:
                raise ValueError("model draft missing review boundary")
            row["original_prediction_status"] = row["status"]
            row["status"] = "VERIFIED_DRAFT"
            row["evaluation_projection"] = "ANSWERED_DRAFT_STATUS_ONLY_NOT_SEMANTIC_APPROVAL"
    return rows
