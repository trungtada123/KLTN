"""Describe acquisition results without confusing missing evidence with outages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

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


def source_status_lines(outcome: dict | None) -> list[str]:
    if not isinstance(outcome, dict):
        return []
    status = outcome.get("status")
    versions = outcome.get("cited_versions") or {}
    total = versions.get("total", 0)
    attribution = []
    if total and versions.get("previously_saved") == total:
        attribution.append("Các bài được dẫn bên dưới đều đã có trong kho trước lượt này.")
    elif versions.get("collected_this_turn"):
        fresh = versions["collected_this_turn"]
        attribution.append(f"Có {fresh} phiên bản bài được dẫn vừa thu nhận trong lượt này.")
    if status == "historical":
        return [
            "**Nguồn: dữ liệu tại mốc đã chọn.** Lượt này không tìm web; "
            "chỉ dùng phiên bản nguồn đã có tại thời điểm phân tích.",
        ]
    if status == "not_requested":
        return ["**Nguồn: kho đã lưu.** Lượt này không tìm thêm bài trên web."]
    if status == "failed":
        return [
            "**Nguồn: cập nhật web chưa thực hiện được.** Mình tiếp tục dùng nguồn đã lưu; "
            "chưa thể kết luận có hay không có tin mới trên web.",
        ] + attribution
    if status == "partial":
        return [
            "**Nguồn: đã thử cập nhật web, nhưng kiểm tra chưa đầy đủ.** Một số nguồn hoặc "
            "nội dung chưa đọc được; các nguồn dùng được vẫn được giữ để trả lời.",
        ] + attribution
    if status == "complete":
        return [
            "**Nguồn: đã cập nhật web và đối chiếu kho.** Kết quả trong phạm vi các nguồn "
            "và thời gian đã kiểm, không phải toàn bộ tin trên web.",
        ] + attribution
    return []


def ingestion_progress(counts: Mapping[str, int]) -> str:
    return (
        f"Thêm {int(counts.get('new_urls', 0))} URL mới, "
        f"{int(counts.get('new_versions', 0))} phiên bản cập nhật; "
        f"tái sử dụng {int(counts.get('reused', 0))} phiên bản đã có. "
    )
