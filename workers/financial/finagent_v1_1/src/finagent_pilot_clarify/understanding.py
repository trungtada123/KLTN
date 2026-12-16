"""Selective question clarification without retrieval, answers, or model calls.

The selected document supplies *source* context, never an answer key.  Unknown
fields remain unknown.  A source-derived default is recorded with its exact
witness; a user clarification is recorded separately from that source fact.
This intentionally bounded interpreter handles common financial ambiguities;
it does not claim unrestricted natural-language understanding.
"""
from __future__ import annotations

from calendar import monthrange
from copy import deepcopy
from datetime import date
import html
import re
import unicodedata


VERSION = "source_question_clarification_v1"
_PROFIT = {
    "before_tax": "Lợi nhuận trước thuế",
    "after_tax": "Lợi nhuận sau thuế",
    "gross": "Lợi nhuận gộp",
}
_CLARIFICATION = re.compile(r"\n?\s*Người dùng làm rõ\s*:\s*", re.I)


def _fold(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"<[^>]*>", " ", value)
    value = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return re.sub(r"\s+", " ", "".join(c for c in value if not unicodedata.combining(c))).strip()


def _known(value, origin, witnesses=()):
    return {"status": "KNOWN", "value": deepcopy(value), "origin": origin,
            "witnesses": deepcopy(list(witnesses))}


def _unknown():
    return {"status": "UNKNOWN", "value": None, "origin": None, "witnesses": []}


def _witness(raw, registry, source_document_id):
    if not isinstance(raw, dict):
        return None
    identity = raw.get("source_unit_id", raw.get("source_id"))
    row = registry.get(identity)
    quote = raw.get("exact_quote")
    if (not row or row.get("source_document_id") != source_document_id
            or not isinstance(quote, str) or not quote.strip()
            or quote not in str(row.get("text", ""))):
        return None
    return {"source_unit_id": identity, "source_document_id": source_document_id,
            "page": row.get("page"), "exact_quote": quote, "kind": raw.get("kind", "SOURCE_TEXT")}


def _period(start, end, kind="duration"):
    try:
        date.fromisoformat(end)
        if start:
            date.fromisoformat(start)
            if start > end:
                return None
    except (ValueError, TypeError):
        return None
    return {"kind": kind, "start": start, "end": end}


def _period_key(value):
    return value.get("kind"), value.get("start"), value.get("end")


def _period_label(value):
    end = date.fromisoformat(value["end"])
    if value["kind"] == "instant":
        return "Tại " + end.strftime("%d/%m/%Y")
    start = date.fromisoformat(value["start"]) if value.get("start") else None
    if start and start.day == 1 and end.day == monthrange(end.year, end.month)[1]:
        months = end.month - start.month + 1
        if start.year == end.year and months == 3 and start.month in (1, 4, 7, 10):
            return f"Quý {(start.month - 1) // 3 + 1}/{end.year}"
        if start.month == 1 and start.year == end.year:
            return f"{months} tháng đầu năm {end.year}" if months < 12 else f"Năm {end.year}"
    return ((start.strftime("%d/%m/%Y") + " – ") if start else "Kỳ kết thúc ") + end.strftime("%d/%m/%Y")


def _question_periods(text, *, allow_year=False):
    """Parse only explicit calendar expressions; never consult today's date."""
    folded, result = _fold(text), []
    for match in re.finditer(r"\b(?:quy\s*|q)([1-4])\s*(?:[/\-]|nam\s*)?\s*(20\d{2})\b", folded):
        quarter, year = map(int, match.groups())
        month = quarter * 3
        result.append(_period(f"{year}-{month - 2:02d}-01", f"{year}-{month:02d}-{monthrange(year, month)[1]}"))
    for match in re.finditer(r"\b(?:(sau|chin|ba|muoi hai|\d{1,2})\s*thang\s*(?:dau(?:\s*nam)?|luy ke)|(?:h|ban nien\s*)([12]))\s*(?:[/\-]|nam\s*)?\s*(20\d{2})\b", folded):
        word, half, year = match.groups()
        year = int(year)
        month = int(half) * 6 if half else {"sau": 6, "chin": 9, "ba": 3, "muoi hai": 12}.get(word, int(word) if word.isdigit() else 0)
        if 1 <= month <= 12:
            result.append(_period(f"{year}-01-01", f"{year}-{month:02d}-{monthrange(year, month)[1]}"))
    for match in re.finditer(r"\b(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(20\d{2})\b", folded):
        day, month, year = map(int, match.groups())
        result.append(_period(None, f"{year}-{month:02d}-{day:02d}", "instant"))
    for match in re.finditer(r"\bngay\s+(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(20\d{2})\b", folded):
        day, month, year = map(int, match.groups())
        result.append(_period(None, f"{year}-{month:02d}-{day:02d}", "instant"))
    unique = {}
    for value in result:
        if value:
            unique[_period_key(value)] = value
    # Only an explicit standalone reporting year for a flow means an annual
    # interval. A year inside a quarter, duration, or date is not another period.
    if (allow_year and not unique
            and not re.search(r"\b(?:quy|q[1-4]|thang|ngay|tai)\b|\d\s*[/.-]\s*\d", folded)):
        for match in re.finditer(r"\b(?:ca\s+)?nam\s+(20\d{2})\b", folded):
            year = int(match[1])
            value = _period(f"{year}-01-01", f"{year}-12-31")
            unique[_period_key(value)] = value
    return list(unique.values())


