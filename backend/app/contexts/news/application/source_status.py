"""Describe acquisition results without confusing missing evidence with outages."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.contexts.news.application.discovery_policy import has_requested_value, requires_number
from app.contexts.news.application.planner import explicit_web_news_requested
from app.contexts.news.application.search_focus import fold_text
from app.contexts.news.infrastructure.sources import source_for_url

_INTERRUPTION_MARKERS = (
    "discovery failed",
    "provider failed",
    "collection stopped",
    "retrieval failed",
    "did not finish",
    "exceeded",
    "news_discovery_unavailable",
    "timeout",
    "backfill failed",
)
_CONTENT_UNAVAILABLE_MARKERS = (
    "no permitted full article text",
    "no permitted article text",
)


def discovery_outcome(
    *,
    mode: str,
    historical: bool,
    attempted: bool,
    warnings: Sequence[str] = (),
    counts: Mapping[str, int] | None = None,
    collector_stats: Mapping[str, int] | None = None,
    failed: bool = False,
) -> dict:
    """A complete attempt is never a claim that all news on the web was checked."""
    stats, counts = collector_stats or {}, counts or {}
    interrupted = (
        failed
        or any(
            any(marker in str(warning).casefold() for marker in _INTERRUPTION_MARKERS)
            for warning in warnings
        )
        or any(
            int(stats.get(field, 0)) > 0
            for field in (
                "article_failures",
                "discovery_failures",
            )
        )
    )
    unavailable_text = any(
        any(marker in str(warning).casefold() for marker in _CONTENT_UNAVAILABLE_MARKERS)
        for warning in warnings
    )
    all_providers_failed = (
        int(stats.get("attempted_discovery_provider_count", 0)) > 0
        and int(stats.get("successful_discovery_provider_count", 0)) == 0
        and int(stats.get("discovery_failures", 0))
        >= int(stats.get("attempted_discovery_provider_count", 0))
        and int(counts.get("saved_versions", 0)) == 0
        and int(stats.get("reused_cached", 0)) == 0
    )
    if not attempted:
        status = "historical" if historical else "not_requested"
    elif failed or all_providers_failed:
        status = "failed"
    elif interrupted or unavailable_text:
        status = "partial"
    else:
        status = "complete"
    reused = int(counts.get("reused_incoming", 0)) + int(stats.get("reused_cached", 0))
    return {
        "effective_mode": mode,
        "attempted": attempted,
        "status": status,
        "counts": {
            "new_urls": int(counts.get("new_urls", 0)),
            "new_versions": int(counts.get("new_versions", 0)),
            "reused": reused,
            "saved_versions": int(counts.get("saved_versions", 0)),
        },
        "warnings": list(dict.fromkeys(str(warning) for warning in warnings)),
    }


def _requested_freshness(question: str) -> str | None:
    text = "".join(
        char
        for char in unicodedata.normalize("NFD", question.casefold().replace("đ", "d"))
        if not unicodedata.combining(char)
    )
    units = {
        "gio": "giờ",
        "tieng": "giờ",
        "h": "giờ",
        "hour": "giờ",
        "hours": "giờ",
        "ngay": "ngày",
        "day": "ngày",
        "days": "ngày",
        "tuan": "tuần",
        "week": "tuần",
        "weeks": "tuần",
        "thang": "tháng",
        "month": "tháng",
        "months": "tháng",
    }
    unit = "|".join(units)
    relative = re.search(
        rf"\b(?P<count>\d{{1,3}})\s*(?P<unit>{unit})\s+"
        r"(?:qua|gan nhat|gan day|vua qua|tro lai day)\b",
        text,
    ) or re.search(rf"\b(?:last|past)\s+(?P<count>\d{{1,3}})\s*(?P<unit>{unit})\b", text)
    # A bare hour window is common in short news requests (e.g. 'FPT 48h').
    # A period such as '3 tháng đầu năm 2025' is not a request for current news.
    bare_hours = re.search(
        r"\b(?P<count>\d{1,3})\s*(?P<unit>gio|tieng|h|hours?)\b",
        text,
    )
    if bare_hours and re.search(r"\b(?:luc|vao|at)\s*$", text[: bare_hours.start()]):
        bare_hours = None
    relative = relative or bare_hours
    if relative:
        return f"trong {relative['count']} {units[relative['unit']]} qua"
    for marker, label in (
        ("hom nay", "hôm nay"),
        ("hom qua", "hôm qua"),
        ("today", "hôm nay"),
        ("yesterday", "hôm qua"),
        ("tuan nay", "tuần này"),
        ("thang nay", "tháng này"),
        ("gan day", "gần đây"),
        ("moi nhat", "mới nhất"),
        ("tin moi", "mới nhất"),
        ("co gi moi", "mới nhất"),
        ("hien tai", "hiện tại"),
        ("den nay", "đến nay"),
        ("latest", "mới nhất"),
        ("recent", "gần đây"),
        ("recently", "gần đây"),
    ):
        if re.search(r"(?<!\w)" + marker + r"(?!\w)", text):
            return label
    return None


def source_status_lines(
    outcome: dict | None,
    *,
    question: str | None = None,
    answer_supported: bool = False,
    answer_has_specific_gap: bool = False,
) -> list[str]:
    """Show only source limits that change how the answer should be read.

    Collection counts and article-version attribution remain in the structured
    outcome for traces; they do not describe the publication date of the news.
    """
    if not isinstance(outcome, dict):
        return []
    status = outcome.get("status")
    if status == "historical":
        return ["Dữ liệu tại mốc bạn chọn; không tìm thêm trên web."]
    if status == "not_requested":
        return ["Theo tin đã lưu trong kho; không tìm thêm trên web."]
    if status in {"failed", "partial"} and question is not None:
        freshness = _requested_freshness(question)
        if freshness:
            if status == "failed":
                return [f"Chưa cập nhật được tin {freshness}; kết quả dựa trên kho đã lưu."]
            return [
                f"Chưa kiểm tra đầy đủ tin {freshness}; kết quả dựa trên các nguồn đã đọc.",
            ]
        if answer_supported or answer_has_specific_gap:
            # A failed ancillary feed does not weaken an already supported
            # answer about an earlier event. A missing requested item is already
            # explained beside that item. Diagnostics remain in outcome.
            return []
    if status == "failed":
        return ["Chưa cập nhật được tin trên web; kết quả dựa trên kho đã lưu."]
    if status == "partial":
        return ["Một số nguồn chưa đọc được; kết quả dựa trên các nguồn đã dẫn."]
    return []


def specific_article_supported(result: Mapping, question: str) -> bool:
    """A cited, bounded fact can be complete despite an ancillary provider error."""
    context = result.get("_news_query_context") or {}
    discovery = result.get("_news_discovery") or {}
    sources = context.get("source_ids") or ()
    if (
        discovery.get("status") != "partial"
        or discovery.get("coverage") != "verified_archive"
        or discovery.get("reason") == "explicit_refresh"
        or result.get("status") != "success"
        or len(sources) != 1
        or not requires_number(question)
        or re.search(
            r"\b(?:moi nhat|tong hop|tat ca|liet ke|so sanh|nhieu nguon|latest|compare)\b",
            fold_text(question),
        )
        or not all(result.get("_news_answer_coverage", {}).values())
    ):
        return False
    answer = result.get("answer", "")
    urls = set()
    for claim in result.get("claims", []):
        for item in claim.get("evidence", []):
            url = item.get("source_url", "")
            quote = item.get("quote", "")
            if not url or url not in answer or not has_requested_value(question, quote):
                continue
            try:
                date_time = datetime.fromisoformat(item["published_at"])
                if not (
                    source_for_url(url).id == sources[0]
                    and datetime.fromisoformat(context["window_start"])
                    <= date_time
                    <= datetime.fromisoformat(context["window_end"])
                ):
                    continue
            except (KeyError, ValueError, TypeError):
                continue
            # Exclude numbers that only occur in URLs or in the publication date.
            numbers = r"(?<![\w/])\d+(?:[.,]\d+)*\s*%?(?![\w/])"
            values = {v.strip() for v in re.findall(numbers, quote)}
            body = re.sub(r"https?://\S+|\[\d+\.?|\d{1,2}/\d{1,2}/\d{4}", "", answer)
            if any(
                v.strip() in values and has_requested_value(question, v)
                for v in re.findall(numbers, body)
            ):
                urls.add(url)
    return len(urls) == 1


def dated_publisher_answer_supported(
    result: Mapping,
    *,
    source_ids: Sequence[str],
    requested_day: date | None,
    question: str,
    force_refresh: bool,
) -> bool:
    """A supported article lookup can finish even if supplementary discovery failed."""
    if not force_refresh and len(source_ids) == 1 and specific_article_supported(result, question):
        return True
    if (
        len(source_ids) != 1
        or requested_day is None
        or force_refresh
        or explicit_web_news_requested(question)
        or _requested_freshness(question)
        or result.get("status") != "success"
    ):
        return False
    urls = set()
    for claim in result.get("claims", []):
        for evidence in claim.get("evidence", []):
            url = evidence.get("source_url") or evidence.get("url")
            published = evidence.get("published_at")
            if not url or not published or not evidence.get("quote"):
                continue
            try:
                publisher = source_for_url(url)
                stamp = (
                    datetime.fromisoformat(published) if isinstance(published, str) else published
                )
            except ValueError:
                continue
            if (
                publisher.id == source_ids[0]
                and stamp.tzinfo is not None
                and stamp.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date() == requested_day
                and url in result.get("answer", "")
            ):
                urls.add(url)
    return len(urls) == 1


def ingestion_progress(counts: Mapping[str, int]) -> str:
    return (
        f"Thêm {int(counts.get('new_urls', 0))} URL mới, "
        f"{int(counts.get('new_versions', 0))} phiên bản cập nhật; "
        f"tái sử dụng {int(counts.get('reused', 0))} phiên bản đã có. "
    )
