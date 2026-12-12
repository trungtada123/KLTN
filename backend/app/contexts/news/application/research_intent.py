"""Bounded retrieval intent; the original user question remains the editor input."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.contexts.news.application.event_scope import (
    asks_dividend_revision,
    has_only_dividend_fiscal_year,
    named_news_scope,
)


def _fold(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(c) != "Mn"
    ).replace("đ", "d")


def needs_supporting_passages(question: str) -> bool:
    return bool(re.search(
        r"\b(?:vi sao|tai sao|ly do|nguyen nhan|nhu the nao|ra sao|theo huong nao|"
        r"phan biet|da thuc hien|why|how (?!many|much))\b",
        _fold(question),
    ))


@dataclass(frozen=True)
class NewsResearchIntent:
    mode: str
    compare_previous: bool = False
    include_impact: bool = False


def query_news_intent(query) -> NewsResearchIntent:
    """Choose retrieval intent without mistaking an event's fiscal year for article recency."""
    operation = query.request_operation
    intent = (
        news_research_intent(query.question)
        if operation is None
        else NewsResearchIntent(
            "evolution"
            if operation in {"evolution", "compare_previous_read"}
            else "impact"
            if operation == "impact"
            else "latest",
            operation == "compare_previous_read" or query.compare_previous,
            operation == "impact",
        )
    )
    if intent.mode != "latest" or len(query.tickers) != 1 or query.compare_previous:
        return intent
    scope = named_news_scope(query.question)
    # An archived dividend program needs the linked notices for that program
    # even if the user asks only for one milestone, such as the payment date.
    if scope and scope.fiscal_year and has_only_dividend_fiscal_year(query.question, scope.fiscal_year):
        return NewsResearchIntent("evolution")
    return intent


_PREVIOUS = re.compile(
    r"\b(?:so voi lan (?:(?:minh|toi|tui) )?(?:doc |xem |hoi )?truoc|"
    r"ke tu lan (?:(?:minh|toi|tui) )?(?:doc |xem |hoi )?truoc|"
    r"tu lan (?:(?:minh|toi|tui) )?(?:doc |xem |hoi )?truoc|"
    r"since (?:my |our |the )?last (?:visit|read|update)|"
    r"compared (?:with|to) (?:my |our |the )?last (?:visit|read|update))\b"
)
_EVOLUTION = re.compile(
    r"\b(?:dien bien|tien trien|tien do|dong thoi gian|timeline|evolution|"
    r"co gi thay doi|thay doi (?:gi|ra sao|the nao)|da thay doi|(?:doi|doi lai|lui) lich|"
    r"tu (?:luc |khi )?(?:cong bo|dang ky)|thuc hien (?:chua|den dau)|"
    r"ket qua (?:thuc hien|giao dich)|con duoc trien khai|"
    r"sau (?:do|khi cong bo)|ke hoach.*(?:da |co ).*(?:chua|khong)|"
    r"(?:du an|chuong trinh|su kien|hop dong|dot giao dich).*"
    r"(?:da|thuc te|trien khai|thay doi|cung mot|giai doan)|"
    r"thuc te (?:mua|ban|thuc hien).*den dau|"
    r"(?:cung mot (?:viec|su kien)|cac giai doan|cac moc)|"
    r"(?:tin|bao cao|cong bo).*(?:xac nhan chua|cuoi cung)|"
    r"(?:hop dong|du an).*(?:cuoi cung|nguon nao xac nhan)|"
    r"what changed|what happened since|progress|status update)\b"
)
_IMPACT = re.compile(
    r"\b(?:anh huong|tac dong|ham y|y nghia|vi sao dang chu y|"
    r"can theo doi|nen theo doi|dieu can theo doi|impact|implications?|"
    r"what to watch|why (?:it |this )?matters|"
    r"(?:hop dong|du an|tin).*(?:giup|lam).*loi nhuan|can kiem tiep)\b"
)


def news_research_intent(question: str) -> NewsResearchIntent:
    folded = _fold(question)
    previous = bool(_PREVIOUS.search(folded))
    impact = bool(_IMPACT.search(folded))
    evolution = previous or bool(_EVOLUTION.search(folded)) or asks_dividend_revision(question)
    if re.search(r"\b(?:dien bien gia|lich su gia|price history)\b", folded) and not re.search(
        r"\b(?:tin|su kien|ke hoach|hop dong|news|event)\b",
        folded,
    ):
        evolution = False
    return NewsResearchIntent(
        "evolution" if evolution else "impact" if impact else "latest", previous, impact
    )


def news_research_search_text(question: str) -> str:
    """Remove task phrasing, never specific entities, values, dates or event anchors."""
    text = _fold(question)
    text = _PREVIOUS.sub(" ", text)
    text = re.sub(r"\b(?:(?:roi|sau do|va)\s+)?(?:tom tat|tong hop|tom luoc)\b", " ", text)
    text = re.sub(r"^\s*(?:ban(?: oi)?[, :]*)?\s*(?:diem nhanh|diem qua|tom luoc)\b", " ", text)
    text = re.sub(
        r"\b(?:diem nhanh|diem qua|tom luoc|tom tat|tong hop|nhin lai|"
        r"dung ke lap (?:mot chuyen|cung su kien)|khong ke lap|"
        r"co gi thay doi|thay doi gi|thay doi ra sao|thay doi the nao|"
        r"da thuc hien chua|thuc hien den dau|ket qua ra sao|"
        r"can theo doi gi(?: tiep)?|vi sao dang chu y)\b",
        " ",
        text,
    )
    intent = news_research_intent(question)
    if intent.mode == "evolution":
        text = re.sub(
            r"\b(?:dien bien|tien trien|tien do|dong thoi gian|timeline|"
            r"evolution|progress|status update)\b",
            " ",
            text,
        )
        text = re.sub(
            r"\b(?:tu (?:luc |khi )?(?:cong bo|dang ky) den (?:ket qua|hien tai)|"
            r"tu dau den nay)\b",
            " ",
            text,
        )
        text = re.sub(
            r"\b(?:den (?:nay|gio)|co gi moi hon khong|"
            r"co phai cung mot viec dang chuyen giai doan khong|"
            r"roi thuc te (?:mua|ban) duoc den dau|"
            r"da trien khai chua|co nguon nao xac nhan chua)\b",
            " ",
            text,
        )
    if intent.include_impact:
        # These are instructions to explain the evidence, not words an article
        # must contain. The substantive requested mechanism remains untouched.
        text = re.sub(
            r"\b(?:anh huong (?:gi|the nao|ra sao)|tac dong (?:gi|the nao|ra sao)|"
            r"co y nghia (?:kinh doanh )?gi|ham y gi|va can theo doi gi|"
            r"can theo doi (?:them )?(?:dieu )?gi|what to watch|"
            r"why (?:it |this )?matters)\b",
            " ",
            text,
        )
    return text