def _profit_families(text):
    folded = _fold(text)
    result = []
    for identity, pattern in (("before_tax", r"\b(?:loi nhuan truoc thue|lntt|truoc thue)\b"),
                              ("after_tax", r"\b(?:loi nhuan sau thue|lnst|sau thue)\b"),
                              ("gross", r"\b(?:loi nhuan gop|lai gop)\b")):
        if re.search(pattern, folded):
            result.append(identity)
    return result


def make_context(engine):
    """Project verified canonical metadata, not chunks, amounts or old questions.

    Registry IDs and literal witness spans are checked again at this boundary.
    Display names describe the user's document selection; they do not prove a
    scope, period, unit, or metric.  Conflicting source scopes stay unresolved.
    """
    document = engine.document
    source_id = engine.source_document_id
    registry = {r.get("source_unit_id", r.get("source_id")): r for r in document.registry
                if r.get("source_document_id") == source_id}
    candidates = (getattr(document, "metadata", {}) or {}).get("candidates", {})
    periods, scopes, metrics = {}, {}, {}
    for candidate in candidates.values():
        scope = candidate.get("scope") or {}
        witnesses = [w for raw in scope.get("witnesses", ()) if (w := _witness(raw, registry, source_id))]
        if scope.get("status") == "VERIFIED" and witnesses and scope.get("value") in ("separate", "consolidated"):
            scopes.setdefault(scope["value"], []).extend(witnesses)
        for state in (candidate.get("period") or {}).get("states", ()):
            if state.get("status") != "VERIFIED":
                continue
            # VALUE_CELL is an amount, not clarification context.
            witnesses = [w for raw in state.get("witnesses", ())
                         if raw.get("kind") != "VALUE_CELL" and (w := _witness(raw, registry, source_id))]
            raw_value = state.get("value") or {}
            value = _period(raw_value.get("period_start"), raw_value.get("period_end"), raw_value.get("period_kind", "unknown"))
            if (value and witnesses and value["kind"] in ("instant", "duration")
                    and (value["kind"] == "instant" or value["start"])):
                key = _period_key(value)
                periods.setdefault(key, {"value": value, "witnesses": []})["witnesses"].extend(witnesses)
    for row in registry.values():
        text = str(row.get("text", "")).strip()
        # A short canonical label can establish available metric choices. Never
        # copy a table body or adjacent numerical amount into this context.
        if len(text) > 160 or re.search(r"\d[\d., ]{3,}", text):
            continue
        for family in _profit_families(text):
            witness = _witness({"source_unit_id": row.get("source_unit_id", row.get("source_id")),
                                "exact_quote": text, "kind": "CANONICAL_METRIC_LABEL"}, registry, source_id)
            if witness:
                metrics.setdefault(family, {"id": family, "label": _PROFIT[family], "witnesses": []})["witnesses"].append(witness)
    cover_rows = [r for r in registry.values() if r.get("source_type") in ("text", "title", "heading")
                  and isinstance(r.get("page"), int) and r["page"] == 1]
    report_period = None
    for row in cover_rows:
        text = row.get("text", "")
        folded = _fold(text)
        values = _question_periods(text)
        # Covers often put the duration and end date on separate lines.
        for value in values:
            if value["kind"] == "instant" and re.search(r"\b(?:sau|6) thang\b", folded):
                end = date.fromisoformat(value["end"])
                value = _period(f"{end.year}-01-01", value["end"])
            witness = _witness({"source_unit_id": row.get("source_unit_id", row.get("source_id")),
                                "exact_quote": text, "kind": "CANONICAL_REPORT_COVER"}, registry, source_id)
            if witness:
                if report_period and report_period["value"]["end"] != value["end"]:
                    report_period = None
                    break
                report_period = {"value": value, "witnesses": [witness]}
                if value["kind"] == "duration":
                    periods.setdefault(_period_key(value), {"value": value, "witnesses": [witness]})
    options = []
    for i, item in enumerate(sorted(periods.values(), key=lambda item: tuple(str(v or "") for v in _period_key(item["value"])))):
        options.append({"id": f"period_{i}", "label": _period_label(item["value"]),
                        "value": item["value"], "witnesses": item["witnesses"][:4]})
    scope = (_known(next(iter(scopes)), "SOURCE", next(iter(scopes.values()))[:4]) if len(scopes) == 1 else _unknown())
    return {"version": VERSION, "document_id": engine.document_id, "source_document_id": source_id,
            "title": str(getattr(engine, "title", engine.document_id)), "scope": scope,
            "report_period": report_period, "period_options": options,
            "metric_options": list(metrics.values()), "source_only": True}


