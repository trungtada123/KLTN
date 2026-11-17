"""Plain-text Telegram rendering for synthesized query responses."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from ipaddress import ip_address
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .icons import icon_label

_TELEGRAM_TEXT_LIMIT = 4096
_VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_TRACE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_VERIFICATION_LABELS = {
    "confirmed": "Được nguồn chính thức xác nhận",
    "supported": "Có bằng chứng hỗ trợ",
    "reported": "Theo nguồn đưa tin",
    "disputed": "Nguồn có mâu thuẫn",
    "insufficient": "Chưa đủ bằng chứng",
    "insufficient_evidence": "Chưa đủ bằng chứng",
    "hypothesis": "Giả thuyết có điều kiện",
    "unverified": "Chưa đối chiếu",
}
_STATUS_LABELS = {
    "success": ("status_success", "Đã hoàn tất"),
    "partial": ("status_partial", "Kết quả một phần"),
    "insufficient_evidence": ("status_partial", "Chưa đủ bằng chứng"),
    "error": ("status_error", "Chưa xử lý được"),
}
_WARNING_LABELS = {
    "cached_quote_only": "Báo giá SSI đã lưu; lệnh này không gọi lại nhà cung cấp.",
    "quote_may_be_stale": "Báo giá có thể cũ. Kiểm tra thời điểm sự kiện và ghi nhận.",
    "no_citable_news_evidence": "Chưa có tin phù hợp với nguồn và thời điểm để dẫn chứng.",
    "news_discovery_unavailable": (
        "Tạm chưa cập nhật được tin mới; kết quả chỉ dùng bằng chứng đã lưu."
    ),
    "news_final_synthesis_unavailable": (
        "LLM tổng hợp không khả dụng; kết quả chỉ dùng bằng chứng đã chọn."
    ),
    "news_final_synthesis_rejected": (
        "Phần tổng hợp cuối chưa vượt qua kiểm tra; hãy đối chiếu từng nhận định."
    ),
    "news_final_synthesis_rules": "Câu trả lời dùng phần tổng hợp dự phòng theo quy tắc.",
    "news_source_conflict_detected": "Một số nguồn có thông tin mâu thuẫn.",
    "news_answer_coverage_incomplete": "Nguồn đã kiểm mới xác nhận được một phần câu hỏi.",
    "RSS discovery failed for Vietstock.": "Chưa tải được tin từ RSS Vietstock trong lượt này.",
    "SearxNG discovery failed for publishers.": "Bộ tìm kiếm chưa tìm thêm được bài từ các báo.",
    "SearxNG discovery failed for official sources.": "Bộ tìm kiếm chưa đọc được nguồn công bố.",
    "independent_sources_conflict_on_linked_event": "Các nguồn mâu thuẫn về cùng sự kiện.",
    "publication_time_unknown_excluded": "Đã loại bài chưa xác minh được ngày công bố.",
    "news_window_expanded_to_30_days": (
        "Đã mở rộng khoảng tin được tìm từ 7 lên 30 ngày vì ít kết quả phù hợp."
    ),
    "trace_persistence_unavailable": "Phiên bằng chứng chưa được lưu để mở lại sau này.",
    "history_trace_unavailable": (
        "Phiên bằng chứng chưa được gắn với lịch sử hội thoại."
    ),
    "history_persistence_unavailable": (
        "Không lưu được lượt này vào lịch sử; câu hỏi sau có thể thiếu ngữ cảnh."
    ),
    "market_and_news_have_separate_provenance": "Dữ liệu thị trường và tin tức có nguồn riêng.",
    "fundamental_data_not_in_securities_summary": (
        "Nguồn giá hiện có không bao gồm dữ liệu fundamentals cần thiết."
    ),
    "live_data_unavailable": "Chưa đọc được dữ liệu thị trường trực tiếp.",
    "ticker_required_for_live_market_query": "Cần nêu rõ mã cổ phiếu để tra cứu ở chế độ hiện tại.",
    "insufficient_price_history_for_indicators": "Chưa có đủ lịch sử giá để tính các chỉ báo.",
    "indicators_calculated_from_ssi_daily_closes": (
        "Chỉ báo được tính từ giá đóng cửa ngày trong nguồn được ghi ở nhận định."
    ),
}

_NEWS_PROCESSING_WARNINGS = frozenset({
    "news_final_synthesis_rules",
    "news_final_synthesis_llm",
    "news_final_synthesis_unavailable",
    "news_final_synthesis_rejected",
    "news_synthesis_budget",
    "news_synthesis_cache_hit",
    "news_synthesis_cache_unavailable",
    "news_semantic_model_unavailable_using_bm25",
    "news_llm_ranking_unavailable_using_saved_evidence",
})
_NEWS_COLLECTION_WARNING_PREFIXES = (
    "RSS discovery failed for ",
    "SearxNG discovery failed for ",
    "SearxNG discovery incomplete for ",
    "Archive discovery failed for ",
    "Article retrieval failed for ",
    "Original-article backfill failed for ",
    "News collection stopped:",
    "News collection reached ",
    "Approved URL collection stopped:",
)
_NEWS_COLLECTION_WARNINGS = frozenset({
    "SearxNG discovery provider failed.",
    "Some article downloads exceeded the remaining collection time.",
    "Some approved URLs exceeded the collection time budget.",
    "Some approved original-article references exceeded the time budget.",
    "Focused news search retry exceeded its time budget.",
    "Focused news search retry provider failed.",
})
_NEWS_SELECTION_WARNINGS = frozenset({
    "publication_time_unknown_excluded", "news_window_expanded_to_30_days",
})


@dataclass(frozen=True, slots=True)
class TelegramTextPart:
    """A text chunk and entities whose offsets are relative to that chunk."""

    text: str
    entities: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class RenderedAnswer:
    """Telegram-ready text parts plus a safe inline keyboard, when available."""

    parts: list[str]
    reply_markup: dict[str, Any] | None
    evidence_url: str | None
    omitted_supplementary_details: bool = False

    @property
    def buttons(self) -> dict[str, Any] | None:
        """Alias useful to adapters that name inline keyboards as buttons."""
        return self.reply_markup


def _utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _grapheme_ends(text: str) -> list[int]:
    """Return code-point boundaries that do not split common Unicode graphemes."""
    if not text:
        return []
    ends: list[int] = []
    regional_run = 0
    for index, character in enumerate(text):
        code = ord(character)
        previous = text[index - 1] if index else ""
        previous_code = ord(previous) if previous else 0
        is_extend = (
            unicodedata.combining(character) != 0
            or unicodedata.category(character) in {"Mc", "Me"}
            or 0xFE00 <= code <= 0xFE0F
            or 0xE0100 <= code <= 0xE01EF
            or 0x1F3FB <= code <= 0x1F3FF
            or 0xE0020 <= code <= 0xE007F
        )
        is_regional = 0x1F1E6 <= code <= 0x1F1FF
        joins_previous = (
            index == 0
            or is_extend
            or character == "\u200d"
            or previous == "\u200d"
            or (is_regional and 0x1F1E6 <= previous_code <= 0x1F1FF and regional_run % 2 == 1)
        )
        if index and not joins_previous:
            ends.append(index)
        if is_regional:
            regional_run += 1
        else:
            regional_run = 0
    ends.append(len(text))
    return ends


def _chunk_ranges(text: str, limit: int) -> list[tuple[int, int]]:
    if limit < 1:
        raise ValueError("Telegram text limit must be positive")
    if not text:
        return [(0, 0)]

    ends = _grapheme_ends(text)
    units_at: dict[int, int] = {0: 0}
    previous_end = 0
    units = 0
    for end in ends:
        units += _utf16_length(text[previous_end:end])
        units_at[end] = units
        previous_end = end

    chunks: list[tuple[int, int]] = []
    start = 0
    end_cursor = 0
    while start < len(text):
        while end_cursor < len(ends) and ends[end_cursor] <= start:
            end_cursor += 1
        scan = end_cursor
        while scan < len(ends) and units_at[ends[scan]] - units_at[start] <= limit:
            scan += 1
        if scan == end_cursor:
            raise ValueError("A Unicode grapheme is longer than the Telegram message limit")
        end = ends[scan - 1]

        if end < len(text):
            candidates = [boundary for boundary in ends[end_cursor:scan] if boundary > start]
            soft = [
                boundary
                for boundary in candidates
                if text[boundary - 1 : boundary] in {"\n", " ", "\t"}
                and units_at[boundary] - units_at[start] >= int(limit * 0.65)
            ]
            if soft:
                newline = [boundary for boundary in soft if text[boundary - 1] == "\n"]
                end = (newline or soft)[-1]

        chunks.append((start, end))
        start = end
        while end_cursor < len(ends) and ends[end_cursor] <= end:
            end_cursor += 1
    return chunks


def split_telegram_text(text: str, *, limit: int = _TELEGRAM_TEXT_LIMIT) -> list[str]:
    """Split plain text by Telegram's UTF-16 code-unit limit without data loss."""
    return [text[start:end] for start, end in _chunk_ranges(text, limit)]


