"""One relevance contract shared by discovery, documents and source sentences."""
from __future__ import annotations

import re
import unicodedata

from app.contexts.news.application.search_focus import (
    _BOND_WITH_WARRANT_TERMS,
    _PRIVATE_EQUITY_ALIASES,
    _PRIVATE_EQUITY_OFFERING,
    _SHAREHOLDER_VOTE_TERMS,
    _VIETNAM_IPO_ALIASES,
    SearchFocus,
    fold_text,
    project_aliases,
)

_MONEY = re.compile(
    r"\b(?:usd|vnd|eur|dollars?|billion|million|trillion|ty|ti|trieu|nghin)\b|[$€£¥]",
    re.IGNORECASE,
)
_UNDISCLOSED_CATEGORY = re.compile(
    r"\b(?:khong|chua) (?:duoc )?(?:neu|cho biet|cong bo|xac dinh|tiet lo)"
    r"(?: \w+){0,4} hang muc\b|"
    r"\b(?:category|categories)(?: \w+){0,3} (?:not|never) "
    r"(?:disclosed|specified|announced|named)\b"
)
_TOPIC_CONTINUATION = re.compile(
    r"^(?:cu the |theo do )?(?:ty le thuc hien quyen|dot chao ban nay|"
    r"dot phat hanh nay|chuong trinh nay|du an nay|the offering|the project)\b"
)
_BOND_RECORD_DATE = re.compile(
    r"\b(?:chot danh sach co dong|ngay dang ky cuoi cung|record date)\b"
)
_BOND_VOTE_CONTINUATION = re.compile(r"^noi dung (?:lay y kien|lay bieu quyet)\b")
_DIVIDEND_CONTEXT = re.compile(r"\b(?:co tuc|dividends?)\b")
_EXACT_DAY = re.compile(r"\b(?:0?[1-9]|[12]\d|3[01])\s+(?:0?[1-9]|1[0-2])\b")
_PLACEMENT_LEAD_IN = (
    r"(?: da| se| vua| sap| cung| du kien| du tinh| co ke hoach| chinh thuc|"
    r" cong bo| thong qua| trien khai| viec| phuong an| ke hoach| mot dot| dot|"
    r" announces?| announced| proposed| plans? to| launched){0,8}"
)


def phrase_in(text: str, phrase: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(fold_text(phrase)) + r"(?!\w)", text))


def subject_match(focus: SearchFocus, text: str) -> bool:
    folded = fold_text(text)
    groups = (any(phrase_in(folded, alias) for alias in group) for group in focus.subject_groups)
    return not focus.subject_groups or (all(groups) if focus.event_anchors else any(groups))


def requires_private_placement_issuer(focus: SearchFocus) -> bool:
    return bool(focus.subject_groups and _PRIVATE_EQUITY_ALIASES in focus.required_topic_groups)


def private_placement_issuer_match(focus: SearchFocus, text: str) -> bool:
    """Bind a named company to the share offer itself, not to a buyer's mention."""
    value = fold_text(text)
    for offer in _PRIVATE_EQUITY_OFFERING.finditer(value):
        prefix = value[:offer.start()].rstrip()
        suffix = value[offer.end():]
        for group in focus.subject_groups:
            for alias in group:
                issuer = re.escape(fold_text(alias))
                if re.search(rf"(?<!\w){issuer}{_PLACEMENT_LEAD_IN}$", prefix) or (
                    re.match(rf" (?:cua|by) {issuer}(?!\w)(?! capital\b)", suffix)
                ):
                    return True
    return False


def event_anchors_match(focus: SearchFocus, text: str, *, excerpt: bool = False) -> bool:
    if not focus.event_anchors:
        return True
    folded = fold_text(text)
    # A quote can describe the grounded project without repeating the place
    # or partner already witnessed in the article. Generic text cannot do so.
    anchors = focus.event_anchors[:1] if excerpt else focus.event_anchors
    return all(any(phrase_in(folded, alias) for alias in project_aliases(anchor)) for anchor in anchors)


def event_match(focus: SearchFocus, text: str) -> bool:
    if not focus.event_groups:
        return True
    folded = fold_text(text)
    # Preserve Vietnamese accents for event words: "mất" (lost) and "mặt"
    # (as in cash) must not become the same event evidence after folding.
    literal = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    matches = any(
        re.search(r"(?<!\w)" + re.escape(alias.casefold()) + r"(?!\w)", literal)
        for group in focus.event_groups for alias in group
    )
    # A request about a money loss must not be answered with "reduce network
    # latency" or a generic product update. The remembered exact amount remains
    # a soft hint, never a mandatory truth or an exact-value filter.
    if focus.verification and focus.amount_literals:
        matches = matches and bool(_MONEY.search(text) or _MONEY.search(folded))
    return matches


