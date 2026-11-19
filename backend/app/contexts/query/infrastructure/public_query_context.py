"""Build interpreter metadata from the running app's public source registries.

No acceptance questions, expected answers, saved AI answers or secret config
paths are read. Conversation history is supplied only after ownership checks.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime

from app.contexts.market.application.data_catalog import build_data_catalog
from app.contexts.news.application.planner import _COMPANY_ALIASES, _TICKER_NAMES, resolve_tickers
from app.contexts.query.application.financial_metric_vocabulary import FINANCIAL_PROFIT_ALIASES
from app.db.models import InstrumentRecord
from app.integrations.financial_publication_validator import table_matches
from app.integrations.financial_report_selection import (
    COMPANY_ALIASES,
    catalog_report_scope,
    current_report_documents,
)
from sqlalchemy import select
from sqlalchemy.orm import selectinload


def _fold(text: str) -> str:
    return " ".join(
        re.findall(
            r"\w+",
            "".join(
                char
                for char in unicodedata.normalize("NFKD", text.casefold().replace("đ", "d"))
                if not unicodedata.combining(char)
            ),
        )
    )


def build_public_query_context(
    db,
    *,
    now: datetime,
    reports=None,
    history=(),
    source_mode: str = "auto",
    as_of: datetime | None = None,
    snapshot_id: str | None = None,
    question: str = "",
    pinned_document_id: str | None = None,
) -> dict:
    if now.tzinfo is None:
        raise ValueError("Interpreter calendar clock must include timezone")
    entities = []
    for instrument in db.scalars(
        select(InstrumentRecord)
        .where(InstrumentRecord.active.is_(True))
        .options(selectinload(InstrumentRecord.market_sync))
    ):
        sync = getattr(instrument, "market_sync", None)
        asset_type = sync.quality.get("asset_type", "UNKNOWN") if sync else None
        aliases = [
            alias for alias, ticker in _COMPANY_ALIASES.items() if ticker == instrument.ticker
        ]
        entities.append(
            dict(
                id=instrument.ticker,
                ticker=instrument.ticker,
                name=instrument.company_name,
                exchange=instrument.exchange,
                currency=getattr(instrument, "currency", None),
                asset_type=asset_type,
                aliases=list(dict.fromkeys([instrument.ticker, instrument.company_name, *aliases])),
                services=["market", "news"],
            )
        )
    documents, groups = [], []
    question_text = _fold(question)
    question_words = set(question_text.split())
    metric_candidates = {}
    if reports is not None and reports.enabled:
        catalog = reports.catalog()
        exact = getattr(reports, "_exact", None)
        index = exact.documents if exact is not None and exact._registered() else {}
        for public in current_report_documents(catalog["documents"], pinned_id=pinned_document_id):
            doc_id, ticker = public["document_id"], public.get("ticker")
            entry = index.get(doc_id, {})
            if entry and entry.get("sha256") != public["sha256"]:
                raise ValueError("Registered metadata is for another PDF version")
            rows = entry.get("rows", [])
            scopes = {row.get("scope") for row in rows if row.get("scope")}
            period = entry.get("report_period") or {}
            document = dict(
                id=doc_id,
                ticker=ticker,
                title=public["title"],
                scope=(public.get("report_scope") or (next(iter(scopes)) if len(scopes) == 1 else None)
                       or catalog_report_scope(public["title"])),
                report_period=period.get("value"),
                edition_end=public.get("period_end"),
                instant_dates=sorted({row["day"] for row in rows if row.get("day")}),
                metadata_note="Report cover is not evidence that every metric has every period.",
            )
            documents.append(document)
            entity = next((row for row in entities if row["id"] == ticker), None)
            names = [public["company_name"]] if public.get("company_name") else []
            aliases = [ticker, *names, *COMPANY_ALIASES.get(ticker, ())]
            if entity is not None:
                if "financial" not in entity["services"]:
                    entity["services"].append("financial")
                entity["aliases"] = list(dict.fromkeys([*entity["aliases"], *aliases]))
            elif ticker:
                entities.append(
                    dict(
                        id=ticker,
                        ticker=ticker,
                        name=next(iter(names), ticker),
                        aliases=list(dict.fromkeys(aliases)),
                        services=["financial", "news"],
                    )
                )
            if ticker and any(_fold(alias) and f" {_fold(alias)} " in f" {question_text} "
                              for alias in aliases):
                for row in (*rows, *entry.get("duration_rows", [])):
                    label = row.get("label") or ""
                    normalized = _fold(label)
                    words = set(normalized.split())
                    shared = len(words & question_words)
                    exact_phrase = f" {normalized} " in f" {question_text} "
                    if len(words) >= 2 and (exact_phrase or shared >= max(3, len(words) - 1)):
                        score = (exact_phrase, shared, -len(words - question_words))
                        metric_candidates[ticker, label] = score
            labels = list(
                dict.fromkeys(row.get("label", "") for row in entry.get("duration_rows", []))
            )
            choices = []
            for concept, aliases in FINANCIAL_PROFIT_ALIASES.items():
                label = next(
                    (
                        label
                        for label in labels
                        if any(_fold(alias) in _fold(label) for alias in aliases)
                    ),
                    None,
                )
                if label:
                    choices.append(dict(value=concept, label=label, aliases=list(aliases)))
            if len(choices) > 1:
                groups.append(
                    dict(
                        group_id="reported-profit-types-" + doc_id,
                        service="financial",
                        entity_id=ticker,
                        document_id=doc_id,
                        field="profit_type",
                        aliases=["profit", "profit_unspecified", "lợi nhuận", "lời", "lãi"],
                        candidates=choices,
                        question="Bạn muốn xem chỉ tiêu lợi nhuận nào trong báo cáo?",
                    )
                )
            if period.get("value"):
                revenues = {}
                for row in entry.get("duration_rows", []):
                    if not table_matches("income_statement", row):
                        continue
                    label = re.sub(r"<br\s*/?>", " ", row.get("label", ""), flags=re.IGNORECASE)
                    label = re.sub(r"\s*\([^)]*=.*\)$", "", label).strip()
                    if re.match(r"^doanh thu\b", _fold(label)):
                        revenues.setdefault(label, dict(label=label, value=label))
                if 1 < len(revenues) <= 3:
                    groups.append(dict(
                        group_id="reported-revenue-types-" + doc_id,
                        service="financial", field="revenue_type", entity_id=ticker,
                        document_id=doc_id, aliases=["doanh thu"],
                        candidates=list(revenues.values()),
                        question="Bạn muốn so sánh dòng doanh thu nào trong báo cáo?",
                    ))
    # Foreign news entities come from public sources, never fabricated stock IDs.
    from app.contexts.news.infrastructure.sources import NEWS_SOURCES

    for source in NEWS_SOURCES:
        aliases = getattr(source, "subject_aliases", ())
        if aliases and not any(
            _fold(alias) == _fold(str(row["id"])) for alias in aliases for row in entities
        ):
            entities.append(
                dict(
                    id=aliases[0].upper(), name=aliases[0], aliases=list(aliases), services=["news"]
                )
            )
    for ticker in resolve_tickers(question, user_query=True):
        if ticker in _TICKER_NAMES and not any(row.get("ticker") == ticker for row in entities):
            name = _TICKER_NAMES[ticker]
            aliases = [alias for alias, owner in _COMPANY_ALIASES.items() if owner == ticker]
            entities.append(dict(
                id=ticker, ticker=ticker, name=name, services=["news"],
                aliases=list(dict.fromkeys([ticker, name, *aliases])),
            ))
    return dict(
        calendar_anchor=now.isoformat(),
        timezone="Asia/Ho_Chi_Minh",
        source_mode=source_mode,
        as_of=as_of.isoformat() if as_of else None,
        snapshot_id=snapshot_id,
        entities=entities,
        documents=documents,
        metric_ambiguities=groups,
        financial_metric_candidates=[
            {"ticker": ticker, "label": label}
            for (ticker, label), _ in sorted(
                metric_candidates.items(), key=lambda item: item[1], reverse=True,
            )[:12]
        ],
        metrics={"market": build_data_catalog()["metrics"]},
        history=[dict(turn) for turn in history if isinstance(turn, Mapping)],
    )