def _history_intent(history, document_id):
    for item in reversed(list(history)):
        if (isinstance(item, dict) and item.get("confirmed") is True
                and item.get("document_id") == document_id
                and item.get("kind") != "user_clarification"):
            facts = item.get("facts", item.get("known_fields", item.get("slots")))
            if isinstance(facts, dict):
                return facts
    return {}


def _question(field, prompt, options=()):
    return {"field": field, "prompt": prompt, "options": list(options), "allow_free_text": True}


def _option(identity, label):
    return {"id": identity, "label": label, "value": label}


def _scope(text):
    folded = _fold(text)
    return "consolidated" if re.search(r"\bhop nhat\b", folded) else "separate" if re.search(r"\b(?:rieng|cong ty me)\b", folded) else None


def _metric_values(value):
    if isinstance(value, str):
        return [value]
    return [item for item in value if isinstance(item, str)] if isinstance(value, (list, tuple)) else []


def _shift_period(value, *, quarter=False):
    """Confirmed intent determines the interval; no current-date inference."""
    value = deepcopy(value)
    if quarter:
        start = date.fromisoformat(value["start"]) if value.get("start") else None
        end = date.fromisoformat(value["end"])
        if not start or start.day != 1 or end.month - start.month != 2 or end.year != start.year:
            return None
        current = start.year * 12 + start.month - 1
        year, month_index = divmod(current - 3, 12)
        month = month_index + 1
        return _period(f"{year}-{month:02d}-01", f"{year}-{month + 2:02d}-{monthrange(year, month + 2)[1]}")
    for field in ("start", "end"):
        if value.get(field):
            old = date.fromisoformat(value[field])
            value[field] = old.replace(year=old.year - 1,
                                      day=min(old.day, monthrange(old.year - 1, old.month)[1])).isoformat()
    return value


