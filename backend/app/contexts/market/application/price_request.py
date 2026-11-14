"""Small, deterministic price-request cues shared by the market entry points.

This module only interprets the user's words. It does not choose a ticker,
rewrite a question, resolve relative dates, read a clock, or select market data.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Literal

_DATE_TOKEN = re.compile(
    r"(?<!\d)(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{4})(?!\d)"
)
_CLOCK_TOKEN = re.compile(r"\b(?:[01]?\d|2[0-3])(?::|h)(?:[0-5]\d)\b")


def fold_price_text(question: str) -> str:
    """Fold Vietnamese spelling while preserving words, digits and punctuation."""
    decomposed = unicodedata.normalize("NFD", question.casefold())
    folded = "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
    return " ".join(folded.replace("đ", "d").split())


@dataclass(frozen=True, slots=True)
class PriceRequest:
    mode: Literal["latest", "close", "historical"]
    requested_date: date | None
    date_tokens: tuple[str, ...]
    invalid_date: bool
    is_date_range: bool
    wants_today: bool
    wants_intraday: bool
    explicit_close: bool
    force_refresh: bool
    requires_history: bool
    is_price_request: bool


def _parse_date(token: str) -> date | None:
    try:
        if "/" in token:
            day, month, year = (int(part) for part in token.split("/"))
        else:
            year, month, day = (int(part) for part in token.split("-"))
        return date(year, month, day)
    except ValueError:
        return None


def parse_price_request(question: str) -> PriceRequest:
    """Return bounded price/time cues without inventing a date or data value.

    A single explicit date is retained even when it is in the future; the
    caller owns clock/timezone and availability checks. Invalid dates are
    flagged. Ranges retain all raw tokens and never become an exact-date lookup.
    """
    folded = fold_price_text(question)
    date_matches = tuple(_DATE_TOKEN.finditer(question))
    date_tokens = tuple(match.group() for match in date_matches)
    parsed_dates = tuple(_parse_date(token) for token in date_tokens)
    invalid_date = any(value is None for value in parsed_dates)
    before_date = fold_price_text(question[: date_matches[0].start()]) if date_matches else ""
    after_date = fold_price_text(question[date_matches[0].end() :]) if date_matches else ""
    is_date_range = len(date_tokens) > 1 or (
        bool(date_tokens)
        and (
            re.search(
                r"\b(?:tu|ke tu|from|since|before|after|truoc|sau|den|toi|between)"
                r"\s+(?:ngay\s*)?$",
                before_date + " ",
            )
            is not None
            or re.match(r"^(?:den|toi|to|until|through)\b", after_date) is not None
        )
    )
    requested_date = parsed_dates[0] if len(date_tokens) == 1 and not is_date_range else None
    explicit_close = re.search(r"\b(?:dong cua|close|closing)\b", folded) is not None
    wants_today = re.search(r"\b(?:hom nay|today)\b", folded) is not None
    wants_intraday = (
        re.search(
            r"\b(?:intraday|intra day|real[ -]?time|tuc thoi|trong phien|khop(?: lenh)?|"
            r"hien tai|bay gio|luc nay|right now|now|current(?:ly)?)\b",
            folded,
        )
        is not None
        or _CLOCK_TOKEN.search(folded) is not None
    )
    force_refresh = re.search(
        r"\b(?:refresh|reload|lam moi|cap nhat(?: lai)?|lay lai|tra lai|kiem tra lai|"
        r"lay (?:gia )?moi nhat)\b",
        folded,
    ) is not None
    requires_history = (
        is_date_range
        or re.search(
            r"\b(?:lich su|history|historical|phan tich ky thuat|technical|"
            r"rsi\d*|macd|sma\s*\d*|ma\s*(?:20|50|100|200)|"
            r"bien dong|loi suat|returns?|ohlc|bieu do|chart|"
            r"tu dau (?:tuan|thang|nam)|month to date|year to date|"
            r"tuan|thang|nam|weeks?|months?|years?|"
            r"\d+\s*(?:ngay|days?|phien|sessions?))\b",
            folded,
        )
        is not None
    )
    is_price_request = re.search(
        r"\b(?:gia|price|quote|close|closing|dong cua|khop(?: lenh)?)\b", folded
    ) is not None
    mode: Literal["latest", "close", "historical"] = (
        "historical"
        if len(date_tokens) == 1 and not is_date_range
        else "close"
        if explicit_close
        else "latest"
    )
    return PriceRequest(
        mode=mode,
        requested_date=requested_date,
        date_tokens=date_tokens,
        invalid_date=invalid_date,
        is_date_range=is_date_range,
        wants_today=wants_today,
        wants_intraday=wants_intraday,
        explicit_close=explicit_close,
        force_refresh=force_refresh,
        requires_history=requires_history,
        is_price_request=is_price_request,
    )
