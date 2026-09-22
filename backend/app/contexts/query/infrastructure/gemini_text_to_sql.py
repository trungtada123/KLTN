"""Small, guarded Gemini orchestration layer for market text-to-SQL.

The model is never allowed to execute arbitrary SQL: generated statements are
validated as a single read-only SELECT and are still executed with bound
parameters by the caller.  When no key is configured this module is inert.
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

import httpx
from app.core.config import get_settings
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session


class GeminiRateLimitError(RuntimeError):
    pass


class GeminiUnavailable(RuntimeError):
    pass


@dataclass(slots=True)
class _RateState:
    minute: deque[float]
    day: deque[float]


class GeminiTextToSql:
    def __init__(self) -> None:
        self._states: dict[str, _RateState] = {}

    def enabled(self) -> bool:
        settings = get_settings()
        return bool(settings.llm_enabled and settings.gemini_api_key.strip())

    def _allow(self, user_id: str, calls: int = 3) -> None:
        settings = get_settings()
        state = self._states.setdefault(user_id, _RateState(deque(), deque()))
        now = time.monotonic()
        while state.minute and now - state.minute[0] >= 60:
            state.minute.popleft()
        while state.day and now - state.day[0] >= 86400:
            state.day.popleft()
        if calls < 1:
            raise ValueError("calls must be positive")
        # The legacy route/plan flow reserves three calls; the current Chat
        # flow passes calls=1 because routing and data selection are local.
        if len(state.minute) + calls > settings.gemini_requests_per_minute:
            raise GeminiRateLimitError("Gemini rate limit: tối đa 15 request/phút")
        if len(state.day) + calls > settings.gemini_requests_per_day:
            raise GeminiRateLimitError("Gemini rate limit: tối đa 500 request/ngày")
        state.minute.extend([now] * calls)
        state.day.extend([now] * calls)

    def reset_for_tests(self) -> None:
        """Clear in-memory counters for tests or an administrative restart."""
        self._states.clear()

    async def _generate(self, prompt: str) -> str:
        settings = get_settings()
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{settings.gemini_model}:generateContent"
        )
        body = {"contents": [{"parts": [{"text": prompt}]}]}
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=25) as client:
                    response = await client.post(
                        url, params={"key": settings.gemini_api_key}, json=body
                    )
                    if response.status_code == 429:
                        raise GeminiRateLimitError("Gemini đã hết hạn mức tạm thời")
                    if response.status_code >= 500 and attempt < 2:
                        await __import__("asyncio").sleep(0.5 * (2**attempt))
                        continue
                    response.raise_for_status()
                    payload: Any = response.json()
                    break
            except GeminiRateLimitError:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                if attempt < 2:
                    await __import__("asyncio").sleep(0.5 * (2**attempt))
                    continue
                raise GeminiUnavailable("Gemini provider unavailable") from exc
        else:
            raise GeminiUnavailable("Gemini provider unavailable") from last_error
        try:
            return str(payload["candidates"][0]["content"]["parts"][0]["text"]).strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise GeminiUnavailable("Gemini response không hợp lệ") from exc

    async def route(self, question: str, *, user_id: str) -> str:
        self._allow(user_id)
        return await self._generate(
            "Bạn là bộ phân loại FinAgent. Chỉ trả JSON một dòng dạng "
            '{"agent":"market","needs_sql":true}. Agent hợp lệ: market. '
            "Hiện hệ thống chỉ có dữ liệu cổ phiếu/Market, không có báo cáo tài chính. "
            f"Câu hỏi: {question}"
        )

    async def plan_sql(self, question: str) -> dict[str, str]:
        text = await self._generate(
            "Bạn là SQL planner cho FinAgent. Trả JSON một dòng gồm agent và sql. "
            "Chỉ dùng SELECT trên các bảng instruments, price_bars, quote_events, "
            "market_data_revisions, market_features; không dùng bảng khác, không "
            "subquery nguy hiểm, không semicolon. Câu hỏi: " + question
        )
        import json

        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GeminiUnavailable("Gemini SQL plan không phải JSON") from exc
        if not isinstance(value, dict) or not isinstance(value.get("sql"), str):
            raise GeminiUnavailable("Gemini SQL plan thiếu sql")
        return {"agent": str(value.get("agent", "market")), "sql": value["sql"]}

    async def answer(
        self, question: str, sql: str, rows: list[dict[str, Any]], *, user_id: str
    ) -> str:
        # route() reserves the complete per-question budget; this method is the
        # final call and is intentionally private to the query route.
        self._allow(user_id, calls=1)
        answer = await self._generate(
            "Bạn là agent market của FinAgent. Trả lời tiếng Việt ngắn gọn, "
            "dựa duy nhất trên kết quả SQL. Không bịa số liệu. Khi cần nêu thời gian, "
            "chỉ dùng ngày dd/mm/yyyy hoặc giờ Việt Nam HH:mm, không dùng UTC, ISO "
            "timestamp, giây hay hậu tố +00:00. Trình bày bằng Markdown tự nhiên, "
            "dùng bullet và in đậm các con số quan trọng. Khi viết Tăng/Giảm thì "
            "không lặp dấu + hoặc - sau từ đó; giữ nguyên giá trị và phần trăm trong kết quả. "
            f"Câu hỏi: {question}\nSQL: {sql}\nKết quả: {rows}"
        )
        # Keep the public prose natural even when the model repeats a sign
        # after an already directional word ("Giảm -0,23%").
        answer = re.sub(r"(Giảm\s+(?:\*\*)?)-", r"\1", answer, flags=re.IGNORECASE)
        answer = re.sub(r"(Tăng\s+(?:\*\*)?)\+", r"\1", answer, flags=re.IGNORECASE)
        return answer


gemini_text_to_sql = GeminiTextToSql()


def validate_readonly_select(sql: str) -> str:
    normalized = " ".join(sql.strip().split())
    lowered = normalized.lower()
    if not normalized or ";" in normalized or not lowered.startswith("select "):
        raise ValueError("Gemini chỉ được phép sinh một câu SELECT read-only")
    forbidden = (" insert ", " update ", " delete ", " drop ", " alter ", " pragma ", " attach ")
    if any(token in f" {lowered} " for token in forbidden):
        raise ValueError("SQL chứa thao tác bị cấm")
    return normalized


ALLOWED_TABLES = frozenset(
    {"instruments", "price_bars", "quote_events", "market_data_revisions", "market_features"}
)


def execute_readonly_sql(
    session: Session, sql: str, *, max_rows: int = 100
) -> list[dict[str, Any]]:
    """Execute a validated, bounded SELECT using the caller's DB session."""
    statement = validate_readonly_select(sql)
    lowered = statement.lower()
    referenced = set(
        re.findall(r"\b(?:from|join)\s+([a-z_][a-z0-9_]*)", lowered, flags=re.IGNORECASE)
    )
    if not referenced or not referenced.issubset(ALLOWED_TABLES):
        raise ValueError("SQL chỉ được truy vấn bảng Market đã công bố")
    if max_rows < 1 or max_rows > 1000:
        raise ValueError("max_rows must be between 1 and 1000")
    if " limit " not in f" {lowered} ":
        statement = f"{statement} LIMIT {max_rows}"
    result = session.execute(sql_text(statement))
    columns = list(result.keys())
    return [dict(zip(columns, row, strict=False)) for row in result.fetchmany(max_rows)]
