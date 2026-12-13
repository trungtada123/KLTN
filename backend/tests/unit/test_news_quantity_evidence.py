"""Regression cases for evidence selection in quantitative news questions."""
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace

from app.contexts.news.application.evidence_coverage import (
    matching_quantities,
    quantity_checks,
    quantity_spans,
)
from app.contexts.news.infrastructure.llm_ranking import _rank_quote_offsets


class QuantityEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.doc = SimpleNamespace(
            id="one", title="Tin doanh nghiệp", published_at=datetime.now(UTC),
            text="Tin doanh nghiệp Năm 2024, công ty tăng giá trung bình 4% cho 28 đối tác "
                 "và dự kiến điều chỉnh cho 35 đối tác vào năm 2025.",
        )
        self.question = "Công ty tăng giá cho bao nhiêu đối tác và mức tăng trung bình là bao nhiêu?"
        self.checks = quantity_checks(self.question)

    def test_units(self):
        self.assertEqual(matching_quantities(self.checks, "Lãi 32 tỷ đồng năm 2024."), set())
        self.assertEqual(matching_quantities(self.checks, "28 đối tác."), {"count_doi_tac"})
        self.assertEqual(len(quantity_checks("Có bao nhiêu nhà máy và bao nhiêu cửa hàng?")), 2)
        self.assertEqual(quantity_checks("Tóm tắt tin doanh nghiệp gần đây."), {})

    def test_year_and_exact_offsets(self):
        text = self.doc.text
        parts = quantity_spans(self.doc, [(0, len(text), text)], self.question + " Năm 2025")
        self.assertEqual(len(parts), 1)
        start, end, part = parts[0]
        self.assertEqual(text[start:end], part)
        self.assertIn("35 đối tác", part)
        self.assertEqual(matching_quantities(self.checks, part), {"count_doi_tac"})

    async def test_only_known_ids(self):
        async def rank(question, candidates, **kwargs):
            self.assertIn("28 đối tác", candidates[0]["excerpt"])
            return ["bad", "p1", "p1"]

        offsets, status = await _rank_quote_offsets(
            [self.doc], SimpleNamespace(rank_news=rank), user_id="qa",
            question=self.question, checks=self.checks,
        )
        self.assertEqual(status, "ranked")
        self.assertEqual(offsets, {"one": (self.doc.text.index("Năm"),)})

    def test_plan_cannot_borrow_prior_rate(self):
        text = self.doc.text
        question = "Dự kiến điều chỉnh cho bao nhiêu đối tác năm 2025 và mức tăng trung bình là bao nhiêu?"
        parts = quantity_spans(self.doc, [(0, len(text), text)], question)
        assert len(parts) == 1
        left, right, quote = parts[0]
        assert quote == text[left:right]
        assert matching_quantities(quantity_checks(question), quote) == {"count_doi_tac"}

    def test_unrelated_metric_and_currency(self):
        question = "Giá trị thương hiệu đạt bao nhiêu tỷ USD?"
        checks = quantity_checks(question)
        assert not matching_quantities(checks, "Giá trị thương hiệu đạt 7 tỷ đồng.")
        text = "Doanh thu đạt 4 tỷ USD."
        doc = SimpleNamespace(title="Kinh doanh", text=text)
        assert not quantity_spans(doc, [(0, len(text), text)], question)
        assert not quantity_checks("Tóm tắt tình hình các nhà máy sản xuất.")

    async def test_provider_timeout_preserves_local_selection(self):
        from app.contexts.news.application.planner import plan_news_query
        from app.contexts.news.application.service import _select_quotes
        from test_news_phase0 import article

        async def timeout(*args, **kwargs):
            raise TimeoutError

        text = "Năm 2024, công ty tăng giá trung bình 4% cho 28 đối tác và dự kiến điều chỉnh giá cho 35 đối tác vào năm 2025."
        doc = article(text=text).model_copy(update={"title": "Kinh doanh"})
        offsets, status = await _rank_quote_offsets(
            [doc], SimpleNamespace(rank_news=timeout), user_id="qa",
            question=self.question, checks=self.checks,
        )
        assert not offsets and status == "unavailable"
        spans = _select_quotes(doc, plan_news_query(self.question), quantities=self.checks)
        assert len(spans) == 1
        start, end, quote = spans[0]
        assert text[start:end] == quote and "28 đối tác" in quote and "35 đối tác" not in quote

    def test_digest_month_without_model_scope(self):
        from datetime import date
        from app.contexts.news.application.planner import news_publication_month
        assert news_publication_month("Tổng hợp tin nổi bật của doanh nghiệp trong tháng 2/2024") == (
            date(2024, 2, 1), date(2024, 2, 29)
        )
        assert news_publication_month("Dự kiến hoàn thành trong tháng 2/2024?") is None
        assert news_publication_month("Tóm tắt tin trong tháng 13/2024") is None
