"""Running-registry metadata projection; no provider or numeric accuracy claim."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app.contexts.query.infrastructure.public_query_context import build_public_query_context


class Db:
    def scalars(self, _statement):
        return [SimpleNamespace(ticker="AAA", company_name="Alpha", exchange="HOSE")]


class Exact:
    def __init__(self, registered=True, digest="pdf-version-a"):
        self.registered = registered
        self.documents = {
            "report-a": {
                "sha256": digest,
                "rows": [
                    {"day": "2025-06-30", "scope": "separate", "amount": "NUMERIC_ANSWER_SENTINEL"}
                ],
                "report_period": {
                    "value": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"}
                },
                "duration_rows": [
                    {"label": "Lợi nhuận trước thuế", "amount": "NUMERIC_ANSWER_SENTINEL"},
                    {"label": "Lợi nhuận sau thuế"},
                ],
            }
        }

    def _registered(self):
        return self.registered


class Reports:
    enabled = True

    def __init__(self, **kwargs):
        self._exact = Exact(**kwargs)

    def catalog(self):
        return {
            "documents": [
                {
                    "document_id": "report-a",
                    "ticker": "AAA",
                    "title": "Alpha H1 2025",
                    "sha256": "pdf-version-a",
                }
            ]
        }


def build(reports=None):
    return build_public_query_context(Db(), now=datetime(2026, 1, 2, tzinfo=UTC), reports=reports)


def test_source_catalog_yields_own_dates_scope_and_choices_without_numeric_rows():
    context = build(Reports())
    assert context["documents"][0]["instant_dates"] == ["2025-06-30"]
    assert context["documents"][0]["scope"] == "separate"
    assert {c["value"] for c in context["metric_ambiguities"][0]["candidates"]} == {
        "pretax_profit",
        "aftertax_profit",
    }
    assert "NUMERIC_ANSWER_SENTINEL" not in json.dumps(context)


def test_unregistered_exact_index_cannot_supply_dates_or_choices():
    context = build(Reports(registered=False))
    assert context["documents"][0]["instant_dates"] == []
    assert context["metric_ambiguities"] == []


def test_another_pdf_version_is_rejected_instead_of_reusing_old_metadata():
    with pytest.raises(ValueError, match="another PDF"):
        build(Reports(digest="another-pdf"))


def test_financial_worker_not_needed_for_market_public_context():
    context = build(None)
    assert next(e for e in context["entities"] if e["ticker"] == "AAA")["services"] == [
        "market",
        "news",
    ]
    assert context["documents"] == []


def test_runtime_clock_not_replaced_by_frozen_development_dates():
    assert build()["calendar_anchor"] == "2026-01-02T00:00:00+00:00"