def _utf16_offsets(text: str) -> dict[int, int]:
    offsets = {0: 0}
    units = 0
    for index, character in enumerate(text, 1):
        units += _utf16_length(character)
        offsets[units] = index
    return offsets


def _utf16_prefixes(text: str) -> list[int]:
    offsets = [0]
    units = 0
    for character in text:
        units += _utf16_length(character)
        offsets.append(units)
    return offsets


def split_telegram_message(
    text: str,
    entities: Sequence[Mapping[str, Any]] = (),
    *,
    limit: int = _TELEGRAM_TEXT_LIMIT,
) -> list[TelegramTextPart]:
    """Split text and rebase Bot API entities, whose offsets use UTF-16 units.

    Entities crossing a message boundary are represented by a valid segment in
    each part. Invalid offsets are rejected before they can reach Telegram.
    The standard formatter uses plain text and therefore sends no entities.
    """
    ranges = _chunk_ranges(text, limit)
    offset_to_index = _utf16_offsets(text)
    index_to_offset = _utf16_prefixes(text)
    normalized: list[tuple[int, int, dict[str, Any]]] = []
    allowed_entity_fields = {"type", "url", "language", "custom_emoji_id"}
    for entity in entities:
        try:
            start_u16 = int(entity["offset"])
            length_u16 = int(entity["length"])
            end_u16 = start_u16 + length_u16
            start = offset_to_index[start_u16]
            end = offset_to_index[end_u16]
            kind = str(entity["type"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid Telegram entity bounds or type") from exc
        if start_u16 < 0 or length_u16 <= 0 or end > len(text):
            raise ValueError("Invalid Telegram entity bounds")
        safe_entity = {key: entity[key] for key in allowed_entity_fields if key in entity}
        safe_entity["type"] = kind
        if "url" in safe_entity and not safe_http_url(safe_entity["url"]):
            raise ValueError("Unsafe Telegram text-link entity URL")
        normalized.append((start, end, safe_entity))

    parts: list[TelegramTextPart] = []
    for chunk_start, chunk_end in ranges:
        chunk_entities: list[dict[str, Any]] = []
        for entity_start, entity_end, entity in normalized:
            overlap_start = max(entity_start, chunk_start)
            overlap_end = min(entity_end, chunk_end)
            if overlap_start >= overlap_end:
                continue
            copied = dict(entity)
            copied["offset"] = index_to_offset[overlap_start] - index_to_offset[chunk_start]
            copied["length"] = index_to_offset[overlap_end] - index_to_offset[overlap_start]
            # Guard against accidental non-UTF16 offsets after future edits.
            if copied["offset"] + copied["length"] > (
                index_to_offset[chunk_end] - index_to_offset[chunk_start]
            ):
                raise ValueError("Rebased Telegram entity falls outside its message part")
            chunk_entities.append(copied)
        parts.append(TelegramTextPart(text[chunk_start:chunk_end], tuple(chunk_entities)))
    return parts


def safe_http_url(value: object) -> str | None:
    """Normalize a link only when it is absolute HTTP(S) and has no credentials."""
    if not isinstance(value, str) or not value or any(ord(char) < 0x20 for char in value):
        return None
    try:
        parsed = urlsplit(value.strip())
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port == 0
        ):
            return None
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        if ":" in host:
            host = f"[{host}]"
        netloc = f"{host}:{parsed.port}" if parsed.port else host
        return urlunsplit(
            (parsed.scheme.lower(), netloc, parsed.path, parsed.query, parsed.fragment)
        )
    except (UnicodeError, ValueError):
        return None


def safe_web_base_url(value: object) -> str | None:
    """Validate the configured Astro Fi base URL before building web buttons."""
    normalized = safe_http_url(value)
    if not normalized:
        return None
    parsed = urlsplit(normalized)
    if parsed.query or parsed.fragment:
        return None
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        return None
    return normalized.rstrip("/")


_PRIVATE_QUERY_KEYS = {
    "accesskey",
    "accesstoken",
    "access_token",
    "apikey",
    "auth",
    "authorization",
    "code",
    "cookie",
    "otp",
    "password",
    "refresh_token",
    "refreshkey",
    "secret",
    "session",
    "sessionid",
    "sig",
    "signature",
    "token",
}


def safe_public_source_url(value: object) -> str | None:
    """Keep only HTTPS links that do not point at local hosts or carry secrets."""
    normalized = safe_http_url(value)
    if not normalized:
        return None
    try:
        parsed = urlsplit(normalized)
        host = (parsed.hostname or "").rstrip(".").lower()
        if parsed.scheme != "https" or not host or parsed.port not in (None, 443):
            return None
        if host.endswith((".localhost", ".local", ".internal", ".test")) or "." not in host:
            return None
        try:
            if not ip_address(host).is_global:
                return None
        except ValueError:
            pass
        for key, _value in parse_qsl(parsed.query, keep_blank_values=True):
            folded_key = re.sub(r"[^a-z0-9_]", "", key.casefold())
            if folded_key in _PRIVATE_QUERY_KEYS:
                return None
        # Fragments are not needed for evidence lookup and may contain private
        # client-side state. Drop them when preparing a shareable source link.
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
    except (ValueError, UnicodeError):
        return None


def _evidence_url(trace_id: object, web_base_url: object) -> str | None:
    if not isinstance(trace_id, str) or not _TRACE_ID.fullmatch(trace_id):
        return None
    base = safe_public_source_url(safe_web_base_url(web_base_url))
    if not base:
        return None
    return f"{base}/evidence/{quote(trace_id, safe='')}"


def _keyboard(trace_id: object, web_base_url: object) -> dict[str, Any] | None:
    base = safe_public_source_url(safe_web_base_url(web_base_url))
    evidence = _evidence_url(trace_id, base) if base else None
    rows: list[list[dict[str, str]]] = []
    if evidence:
        rows.append([{"text": icon_label("source", "Mở bằng chứng"), "url": evidence}])
    rows.append([{"text": icon_label("brand", "Menu"), "callback_data": "astro:menu"}])
    return {"inline_keyboard": rows}


def _safe_markdown(value: str) -> str:
    """Convert common backend Markdown to readable, safe Telegram plain text."""
    value = re.sub(r"```[^\n]*\n?", "", value)
    value = value.replace("```", "")

    def replace_link(match: re.Match[str]) -> str:
        label = match.group(1).strip()
        url = safe_public_source_url(match.group(2).strip().strip("<>"))
        return f"{label} — {url}" if url else label

    value = re.sub(r"\[([^\]\n]+)\]\(\s*(<?[^)\s>]+>?)\s*\)", replace_link, value)

    def replace_bare_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        suffix = ""
        while raw and raw[-1] in ".,;:!?":
            suffix = raw[-1] + suffix
            raw = raw[:-1]
        return (safe_public_source_url(raw) or "[liên kết ẩn]") + suffix

    value = re.sub(r"https?://[^\s<>]+", replace_bare_url, value)
    value = re.sub(r"(?m)^#{1,6}\s*", "", value)
    value = re.sub(
        r"\*\*(.*?)\*\*|__(.*?)__", lambda m: m.group(1) or m.group(2), value, flags=re.DOTALL
    )
    value = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", value)
    value = re.sub(r"(?<!_)_([^_\n]+)_(?!_)", r"\1", value)
    value = re.sub(r"`([^`\n]+)`", r"\1", value)
    value = re.sub(r"(?m)^\s*[-*]\s+", "• ", value)
    value = "".join(char for char in value if char in "\n\t" or unicodedata.category(char) != "Cc")
    return value.strip()


def source_date_label(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(_VN_TZ)
            return parsed.strftime("%d/%m/%Y %H:%M")
        if "T" in raw or " " in raw:
            return parsed.strftime("%d/%m/%Y %H:%M")
        return parsed.strftime("%d/%m/%Y")
    except (ValueError, OverflowError, OSError):
        return raw[:80]


def _status_line(status: object) -> str:
    normalized = str(status or "").strip().lower()
    default_label = "Kết quả cần đối chiếu" if normalized else "Chưa rõ trạng thái"
    kind, label = _STATUS_LABELS.get(normalized, ("info", default_label))
    return icon_label(kind, f"Trạng thái: {label}")


def _warning_label(warning: object) -> str:
    normalized = str(warning or "").strip()
    return _WARNING_LABELS.get(
        normalized,
        "Một nguồn hoặc bước xử lý còn hạn chế; hãy mở phần bằng chứng để đối chiếu.",
    )


def _usable_news_evidence(payload: Mapping[str, Any]) -> bool:
    """Do not mistake a successful market section for a usable news answer."""
    raw_claims = payload.get("claims")
    claims = list(raw_claims) if isinstance(raw_claims, list) else []
    raw_sections = payload.get("sections")
    for section in raw_sections if isinstance(raw_sections, list) else []:
        if isinstance(section, Mapping) and section.get("service") == "news":
            section_claims = section.get("claims")
            if isinstance(section_claims, list):
                claims.extend(section_claims)
    for claim in claims:
        if not isinstance(claim, Mapping):
            continue
        kind = str(claim.get("claim_type") or "")
        if kind not in {
            "fact", "news_fact", "news_event", "forecast", "interpretation", "hypothesis",
        }:
            continue
        raw_evidence = claim.get("evidence")
        evidence = raw_evidence if isinstance(raw_evidence, list) else []
        if safe_public_source_url(claim.get("source_url")) or any(
            isinstance(item, Mapping)
            and (item.get("quote") or safe_public_source_url(
                item.get("url") or item.get("source_url") or item.get("canonical_url")
            ))
            for item in evidence
        ):
            return True
    return False


def _source_update_notice(answer: str) -> str | None:
    # Source scope is curated by the news application from the original
    # question. Preserve it when a long answer is shortened for Telegram.
    for line in answer.splitlines():
        text = line.strip()
        if text.startswith((
            "Chưa cập nhật được tin", "Chưa kiểm tra đầy đủ tin", "Một số nguồn chưa đọc được",
        )):
            return text
    return None


def _warning_labels(
    warnings: object, *, payload: Mapping[str, Any] | None = None, answer: str = "",
) -> list[str]:
    if not isinstance(warnings, list):
        return []
    # The response/trace retains processing diagnostics. The message surfaces
    # limits on the evidence or result, rather than which internal route ran.
    usable_news = _usable_news_evidence(payload or {})
    source_notice = _source_update_notice(answer)
    visible = []
    missing_collection = False
    for value in warnings:
        item = str(value or "")
        if (not item or item in _NEWS_PROCESSING_WARNINGS
                or item.startswith("news_synthesis_rejected_")):
            continue
        if item in _NEWS_COLLECTION_WARNINGS or item.startswith(_NEWS_COLLECTION_WARNING_PREFIXES):
            missing_collection = True
            continue
        if item in _NEWS_SELECTION_WARNINGS and usable_news:
            continue
        if item == "news_discovery_unavailable" and (usable_news or source_notice):
            continue
        visible.append(_warning_label(item))
    if (missing_collection and not usable_news and not source_notice
            and "news_discovery_unavailable" not in warnings):
        visible.append("Chưa đọc được một số nguồn cập nhật trong lượt này.")
    return list(dict.fromkeys(visible))


def _scalar(value: object) -> str:
    if isinstance(value, dict):
        preferred = (
            "close",
            "start_close",
            "latest_close",
            "change_pct",
            "date",
            "trading_date",
            "as_of",
            "from",
            "to",
            "bars",
            "row_count",
        )
        details = [f"{key}={value[key]}" for key in preferred if value.get(key) is not None]
        return ", ".join(details) if details else "dữ liệu chi tiết"
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, bool):
        return "Có" if value else "Không"
    return ""


def _claim_lines(
    claims: object, *, inline_news_urls: frozenset[str] = frozenset(), answer: str = "",
) -> list[str]:
    if not isinstance(claims, list):
        return []
    lines: list[str] = [icon_label("source", "Bằng chứng và nguồn:")]
    seen_evidence: set[tuple[str, str, str, str]] = set()
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        claim_type = str(claim.get("claim_type") or "")
        statement = str(claim.get("statement") or "").strip()
        ticker = str(claim.get("ticker") or "").strip()
        metric = str(claim.get("metric") or "").strip()
        value = _scalar(claim.get("value"))
        if statement:
            description = _safe_markdown(statement)
        else:
            label = " — ".join(item for item in (ticker, metric) if item)
            description = f"{label}: {value}" if label and value else label or value
        support = str(claim.get("support_status") or claim.get("status") or "").lower()
        claim_source_url = safe_public_source_url(claim.get("source_url"))
        raw_evidence = claim.get("evidence")
        evidence = (
            [item for item in raw_evidence if isinstance(item, Mapping)]
            if isinstance(raw_evidence, list) else []
        )
        cited_urls = {
            url for item in evidence
            if (url := safe_public_source_url(
                item.get("url") or item.get("source_url") or item.get("canonical_url")
            ))
        }
        if claim_source_url:
            cited_urls.add(claim_source_url)
        # Keep the news answer and its inline citations as the main text. An
        # already linked fact only needs the remaining source metadata here.
        inline_fact = (
            claim_type in {"fact", "news_fact"}
            and support in {"confirmed", "supported", "reported"}
            and bool(cited_urls) and cited_urls <= inline_news_urls
            and bool(description) and " ".join(description.split()) in " ".join(answer.split())
        )
        if description and not inline_fact:
            lines.append(f"• {description}")
        if not inline_fact and (support or claim_type in {"impact_hypothesis", "hypothesis"}):
            if claim_type in {"impact_hypothesis", "hypothesis"}:
                label = _VERIFICATION_LABELS["hypothesis"]
            else:
                label = _VERIFICATION_LABELS.get(support, "Chưa ghi mức xác minh")
            lines.append(f"  Đối chiếu: {label}")

        claim_source = str(claim.get("source") or "").strip()
        claim_published = source_date_label(claim.get("published_at"))
        claim_available = source_date_label(claim.get("available_at"))
        claim_event = source_date_label(claim.get("event_at"))
        if claim_event:
            lines.append(f"  Thời điểm giá/sự kiện: {claim_event} (giờ Việt Nam)")
        if (not inline_fact or not evidence) and (
            claim_source or claim_source_url or claim_published or claim_available
        ):
            evidence.insert(
                0,
                {
                    "source": claim_source,
                    "url": claim_source_url,
                    "published_at": claim.get("published_at"),
                    "available_at": claim.get("available_at"),
                },
            )
        for item in evidence:
            source = str(item.get("source") or claim_source or "Nguồn chưa ghi tên").strip()
            url = safe_public_source_url(
                item.get("url") or item.get("source_url") or item.get("canonical_url")
            )
            published = source_date_label(item.get("published_at"))
            available = source_date_label(item.get("available_at"))
            if inline_fact:
                published = published or claim_published
                available = available or claim_available
            key = (source, url or "", published or "", available or "")
            if key in seen_evidence:
                continue
            seen_evidence.add(key)
            details = [source]
            if published:
                details.append(f"đăng {published}")
            if available:
                details.append(f"ghi nhận {available}")
            if url and not inline_fact:
                details.append(url)
            lines.append("  Nguồn: " + " · ".join(details))
        effective_from = source_date_label(claim.get("effective_from"))
        effective_to = source_date_label(claim.get("effective_to"))
        if effective_from or effective_to:
            period = f"Hiệu lực: {effective_from or 'chưa rõ'}"
            if effective_to:
                period += f" đến {effective_to}"
            lines.append("  " + period)
    if len(lines) == 1:
        return []
    return lines


def _supplement(payload: Mapping[str, Any], answer: str) -> str:
    lines = [_status_line(payload.get("status"))]
    as_of = source_date_label(payload.get("as_of") or payload.get("current_as_of"))
    if as_of:
        lines.append(icon_label("calendar", f"Mốc dữ liệu: {as_of}"))
    warning_lines = _warning_labels(payload.get("warnings"), payload=payload, answer=answer)
    if warning_lines:
        lines.append(icon_label("info", "Lưu ý:"))
        lines.extend(f"• {warning}" for warning in warning_lines)
    sections = payload.get("sections")
    news_only = (
        all(
            isinstance(section, Mapping) and section.get("service") == "news"
            for section in sections
        )
        if isinstance(sections, list) and sections
        else str(payload.get("dataset_snapshot_id") or "").startswith("news-")
    )
    inline_news_urls = frozenset(
        match.rstrip(".,;:!?") for match in re.findall(r"https?://[^\s<>]+", answer)
    ) if news_only else frozenset()
    claim_lines = _claim_lines(
        payload.get("claims"), inline_news_urls=inline_news_urls, answer=answer,
    )
    if claim_lines:
        lines.extend(["", *claim_lines])
    financial = _financial_lines(payload)
    if financial:
        lines.extend(["", *financial])
    else:
        financial = payload.get("financial")
        if isinstance(financial, Mapping) and isinstance(citations := financial.get("citations"), list):
            pages = sorted({
                page for citation in citations
                if isinstance(citation, Mapping) and type(page := citation.get("page")) is int
                and page > 0
            })
            if pages:
                lines.append(icon_label("source", "Nguồn BCTC · Trang " + ", ".join(map(str, pages))))
    clarification = payload.get("clarification")
    if isinstance(clarification, Mapping):
        question = clarification.get("question") or clarification.get("message")
        if isinstance(question, str) and question.strip():
            lines.extend(["", question.strip()])
    return "\n".join(lines).strip()


def _financial_lines(payload: Mapping[str, Any]) -> list[str]:
    from .financial_sources import financial_turns

    turns = financial_turns(dict(payload))
    sections = [payload, *(payload.get("sections") or [])]
    lines = []
    for turn in turns:
        proof = next((section.get("verified_numeric") for section in sections
                      if isinstance(section, Mapping)
                      and (section.get("financial") or {}).get("turn_id") == turn["turn_id"]), None)
        title = (proof or {}).get("report_title") or turn.get("report_title")
        if title:
            lines.append(_safe_markdown(str(title)))
        for citation in turn.get("citations", []):
            if not isinstance(citation, Mapping):
                continue
            page = citation.get("page")
            text = citation.get("claim_text") or citation.get("quote")
            location = f"Trang PDF {page}" if type(page) is int else "Nguồn PDF"
            if citation.get("row") is not None and citation.get("col") is not None:
                location += f" · Dòng {citation['row']} · Cột {citation['col']}"
            lines.append(location)
            if text:
                lines.append(_safe_markdown(str(text)))
        candidates = turn.get("candidate_sources") or []
        if candidates:
            lines.append("Đoạn tham khảo trong PDF · chưa xác nhận đáp án")
            for candidate in candidates[:3]:
                if not isinstance(candidate, Mapping):
                    continue
                if type(candidate.get("page")) is int:
                    lines.append(f"Trang PDF {candidate['page']}")
                if candidate.get("quote"):
                    lines.append(_safe_markdown(str(candidate["quote"])))
        fallback = turn.get("verified_numeric") or proof
        if isinstance(fallback, Mapping) and not turn.get("answer"):
            lines.append(_safe_markdown(str(fallback.get("quote") or fallback.get("value") or "")))
    return lines


def render_answer(
    payload: Mapping[str, Any],
    *,
    web_base_url: str = "",
    max_messages: int = 4,
    limit: int = _TELEGRAM_TEXT_LIMIT,
) -> RenderedAnswer:
    """Render a full synthesized answer and evidence into bounded plain text.

    Normal answers remain complete. Very long answers with an accessible trace
    show an explicit continuation link; the web evidence page keeps the full answer.
    Without that link, preserve all answer parts instead of silently dropping text.
    """
    if max_messages < 1:
        raise ValueError("max_messages must be positive")
    answer_raw = payload.get("answer")
    answer = _safe_markdown(str(answer_raw or "FinAgent chưa tạo được câu trả lời.").strip())
    supplement = _supplement(payload, answer)
    text = f"{answer}\n\n{supplement}" if supplement else answer
    split = split_telegram_text(text, limit=limit)
    trace_id = payload.get("trace_id")
    if (
        isinstance(payload.get("financial"), Mapping)
        or payload.get("owner_scoped")
        or str(trace_id).startswith("aq_")
    ):
        trace_id = None
    evidence_url = _evidence_url(trace_id, web_base_url)

    # If the complete answer plus compact metadata stays in budget, keep it as
    # a single coherent sequence. For a long answer, reserve all parts for the
    # answer and attach the full evidence route as a button.
    answer_chunks = split_telegram_text(answer, limit=limit)
    omitted = len(split) > max_messages
    if evidence_url and len(answer_chunks) >= max_messages and len(split) > max_messages:
        metadata = [_status_line(payload.get("status"))]
        metadata.extend(_warning_labels(
            payload.get("warnings"), payload=payload, answer=answer,
        )[:8])
        if source_notice := _source_update_notice(answer):
            metadata.append(source_notice)
        notice = (
            "Câu trả lời dài. Mở bản đầy đủ và toàn bộ nguồn tại liên kết bên dưới; "
            "nội dung đã được giữ trong phiên phân tích.\n\n"
            + "\n".join(metadata)
            + "\n"
            + evidence_url
        )
        parts = answer_chunks[: max_messages - 1] + split_telegram_text(notice, limit=limit)
        omitted = True
    elif len(split) <= max_messages or not evidence_url:
        parts = split
        omitted = False
    elif len(answer_chunks) < max_messages:
        # Keep the answer and as much whole-line supplementary evidence as fits.
        available = max_messages - len(answer_chunks)
        supplement_chunks = split_telegram_text(supplement, limit=limit) if supplement else []
        parts = answer_chunks + supplement_chunks[:available]
        omitted = len(supplement_chunks) > available
    else:
        parts = answer_chunks
        omitted = True

    # If metadata was omitted by the message cap, make that visible where a
    # spare part exists. It never replaces or cuts any portion of the answer.
    if omitted and evidence_url and len(parts) < max_messages:
        parts.append("Bằng chứng chi tiết xem tại nút Mở bằng chứng.")
    return RenderedAnswer(
        parts=parts,
        reply_markup=_keyboard(trace_id, web_base_url),
        evidence_url=evidence_url,
        omitted_supplementary_details=omitted,
    )


def format_query_response(payload: Mapping[str, Any]) -> str:
    """Compatibility wrapper returning the full readable response as a string."""
    return "".join(render_answer(payload, max_messages=10000).parts)