def interpret_question(question, context, history=(), proposal=None):
    """Return SEARCH or a short, source-grounded CLARIFY turn.

    Explicit wording is never replaced by a guessed question. ``proposal`` is
    accepted as an extension seam, but cannot establish facts or bypass these
    checks. No provider is called here and no proposal is treated as user consent.
    """
    if not isinstance(question, str) or not question.strip() or len(question) > 8000:
        raise ValueError("Question must be a nonempty string of at most 8000 characters")
    parts = _CLARIFICATION.split(question.strip())
    original, clarifications = parts[0], parts[1:]
    document_id = context.get("document_id")
    for item in history:
        if (isinstance(item, dict) and item.get("kind") == "user_clarification"
                and item.get("document_id", document_id) == document_id
                and item.get("confirmed", True) is True and isinstance(item.get("value"), str)):
            clarifications.append(item["value"])
    text = original + (("\nNgười dùng làm rõ: " + "; ".join(clarifications)) if clarifications else "")
    folded, explicit = _fold(text), _fold(original)
    facts = {key: _unknown() for key in ("metric", "period", "scope", "unit", "basis")}
    facts["document"] = _known({"document_id": document_id, "source_document_id": context.get("source_document_id"),
                                "title": context.get("title")}, "SELECTED_DOCUMENT")
    facts["scope"] = deepcopy(context.get("scope") or _unknown())
    questions, reasons = [], []
    intent = _history_intent(history, document_id)
    followup = bool(re.fullmatch(r"(?:con\s+)?(?:nam|ky|quy) (?:truoc|nay)(?: thi sao| bao nhieu)?[?.! ]*", explicit))
    origin = "USER_CLARIFICATION" if clarifications else "QUESTION"
    metric_text = next((part for part in reversed(clarifications) if _profit_families(part)), original)
    families = _profit_families(metric_text)
    generic_profit = bool(re.search(r"\bloi nhuan\b|\bln\b", folded))
    if families:
        facts["metric"] = _known([_PROFIT[f] for f in families], "USER_CLARIFICATION" if metric_text != original else "QUESTION")
    elif followup and intent.get("metric", {}).get("status") == "KNOWN":
        facts["metric"] = _known(_metric_values(intent["metric"]["value"]), "CONFIRMED_HISTORY")
    elif generic_profit:
        options = [_option(item["id"], item["label"]) for item in context.get("metric_options", ())]
        questions.append(_question("metric", "Bạn muốn lợi nhuận trước thuế, sau thuế hay chỉ tiêu lợi nhuận nào?", options))
        reasons.append("PROFIT_METRIC_AMBIGUOUS")
    elif followup:
        questions.append(_question("metric", "Bạn muốn xem chỉ tiêu nào ở kỳ đó?"))
        reasons.append("FOLLOWUP_WITHOUT_CONFIRMED_METRIC")
    else:
        # An unrecognised metric is not evidence of ambiguity. Leave it to the
        # source-reading answer engine rather than blocking clear new lookups.
        facts["metric"] = _known(original, "QUESTION_TEXT")

    scope_text = next((part for part in reversed(clarifications) if _scope(part)), original)
    explicit_scope = _scope(scope_text)
    if explicit_scope:
        actual = facts["scope"]
        if actual["status"] == "KNOWN" and actual["value"] != explicit_scope:
            label = "hợp nhất" if actual["value"] == "consolidated" else "riêng/công ty mẹ"
            questions.append(_question("scope", f"Tài liệu đang chọn là báo cáo {label}, khác phạm vi bạn hỏi. Bạn muốn đổi tài liệu hay hỏi theo báo cáo đang chọn?",
                                       [_option("selected_scope", f"Tra cứu theo báo cáo {label} đang chọn")]))
            reasons.append("SELECTED_DOCUMENT_SCOPE_CONFLICT")
        else:
            facts["scope"] = _known(explicit_scope, "USER_CLARIFICATION" if scope_text != original else "QUESTION")
    for unit, pattern in (("Triệu VND", r"\btrieu\s*(?:vnd|vndong|dong)\b"), ("VND", r"(?<!trieu )\bvnd\b"),
                          ("%", r"\b(?:phan tram|ty le)\b|%"), ("cổ phiếu", r"\bco phieu\b")):
        if re.search(pattern, folded):
            facts["unit"] = _known(unit, origin)
            break
    if re.search(r"\b(?:sau khi tru du phong|gia tri thuan|net)\b", folded):
        facts["basis"] = _known("net", origin)
    elif re.search(r"\b(?:truoc du phong|nguyen gia|gross)\b", folded):
        facts["basis"] = _known("gross", origin)

    flow = generic_profit or bool(re.search(r"\b(?:doanh thu|thu nhap|chi phi|luu chuyen|lnst|lntt)\b", folded))
    period_text = next((part for part in reversed(clarifications) if _question_periods(part, allow_year=flow)), original)
    period_values = _question_periods(period_text, allow_year=flow)
    relative = bool(re.search(r"\b(?:ky nay|quy nay|nam nay|nam truoc|ky truoc|quy truoc)\b", folded))
    numeric = bool(re.search(r"\b(?:bao nhieu|so du|gia tri|so tien|ty le|chenh lech|tang truong)\b", folded))
    available = list(context.get("period_options", ()))
    report = context.get("report_period") or {}
    main_end = (report.get("value") or {}).get("end")
    relevant = [p for p in available if p["value"].get("kind") == ("duration" if flow else "instant")]
    if period_values:
        # A flow ending on a date still needs an interval. Only use a uniquely
        # witnessed interval at that endpoint; never turn it into a stock.
        if flow and all(p["kind"] == "instant" for p in period_values):
            matches = [p for p in relevant if p["value"]["end"] in {v["end"] for v in period_values}]
            if len(matches) == 1:
                facts["period"] = _known([matches[0]["value"]], "SOURCE", matches[0].get("witnesses", ()))
            else:
                labels = [_option(p["id"], p["label"]) for p in matches]
                questions.append(_question("period", "Bạn muốn số phát sinh trong quý hay lũy kế từ đầu năm?", labels))
                reasons.append("FLOW_ENDPOINT_WITHOUT_INTERVAL")
        else:
            facts["period"] = _known(period_values, "USER_CLARIFICATION" if period_text != original else "QUESTION")
    elif followup and "truoc" in explicit and intent.get("period", {}).get("status") == "KNOWN":
        previous = []
        for value in intent["period"].get("value", ()):
            # 'Kỳ trước' alone can mean prior quarter or prior-year comparable
            # period. Ask; only the explicit year/quarter relation can shift it.
            shifted = (_shift_period(value, quarter="quy truoc" in explicit)
                       if "nam truoc" in explicit or "quy truoc" in explicit else None)
            if shifted:
                previous.append(shifted)
        if previous:
            facts["period"] = _known(previous, "CONFIRMED_HISTORY")
    elif relative or (numeric and generic_profit):
        matches = [p for p in relevant if main_end and p["value"]["end"] == main_end]
        if "quy nay" in folded:
            matches = [p for p in matches if p["label"].startswith("Quý ")]
        if "nam truoc" in folded and not followup and main_end:
            target_year = int(main_end[:4]) - 1
            matches = [p for p in relevant if int(p["value"]["end"][:4]) == target_year and p["value"]["end"][5:] == main_end[5:]]
        if len(matches) == 1:
            facts["period"] = _known([matches[0]["value"]], "SOURCE", matches[0].get("witnesses", ()))
        else:
            choices = matches or relevant
            questions.append(_question("period", "Bạn muốn xem kỳ nào? Quý riêng và lũy kế có thể cho số khác nhau.",
                                       [_option(p["id"], p["label"]) for p in choices[:6]]))
            reasons.append("RELATIVE_PERIOD_AMBIGUOUS" if relative else "PERIOD_UNSPECIFIED")
    if followup and facts["period"]["status"] == "UNKNOWN" and not any(q["field"] == "period" for q in questions):
        questions.append(_question("period", "Bạn đang so với kỳ nào? Hãy ghi rõ quý hoặc khoảng thời gian."))
        reasons.append("FOLLOWUP_WITHOUT_CONFIRMED_PERIOD")

    # Source/history resolution is disclosed in the search text. Explicit,
    # already-clear questions pass through byte-for-byte (aside from strip).
    resolved = text
    additions = []
    if facts["metric"]["origin"] == "CONFIRMED_HISTORY":
        prior_metric = ", ".join(_metric_values(facts["metric"]["value"]))
        if intent.get("metric", {}).get("origin") == "QUESTION_TEXT":
            additions.append("Yêu cầu trước đã xác nhận (giữ chỉ tiêu, thay kỳ cũ bằng kỳ mới bên dưới): " + prior_metric)
        else:
            additions.append("Chỉ tiêu đã xác nhận: " + prior_metric)
    if clarifications:
        confirmed = []
        if facts["metric"]["origin"] == "USER_CLARIFICATION":
            confirmed.append("chỉ tiêu " + ", ".join(_metric_values(facts["metric"]["value"])))
        if facts["scope"]["origin"] == "USER_CLARIFICATION":
            confirmed.append("phạm vi " + ("hợp nhất" if facts["scope"]["value"] == "consolidated" else "riêng/công ty mẹ"))
        if facts["period"]["origin"] == "USER_CLARIFICATION":
            confirmed.append("kỳ " + "; ".join(_period_label(v) for v in facts["period"]["value"]))
        if confirmed:
            additions.append("Thông tin người dùng xác nhận sau cùng được ưu tiên: " + "; ".join(confirmed))
    if facts["period"]["origin"] in ("SOURCE", "CONFIRMED_HISTORY"):
        additions.append("Kỳ được làm rõ: " + "; ".join(_period_label(v) for v in facts["period"]["value"]))
    if additions:
        resolved += "\n" + "\n".join(additions)
    message = questions[0]["prompt"] if questions else "Đã đủ thông tin để tìm trong tài liệu đang chọn."
    return {"action": "CLARIFY" if questions else "SEARCH", "original_question": original,
            "resolved_question": None if questions else resolved, "prompt": message, "message": message,
            "options": questions[0]["options"] if questions else [], "questions": questions,
            "suggestions": questions[0]["options"] if questions else [], "allow_free_text": True,
            "missing_fields": [q["field"] for q in questions], "known_fields": facts,
            "facts": deepcopy(facts), "slots": deepcopy(facts), "reason_codes": reasons,
            "proposal_applied": False, "interpretation_version": VERSION}


class SourceQuestionInterpreter:
    """Sync injectable API facade; construction never loads a model."""

    def __call__(self, question, engine, history=()):
        return interpret_question(question, make_context(engine), history=history)