def focus_match(focus: SearchFocus, text: str, *, event_required=True) -> bool:
    if focus.required_phrases or focus.required_topic_groups:
        folded = fold_text(text)
        if not all(phrase_in(folded, phrase) for phrase in focus.required_phrases):
            return False
        if not all(
            any(phrase_in(folded, phrase) for phrase in group)
            for group in focus.required_topic_groups
        ):
            return False
        if any("hạng mục" in group for group in focus.required_topic_groups):
            if _UNDISCLOSED_CATEGORY.search(folded):
                return False
    return (
        subject_match(focus, text)
        and event_anchors_match(focus, text)
        and (not event_required or event_match(focus, text))
    )


def focus_score(focus: SearchFocus, text: str) -> tuple[int, int, int]:
    amount_hint = any(
        number and re.search(r"(?<!\d)" + re.escape(number[0]) + r"(?!\d)", text)
        for amount in focus.amount_literals for number in [re.findall(r"\d+", amount)]
    )
    return int(subject_match(focus, text)), int(event_match(focus, text)), int(amount_hint)


def article_sentence_breaks(text: str):
    """Keep whitespace after a grouping dot inside its numeric source span."""
    for boundary in re.finditer(r"(?<=[.!?])\s+|\n+", text):
        before = boundary.start() - 2
        after = boundary.end()
        if (
            before >= 0 and after < len(text) and text[boundary.start() - 1] == "."
            and text[before].isdecimal() and text[after].isdecimal()
        ):
            continue
        yield boundary


def scoped_topic_passages(focus: SearchFocus, title: str, passages: list[str]) -> set[int]:
    """Require topic evidence in a passage, with context from a scoped headline."""
    groups = focus.required_topic_groups
    geography = next((group for group in groups if "Việt Nam" in group and "Vietnam" in group), ())
    topics = tuple(group for group in groups if group != geography)
    headline = fold_text(title)
    headline_has_topics = all(
        any(phrase_in(headline, alias) for alias in group) for group in topics
    )
    headline_scoped = subject_match(focus, title) and all(
        any(phrase_in(headline, alias) for alias in group) for group in groups
    )
    placement_issuer = requires_private_placement_issuer(focus)
    if placement_issuer:
        headline_scoped = headline_scoped and private_placement_issuer_match(focus, title)
    folded = [fold_text(passage) for passage in passages]
    direct = {
        index for index, passage in enumerate(passages)
        if focus_match(focus, passage, event_required=focus.verification)
        and (not placement_issuer or private_placement_issuer_match(focus, passage))
    }
    matching = set(direct)
    bond_vote = _BOND_WITH_WARRANT_TERMS in groups and _SHAREHOLDER_VOTE_TERMS in groups
    bond_in_title = bond_vote and subject_match(focus, title) and any(
        phrase_in(headline, term) for term in _BOND_WITH_WARRANT_TERMS
    )
    if bond_vote:
        for index, passage in enumerate(passages):
            value = folded[index]
            if not (
                subject_match(focus, passage) and _BOND_RECORD_DATE.search(value)
                and _EXACT_DAY.search(value) and not _DIVIDEND_CONTEXT.search(value)
            ):
                continue
            has_vote = any(phrase_in(value, term) for term in _SHAREHOLDER_VOTE_TERMS)
            if bond_in_title and has_vote:
                matching.add(index)
            if index + 1 < len(passages) and _BOND_VOTE_CONTINUATION.match(folded[index + 1]):
                if has_vote and any(
                    phrase_in(folded[index + 1], term) for term in _BOND_WITH_WARRANT_TERMS
                ):
                    matching.update((index, index + 1))
    for index, passage in enumerate(passages):
        if index in direct or focus.verification or not topics or not all(
            any(phrase_in(folded[index], alias) for alias in group) for group in topics
        ):
            continue
        # A neighboring mention of the statute can resolve the jurisdiction of
        # a local IPO rule. A free-floating country keyword cannot do that.
        local_ipo_context = (
            index == 0 and geography == _VIETNAM_IPO_ALIASES
            and len(folded) > 1 and headline_has_topics
            and phrase_in(folded[index], title)
            and phrase_in(folded[1], "Quốc hội")
            and phrase_in(folded[1], "Luật Chứng khoán")
        )
        lead_with_location_in_title = (
            index == 0 and geography and focus.subject_groups
            and headline_scoped and subject_match(focus, passage)
        )
        continuation = (
            headline_scoped and index - 1 in direct and _TOPIC_CONTINUATION.match(folded[index])
        )
        if lead_with_location_in_title or continuation or (
            local_ipo_context and subject_match(focus, passage)
        ):
            matching.add(index)
    return matching
