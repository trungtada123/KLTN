"""Validate curated source relationships without manufacturing source content."""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime

from app.contexts.news.application.planner import resolve_tickers
from app.contexts.news.domain.models import NewsDocument, content_sha256
from app.contexts.news.infrastructure.sources import canonicalize_url


def _normalized_map(text: str):
    chars, starts, ends = [], [], []
    for index, char in enumerate(text):
        for normalized in unicodedata.normalize("NFKC", char).casefold():
            if normalized.isspace():
                if chars and chars[-1] == " ":
                    ends[-1] = index + 1
                    continue
                normalized = " "
            chars.append(normalized)
            starts.append(index)
            ends.append(index + 1)
    return "".join(chars), starts, ends


def source_span(text: str, quote: str) -> dict:
    """Return original offsets, permitting PDF line wraps and Unicode ligatures."""
    normalized, starts, ends = _normalized_map(text)
    wanted = _normalized_map(quote)[0].strip()
    if len(wanted) < 12:
        raise ValueError("History evidence must be a substantive source phrase")
    offset = normalized.find(wanted)
    if offset < 0:
        raise ValueError("History evidence does not occur in fetched source text")
    start, end = starts[offset], ends[offset + len(wanted) - 1]
    return {"quote": text[start:end], "char_start": start, "char_end": end}


def validate_manifest(value: object) -> list[dict]:
    if not isinstance(value, dict) or not isinstance(value.get("chains"), list):
        raise ValueError("History manifest needs a chains list")
    chains = value["chains"]
    if not 1 <= len(chains) <= 16:
        raise ValueError("Import between one and sixteen event chains at a time")
    chain_ids, urls = set(), set()
    total = 0
    for chain in chains:
        if not isinstance(chain, dict) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,100}", chain.get("id", "")
        ):
            raise ValueError("History chain identifier is invalid")
        if chain["id"] in chain_ids or not chain.get("issuer") or not chain.get("link_basis"):
            raise ValueError(
                "History chains need unique identities, issuer and verified link basis"
            )
        chain_ids.add(chain["id"])
        _identity_concepts(chain)
        stages = chain.get("stages")
        if not isinstance(stages, list) or not 2 <= len(stages) <= 5:
            raise ValueError("Every event chain needs two to five distinct stages")
        total += len(stages)
        for stage in stages:
            if not isinstance(stage, dict) or not stage.get("title") or not stage.get("stage"):
                raise ValueError("Every stage needs title and stage description")
            url = canonicalize_url(stage["url"])
            if url in urls:
                raise ValueError("One source cannot silently represent two independent events")
            urls.add(url)
            if (
                not isinstance(stage.get("evidence_quote"), str)
                or len(stage["evidence_quote"]) < 40
            ):
                raise ValueError("Every stage needs an exact source passage")
            if not stage.get("publication_evidence"):
                raise ValueError("Every publication date needs a source provenance record")
            publication_time(stage["published_at"])
    if total > 32:
        raise ValueError("Historical imports are limited to thirty-two sources")
    return chains


def _identity_concepts(chain: dict) -> list[dict]:
    concepts = chain.get("shared_event_identity")
    if not isinstance(concepts, list) or len(concepts) < 2:
        raise ValueError("Every chain needs at least two source-verifiable event identity concepts")
    normalized = set()
    for concept in concepts:
        if not isinstance(concept, dict) or not concept.get("value"):
            raise ValueError("Event identity concepts need descriptive values")
        variants = concept.get("variants")
        if not isinstance(variants, list) or not variants:
            raise ValueError("Event identity concepts need literal source variants")
        words = {_normalized_map(v)[0].strip() for v in variants if isinstance(v, str)}
        if not words or any(len(v) < 3 for v in words):
            raise ValueError("Event identity variants are too short")
        if words <= {
            chain["issuer"].casefold(),
            "fpt corporation",
            "hoa phat",
            "hòa phát",
            "techcombank",
        }:
            raise ValueError("Issuer alone cannot identify an event")
        signature = tuple(sorted(words))
        if signature in normalized:
            raise ValueError("Duplicated identity concepts do not prove event continuity")
        normalized.add(signature)
    return concepts


