"""Identify substantive issuer mentions and distinguish career background."""

from __future__ import annotations

import re

from app.contexts.news.application.focus_matching import article_sentence_breaks
from app.contexts.news.application.planner import has_vnd_currency_mention, resolve_tickers
from app.contexts.news.application.search_focus import fold_text

_CAREER_BACKGROUND = re.compile(
    r"\b(?:(?:\d+|nhieu) nam (?:kinh nghiem |cong tac |lam viec |gan bo )?(?:tai|voi)|"
    r"(?:tung|truoc do|truoc khi gia nhap)\b[^.;:]{0,80}\b"
    r"(?:lam viec|cong tac|dam nhiem|giu chuc|giu vi tri)\b|"
    r"(?:previously|formerly) (?:worked|served|held)\b)"
)


def _article_issuer_sets(title: str, text: str) -> tuple[list[str], set[str]]:
    visible = list(dict.fromkeys([*resolve_tickers(title), *resolve_tickers(text)]))
    if not _CAREER_BACKGROUND.search(fold_text(text)):
        return visible, set()

    substantive: list[str] = []
    background: list[str] = []
    boundaries = [(span.start(), span.end()) for span in article_sentence_breaks(text)]
    start = 0
    for end, next_start in (*boundaries, (len(text), len(text))):
        sentence = text[start:end]
        start = next_start
        # Split career notes from the main clause so a current appointment in
        # the same sentence can still supply a supported issuer.
        clauses = re.split(r"[;,]\s+", sentence)
        career = False
        for clause in clauses:
            if not clause.strip():
                continue
            if _CAREER_BACKGROUND.search(fold_text(clause)):
                career = True
            if career:
                background.append(clause)
            else:
                substantive.append(clause)
    confirmed = set(resolve_tickers(title)) | set(resolve_tickers(". ".join(substantive)))
    background_only = set(resolve_tickers(". ".join(background))) - confirmed
    return [ticker for ticker in visible if ticker not in background_only], background_only


def article_tickers(title: str, text: str) -> list[str]:
    """Label a source using the headline and substantive article passages."""
    return _article_issuer_sets(title, text)[0]


def reconcile_article_tickers(title: str, excerpt: str, existing: list[str]) -> list[str]:
    """Correct visible labels without guessing which mentions were outside the excerpt."""
    confirmed, background = _article_issuer_sets(title, excerpt)
    excluded = background - set(confirmed)
    visible_text = f"{title}\n{excerpt}"
    if "VND" in existing and "VND" not in confirmed and has_vnd_currency_mention(visible_text):
        excluded.add("VND")
    # Absent evidence is expected when the middle of the article was omitted.
    return list(dict.fromkeys([*(ticker for ticker in existing if ticker not in excluded), *confirmed]))
