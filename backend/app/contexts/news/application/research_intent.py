"""Bounded retrieval intent; the original user question remains the editor input."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


def _fold(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(c) != "Mn"
    ).replace("đ", "d")


@dataclass(frozen=True)
class NewsResearchIntent:
    mode: str
    compare_previous: bool = False
    include_impact: bool = False


def query_news_intent(query) -> NewsResearchIntent:
    """Honor a validated task; parse prose only for the unchanged legacy path."""
    operation = getattr(query, "request_operation", None)
    if operation is None:
        return news_research_intent(query.question)
    return NewsResearchIntent(
        "evolution"
        if operation in {"evolution", "compare_previous_read"}
        else "impact"
        if operation == "impact"
        else "latest",
        operation == "compare_previous_read" or query.compare_previous,
        operation == "impact",
    )


_PREVIOUS = re.compile(
    r"\b(?:so voi lan (?:(?:minh|toi|tui) )?(?:doc |xem |hoi )?truoc|"
    r"ke tu lan (?:(?:minh|toi|tui) )?(?:doc |xem |hoi )?truoc|"
    r"tu lan (?:(?:minh|toi|tui) )?(?:doc |xem |hoi )?truoc|"
    r"since (?:my |our |the )?last (?:visit|read|update)|"
    r"compared (?:with|to) (?:my |our |the )?last (?:visit|read|update))\b"
)
_EVOLUTION = re.compile(
    r"\b(?:dien bien|tien trien|tien do|dong thoi gian|timeline|evolution|"
    r"co gi thay doi|thay doi (?:gi|ra sao|the nao)|da thay doi|"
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
    evolution = previous or bool(_EVOLUTION.search(folded))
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