def _identity_spans(chain: dict, document: NewsDocument) -> list[dict]:
    text, starts, ends = _normalized_map(document.text)
    matched = []
    for concept in _identity_concepts(chain):
        found = None
        for variant in concept["variants"]:
            wanted = _normalized_map(variant)[0].strip()
            offset = text.find(wanted)
            if offset >= 0:
                start, end = starts[offset], ends[offset + len(wanted) - 1]
                found = {
                    "concept": concept["value"],
                    "quote": document.text[start:end],
                    "char_start": start,
                    "char_end": end,
                }
                break
        if found is None:
            raise ValueError("Source lacks the shared event identity; same issuer is insufficient")
        matched.append(found)
    return matched


def publication_time(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Historical publication dates need an explicit timezone")
    return stamp.astimezone(UTC)


def link_chain(chain: dict, documents: list[NewsDocument], *, known_at: datetime):
    if known_at.utcoffset() is None:
        raise ValueError("Annotation knowledge-time needs a timezone")
    if len(documents) != len(chain["stages"]):
        raise ValueError("Incomplete chains cannot be marked ready")
    by_url = {doc.canonical_url: doc for doc in documents}
    if len(by_url) != len(documents):
        raise ValueError("Duplicate source stages cannot form an event chain")
    event_id = "curated_" + content_sha256(chain["issuer"] + ":" + chain["id"])
    linked, ledger = [], []
    for stage in chain["stages"]:
        document = by_url[canonicalize_url(stage["url"])]
        if document.published_at is None:
            raise ValueError("Undated source cannot prove a historical stage")
        provenance = stage.get("publication_evidence")
        if not isinstance(provenance, dict) or not provenance.get("basis"):
            raise ValueError("Publication date needs an explicit source basis")
        if canonicalize_url(provenance.get("url", "")) != document.canonical_url:
            raise ValueError("Publication date provenance must identify the actual source")
        if publication_time(provenance.get("date", "")) != publication_time(stage["published_at"]):
            raise ValueError("Publication provenance and manifest date differ")
        if known_at < document.ingested_at:
            raise ValueError("Historical link knowledge cannot precede actual source ingestion")
        if chain["issuer"] not in resolve_tickers(document.title + " " + document.text):
            raise ValueError("Fetched source does not identify the claimed issuer")
        span = source_span(document.text, stage["evidence_quote"])
        identity_evidence = _identity_spans(chain, document)
        for anchor in stage.get("anchors", []):
            source_span(document.text, anchor)
        linked.append(
            document.model_copy(
                update={
                    "event_id": event_id,
                    "related_document_ids": sorted(
                        other.id for other in documents if other.id != document.id
                    ),
                    "annotation_known_at": known_at.astimezone(UTC),
                    # A document can mention several stages. No manual plan/result label
                    # is promoted into a machine-verified terminal event status.
                    "event_status": "unknown",
                    "event_status_quote": None,
                }
            )
        )
        ledger.append(
            {
                "source_document_id": document.id,
                "url": document.canonical_url,
                "published_at": document.published_at.isoformat(),
                "available_at": document.available_at.isoformat(),
                "annotation_known_at": known_at.isoformat(),
                "source_hash": document.content_hash,
                "stage_description": stage["stage"],
                "publication_evidence": stage["publication_evidence"],
                "identity_evidence": identity_evidence,
                **span,
            }
        )
    return linked, {
        "id": chain["id"],
        "issuer": chain["issuer"],
        "event_id": event_id,
        "title": chain["title"],
        "link_basis": chain["link_basis"],
        "relationship_method": "curated relationships checked against fetched source passages",
        "stages": ledger,
    }
