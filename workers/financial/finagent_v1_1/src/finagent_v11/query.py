"""Conservative, source-independent Vietnamese financial intent parsing."""

import calendar
from datetime import date, timedelta
import re
import unicodedata

from .models import OperandSpec, QuerySpec, fold


_DATE = re.compile(r"\b(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{4})|(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4}))\b")
_FORMULAS = {
    "a+b": "sum", "a-b": "difference", "(new-old)/old*100": "growth_rate",
    "(current-previous)/previous*100": "growth_rate", "a/b": "ratio",
    "a/b*100": "ratio_percentage", "part/total*100": "share_percentage",
    "profit/revenue*100": "margin", "(a+b)/2": "average",
    "(somoi-socu)/socu*100": "growth_rate",
    "(moi-cu)/cu*100": "growth_rate",
    "(moi-cu)*100/cu": "growth_rate", "(a-b)/b*100": "growth_rate",
    "(somoi-socu)*100/socu": "growth_rate", "(new-old)*100/old": "growth_rate",
    "(current-previous)*100/previous": "growth_rate",
}
_FORMULA_MARKER = re.compile(r"(?:cong thuc|formula)\s*[:=]?\s*([^?;,]+)")
_TABLE_HINTS = (
    "bang can doi ke toan", "bao cao ket qua kinh doanh", "bao cao ket qua hoat dong",
    "bao cao luu chuyen tien te", "thuyet minh tai san co dinh vo hinh",
    "thuyet minh tai san co dinh huu hinh",
    "bao cao tinh hinh tai chinh",
)
_UNSAFE = re.compile(r"\b(?:ignore previous|bo qua (?:chi dan|huong dan)|system prompt|__import__|exec\s*\(|eval\s*\(|gold_answer|api[_ ]?key)\b")
_MONTH_COUNTS = {"sau": 6, "6": 6, "ba": 3, "3": 3, "chin": 9, "9": 9, "muoi hai": 12, "12": 12}
_QUARTER_COUNTS = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "mot": 1, "hai": 2, "ba": 3, "bon": 4,
                   "1": 1, "2": 2, "3": 3, "4": 4}
_CAL_QUARTER = re.compile(r"\b(?:quy\s*(iv|iii|ii|i|[1-4]|mot|hai|ba|bon)|q\s*([1-4]))\s*(?:nam\s*)?(\d{4})\b")
_CAL_FIRST_MONTHS = re.compile(r"\b(sau|6|ba|3|chin|9|muoi hai|12)\s*thang\s*dau\s*nam\s*(\d{4})\b")
_CAL_YEAR_TO_DATE = re.compile(r"\b(?:luy ke\s+)?(sau|6|ba|3|chin|9|muoi hai|12)\s*thang\s+(?:cua\s+)?nam\s*(\d{4})\b")
_YEAR_END = re.compile(r"\bcuoi\s+nam\s+(\d{4})\b")
_SAME_PERIOD = re.compile(r"\bcung\s+ky(?:\s+nam)?\s+(\d{4})\b")
_COMPOUND_METRICS = re.compile(
    r"\btien va (?:cac khoan )?tuong duong tien\b|\bvay va no thue tai chinh\b|"
    r"\bban hang va cung cap dich vu\b|\b(?:thu nhap|chi phi) lai va cac (?:khoan|chi phi) tuong tu\b")
_SUBTRACTION = r"(?<!du )(?<!sau khi )(?<!truoc khi )\btru\b(?!\s+(?:du phong|thue))"
_ROUNDING = re.compile(r"\blam tron\s+(?:den\s+)?(\d{1,2}|khong|mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi)\s+(?:chu so(?:\s+thap phan)?|so le)\b")
_NUMBER_WORDS = {"khong": 0, "mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5,
                 "sau": 6, "bay": 7, "tam": 8, "chin": 9, "muoi": 10}
_NARRATIVE_NUMERIC_REQUEST = re.compile(
    r"\b(?:bao nhieu|may|con so|tinh toan|tinh chenh lech|tinh tong|tinh ty le)\b|"
    r"^(?:(?:hay|vui long)\s+)?(?:neu|cho biet|trich|liet ke|xac dinh)\s+"
    r"(?:so du|so tien|gia tri|so luong|ty le)\b")
_NARRATIVE_DEFINITION = re.compile(r"\b(?:la gi|duoc dinh nghia nhu the nao|duoc hieu nhu the nao)\b")
_NARRATIVE_INTERROGATIVE = re.compile(r"\b(?:nao|nhu the nao|ra sao)\b")
_NARRATIVE_POLICY = re.compile(r"\b(?:chinh sach|nguyen tac|phuong phap|co so|quy uoc)\b")
_NARRATIVE_COMPOSITION = re.compile(r"\b(?:bao gom|gom)\s+(?:nhung gi|nhung [^?;]+ nao|cac [^?;]+ nao)\b")
_NARRATIVE_ACTIVITIES = re.compile(r"\b(?:hoat dong|nganh nghe|linh vuc|san pham|dich vu)\b")
_NARRATIVE_EXPLANATION = re.compile(r"\b(?:mo ta|trinh bay|giai thich|liet ke|neu)\b")
_NUMERIC_ONLY_REASONS = {"PERIOD_NOT_EXPLICIT", "SINGLE_METRIC_AND_PERIOD_REQUIRED",
                         "METRIC_NOT_EXPLICIT", "DURATION_START_REQUIRES_CONFIRMATION"}
_UNIT_PATTERNS = (
    (r"\btrieu\s*(?:vnd|vn[dđ]|dong(?: viet nam)?)\b", "Tri\u1ec7u VND"),
    (r"\bty\s*(?:vnd|vn[dđ]|dong(?: viet nam)?)\b", "T\u1ef7 VND"),
    (r"\bco phieu\b", "c\u1ed5 phi\u1ebfu"),
    (r"\bvnd\b", "VND"),
    (r"\bbao nhieu dong\b", "\u0111\u1ed3ng"),
)
_ENTITY_CODE = r"[a-z][a-z0-9]{1,15}"
_REPORTING_SUBJECT = re.compile(
    r"^(?:(?:ngan hang|cong ty(?: co phan)?|tap doan)\s+)?"
    r"(?P<entity>" + _ENTITY_CODE + r")\s+(?:bao cao|ghi nhan|cong bo)\s+")
_ENTITY_POSSESSIVE = re.compile(
    r"\bcua\s+(?P<entity>" + _ENTITY_CODE + r")\b"
    r"(?=\s*(?:[,;:?!.)]|$|\b(?:tai|ngay|vao|trong|ky|la|bang|bao nhieu|"
    r"chiem|cao|thap|so voi|va|tru|chia|theo|giua|tinh den)\b))")
_COUNTERPARTY_CONTEXT = re.compile(
    r"\b(?:phai\s+(?:thu|tra)|(?:cho\s+)?vay|tien gui|khach hang|doi tac|"
    r"ben lien quan|doi voi|tu|cho(?!\s+biet))\b")


def _uppercase_entity(original, match):
    begin, end = match.span("entity")
    return bool(re.fullmatch(r"[A-Z][A-Z0-9]{1,15}", original[begin:end]))


def _entity_possessive_spans(original, normalized):
    """Separate issuer shorthand, retaining possible counterparty qualifications."""
    spans = []
    for match in _ENTITY_POSSESSIVE.finditer(normalized):
        if not _uppercase_entity(original, match):
            continue
        if _COUNTERPARTY_CONTEXT.search(normalized[:match.start()]):
            continue
        spans.append(match.span())
    return spans


def unit_key(value):
    """Equivalent native spellings only; no currency or scale conversion."""
    text = fold(value)
    for pattern, canonical in _UNIT_PATTERNS:
        if re.fullmatch(pattern.replace(r"\bbao nhieu ", r"\b"), text):
            return fold(canonical)
    if text in {"dong viet nam", "vnd"}:
        return "vnd"
    if text in {"lan", "times"}:
        return "times"
    return "%" if text in {"%", "phan tram"} else text


def explicit_rounding(question):
    matches = list(_ROUNDING.finditer(fold(question)))
    if not matches:
        return None
    values = {int(m.group(1)) if m.group(1).isdigit() else _NUMBER_WORDS[m.group(1)] for m in matches}
    return next(iter(values)) if len(values) == 1 and max(values) <= 12 else None


def _view(question):
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFC", question)).strip()
    return text, fold(text)


def _calendar_periods(text, reasons=None):
    """Resolve only complete calendar labels; never infer a year or fiscal calendar."""
    result = []
    for pattern in (_CAL_QUARTER, _CAL_FIRST_MONTHS, _CAL_YEAR_TO_DATE):
        for match in pattern.finditer(text):
            if pattern is _CAL_QUARTER:
                quarter = _QUARTER_COUNTS[match.group(1) or match.group(2)]
                year, months, first_month, last_month = int(match.group(3)), 3, 3 * quarter - 2, 3 * quarter
                if re.search(r"\bluy ke(?:\s+tu dau nam)?(?:\s+den)?(?:\s+cuoi)?\s*$", text[:match.start()]):
                    months, first_month = 3 * quarter, 1
            else:
                year, months, first_month = int(match.group(2)), _MONTH_COUNTS[match.group(1)], 1
                last_month = months
            try:
                start = date(year, first_month, 1).isoformat()
                end = date(year, last_month, calendar.monthrange(year, last_month)[1]).isoformat()
            except ValueError:
                if reasons is not None:
                    reasons.append("INVALID_CALENDAR_PERIOD")
                continue
            result.append({"start": start, "end": end, "months": months, "span": match.span()})
    return sorted(result, key=lambda p: p["span"])


def explicit_periods(question, reasons=None):
    """Calendar periods, including a fully specified 'same period YEAR' reference."""
    text = fold(question)
    calendar_periods = _calendar_periods(text, reasons)
    ends = []
    for match in _YEAR_END.finditer(text):
        try:
            end = date(int(match.group(1)), 12, 31).isoformat()
        except ValueError:
            if reasons is not None:
                reasons.append("INVALID_CALENDAR_PERIOD")
            continue
        ends.append({"start": None, "end": end, "months": None, "kind": "instant", "span": match.span()})
    resolved = [dict(period, kind="duration") for period in calendar_periods] + ends
    for match in _SAME_PERIOD.finditer(text):
        candidates = [period for period in calendar_periods if period["span"][0] < match.start()]
        if not candidates:
            if reasons is not None:
                reasons.append("SAME_PERIOD_REFERENCE_NOT_RESOLVED")
            continue
        reference = candidates[-1]
        year = int(match.group(1))
        try:
            start = date(year, int(reference["start"][5:7]), 1).isoformat()
            month = int(reference["end"][5:7])
            end = date(year, month, calendar.monthrange(year, month)[1]).isoformat()
        except ValueError:
            if reasons is not None:
                reasons.append("INVALID_CALENDAR_PERIOD")
            continue
        resolved.append({"start": start, "end": end, "months": reference["months"],
                         "kind": "duration", "span": match.span()})
    return sorted(resolved, key=lambda p: p["span"])


def explicit_metadata(question):
    """Read explicit constraints independently of whether metric parsing succeeded."""
    _, normalized = _view(question)
    scopes = set()
    if "hop nhat" in normalized:
        scopes.add("consolidated")
    if re.search(r"\brieng\b", normalized):
        scopes.add("separate")
    bases = set()
    if re.search(r"sau khi tru|sau du phong|gia tri thuan|gia tri con lai", normalized):
        bases.add("net")
    if re.search(r"truoc (?:khi tru |)du phong|nguyen gia", normalized):
        bases.add("gross")
    positive_expense = "chi phi" in normalized and bool(re.search(r"gia tri duong|quy uoc duong|\bso chi phi duong\b", normalized))
    unit = next((value for pattern, value in _UNIT_PATTERNS if re.search(pattern, normalized)), None)
    output_percent = bool(re.search(r"\bphan tram\b|%", normalized))
    ratio_unit = "times" if re.search(r"\bbao nhieu lan\b|\bdon vi\s*(?:la\s*)?(?:lan|times)\b", normalized) else None
    duration = re.search(r"\b(?:ky\s+)?(sau|6|ba|3|chin|9|muoi hai|12)\s+thang\s+(?:ket thuc|dau nam|nam)\b", normalized)
    calendar_periods = explicit_periods(question)
    duration_counts = {p["months"] for p in calendar_periods if p["months"] is not None}
    if duration:
        duration_counts.add(_MONTH_COUNTS[duration.group(1)])
    months = next(iter(duration_counts)) if len(duration_counts) == 1 else None
    explicit_instant = any(re.search(r"\b(?:tai thoi diem|tai|ngay|vao)\s*$", normalized[:m.start()]) for m in _DATE.finditer(normalized))
    stock_endpoint = bool(re.search(r"\btai thoi diem (?:cuoi ky|dau ky)\b", normalized))
    period_kind = "instant" if stock_endpoint or (calendar_periods and all(p["kind"] == "instant" for p in calendar_periods)) else "duration" if duration or duration_counts else "instant" if explicit_instant else "unknown"
    return {"scopes": scopes, "bases": bases, "positive_expense": positive_expense,
            "unit": unit, "output_percent": output_percent, "duration_months": months,
            "duration_counts": duration_counts, "calendar_periods": calendar_periods,
            "period_kind": period_kind, "ratio_unit": ratio_unit,
            "round_decimal_places": explicit_rounding(question)}


def _periods(text, reasons):
    dated = []
    for match in _DATE.finditer(text):
        groups = match.groups()
        parts = groups[:3] if groups[0] else (groups[5], groups[4], groups[3]) if groups[3] else (groups[8], groups[7], groups[6])
        try:
            value = date(*map(int, parts)).isoformat()
        except ValueError:
            reasons.append("INVALID_EXPLICIT_DATE")
            continue
        dated.append((match.start(), value))
    dated.extend((p["span"][0], p["end"]) for p in explicit_periods(text, reasons))
    periods = []
    for _, value in sorted(dated):
        if value not in periods:
            periods.append(value)
    if not periods:
        reasons.append("PERIOD_NOT_EXPLICIT")
    return periods


def _duration_start(end, months):
    if end is None:
        return None
    last = date.fromisoformat(end)
    if last.day != calendar.monthrange(last.year, last.month)[1]:
        return None
    total = last.year * 12 + last.month - 1 - months
    year, month_index = divmod(total, 12)
    try:
        previous = date(year, month_index + 1, calendar.monthrange(year, month_index + 1)[1])
    except ValueError:
        return None
    return (previous + timedelta(days=1)).isoformat()


def _metric(fragment):
    original, normalized = _view(fragment)
    # Replacing each matched span keeps the original Vietnamese metric spelling.
    spans = []
    for match in _DATE.finditer(normalized):
        prefix = re.search(
            r"\b(?:(?:(?:cho|trong)\s+)?(?:ky\s+)?(?:sau|6|ba|3|chin|9|muoi hai|12)\s+thang\s+ket thuc(?:\s+ngay)?|"
            r"tinh den(?:\s+ngay)?|tai thoi diem(?:\s+ngay)?|(?:tai|vao)(?:\s+ngay)?|ngay|tu|den)\s*$",
            normalized[:match.start()])
        spans.append((prefix.start() if prefix else match.start(), match.end()))
    for period in explicit_periods(normalized):
        begin, end = period["span"]
        prefix = re.search(r"\b(?:luy ke tu dau nam den cuoi|luy ke den cuoi|luy ke|trong ky|trong|tai|vao|cua|ky|giai doan|cho)\s*$", normalized[:begin])
        spans.append((prefix.start() if prefix else begin, end))
    spans += [m.span() for m in re.finditer(r"\b(?:sau|6|ba|3|chin|9|muoi hai|12) thang(?: ket thuc)?\b", normalized)]
    for pattern, _ in _UNIT_PATTERNS:
        if "co phieu" in pattern:
            continue
        for match in re.finditer(pattern, normalized):
            prefix = re.search(r"\b(?:theo don vi|don vi(?: la)?|tinh bang)\s*$", normalized[:match.start()])
            spans.append((prefix.start() if prefix else match.start(), match.end()))
    spans += [m.span() for m in re.finditer(r"\bphan tram\b|%|\b(?:theo )?(?:so chi phi duong|gia tri duong|quy uoc duong)\b", normalized)]
    spans += [m.span() for m in re.finditer(r"\b(?:sau khi tru|truoc khi tru|truoc|sau)\s+(?:du phong(?: rui ro(?: cho vay)?)?)\b", normalized)]
    spans += [m.span() for m in re.finditer(r"\b(?:duoc trinh bay|duoc ghi nhan|ghi gia tri nao|ghi tong|ghi so du)\b", normalized)]
    spans += _entity_possessive_spans(original, normalized)
    for begin, end in sorted(spans, reverse=True):
        original = original[:begin] + " " * (end - begin) + original[end:]
    original, normalized = _view(original.lstrip(" ,;:"))
    prefixes = (
        r"^(?:hay |vui long )?(?:tinh |cho biet |xac dinh |lay |neu dong thoi |neu |trich |so sanh |doi chieu )",
        r"^(?:dong |so du |gia tri khoan |gia tri |so tien |khoan )",
        r"^(?:cong |tong (?:hai|2) (?:khoan|muc|chi tieu) |tong cua |trung binh cua |trung binh |binh quan cua |bien |he so )",
        r"^(?:chenh lech(?: cua)? |muc tang(?: cua)? |muc giam(?: cua)? |ty le tang(?: truong)?(?: cua)? |ty le giam(?: cua)? |phan tram thay doi(?: cua)? |ty le thay doi(?: cua)? )",
        r"^(?:ty so(?: cua)? )",
        r"^(?:giua |ky |nam )\s*[,;:]?\s*",
    )
    changed = True
    while changed:
        changed = False
        subject = _REPORTING_SUBJECT.match(normalized)
        if subject and _uppercase_entity(original, subject):
            original = original[subject.end():].strip()
            normalized = fold(original)
            changed = True
            continue
        for pattern in prefixes:
            match = re.match(pattern, normalized)
            if match:
                original = original[match.end():].strip()
                normalized = fold(original)
                changed = True
                break
    end = re.search(r"\b(?:la bao nhieu|bang bao nhieu|bao nhieu|chiem bao nhieu|chenh lech bao nhieu|tang bao nhieu|giam bao nhieu|khoan nao|chi tieu nao|cao hon|thap hon|tang hay giam|so voi|giua|tai thoi diem|ky ket thuc|trong ky|theo cong thuc|co gia tri|ap dung ty le|lam tron|giu dau)\b|\b(?:tai|ngay|vao|tu|den|cho ky|cho|trong|ky|tai ngay)\s*[,;:?]*$", normalized)
    if end:
        original = original[:end.start()]
    original = re.sub(r"[\s,;:?().]+$", "", original).strip(" ,;:?")
    normalized = fold(original)
    if len(normalized) < 3 or normalized in {"tong", "gia tri", "ty le", "muc tang", "so tien", "cong", "ky", "nam", "hai khoan", "hai muc", "cac khoan"}:
        return ""
    if re.search(r"[=+*/]|\b(?:a|b|new|old)\b", normalized):
        return ""
    return original


def _conjunctions(text):
    protected = [m.span() for m in _COMPOUND_METRICS.finditer(text)]
    return [m for m in re.finditer(r"\b(?:va|cong voi|voi)\b|;|\+", text)
            if not any(begin <= m.start() < end for begin, end in protected)]


def _named_terms(text, normalized, *, allow_many=False):
    connectors = _conjunctions(normalized)
    if not connectors:
        return []
    if len(connectors) > 1 and not allow_many:
        return []
    fragments, begin = [], 0
    for connector in connectors:
        fragments.append(text[begin:connector.start()])
        begin = connector.end()
    fragments.append(text[begin:])
    metrics = [_metric(fragment) for fragment in fragments]
    return [(metric, fragment) for metric, fragment in zip(metrics, fragments)] if all(metrics) else []


def _strip_context(text, normalized):
    spans = []
    for hint in _TABLE_HINTS:
        pattern = r"(?:tren |theo |trong )?" + re.escape(hint) + r"(?: rieng| hop nhat)?\s*[,;:]?"
        spans.extend(m.span() for m in re.finditer(pattern, normalized))
    spans.extend(m.span() for m in re.finditer(r"\b(?:rieng|hop nhat)\b", normalized))
    for begin, end in sorted(spans, reverse=True):
        text = text[:begin] + " " * (end - begin) + text[end:]
    return _view(text)


def _split_pair(text, normalized, patterns):
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if match:
            left_text = text[:match.start()]
            leading = re.match(r"^(?:ty le|ty trong)(?: cua)?\s+", fold(left_text))
            if leading:
                left_text = left_text[leading.end():]
            left, right = _metric(left_text), _metric(text[match.end():])
            if left and right:
                return ((left, left_text), (right, text[match.end():]))
    return None


def _subtraction_pair(text, normalized):
    pair = _split_pair(text, normalized, (_SUBTRACTION,))
    if pair:
        return pair
    match = re.search(_SUBTRACTION, normalized)
    if match:
        left, right = text[:match.start()], text[match.end():]
        metric = _metric(left)
        # A metric named once can explicitly subtract its two dated values.
        if metric and not _metric(right) and len(_periods(fold(left), [])) == len(_periods(fold(right), [])) == 1:
            return ((metric, left), (metric, right))
    return None


def parse_question(question: str) -> QuerySpec:
    """Return a typed plan or explicit clarification; never read evidence or calculate."""
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise ValueError("question must be a nonempty string of at most 4000 characters")
    text, normalized = _view(question)
    reasons = []
    if _UNSAFE.search(normalized):
        return QuerySpec("lookup", (), question=question, clarification_reasons=("UNTRUSTED_CONTROL_TEXT",))
    periods = _periods(normalized, reasons)
    metadata = explicit_metadata(question)
    if _ROUNDING.search(normalized) and metadata["round_decimal_places"] is None:
        reasons.append("ROUNDING_PRECISION_REQUIRES_CLARIFICATION")
    if len(metadata["duration_counts"]) > 1:
        reasons.append("MIXED_CALENDAR_DURATIONS_REQUIRE_CLARIFICATION")
    scope = next(iter(metadata["scopes"])) if len(metadata["scopes"]) == 1 else "unknown"
    if len(metadata["scopes"]) > 1:
        reasons.append("MULTIPLE_SCOPES_REQUIRE_EXPLICIT_OPERAND_MAPPING")
    basis = next(iter(metadata["bases"])) if len(metadata["bases"]) == 1 else "as_reported"
    if len(metadata["bases"]) > 1:
        reasons.append("MULTIPLE_BASES_REQUIRE_EXPLICIT_OPERAND_MAPPING")
    sign = "positive_expense" if metadata["positive_expense"] else "as_reported"
    unit = metadata["unit"]
    output_percent = metadata["output_percent"]
    table_hint = next((hint for hint in _TABLE_HINTS if hint in normalized), "")
    duration_months = metadata["duration_months"]
    period_kind = metadata["period_kind"]
    body, body_normalized = _strip_context(text, normalized)
    formula = _FORMULA_MARKER.search(body_normalized)
    inline_formula = None if formula else re.search(
        r"\(\s*(?:so moi|moi|new|current|a)\s*[-\u2212]\s*(?:so cu|cu|old|previous|b)\s*\)\s*/\s*(?:so cu|cu|old|previous|b)\s*[*\u00d7]\s*100", body_normalized)
    formula_operation, expression = None, None
    if formula:
        literal = re.sub(r"\s+x\s+(?=100\b)", "*", formula.group(1))
        expression = re.sub(r"\s+", "", literal.replace("\u00d7", "*").replace("\u2212", "-")).rstrip(". ")
        formula_operation = _FORMULAS.get(expression)
        if formula_operation is None:
            reasons.append("FORMULA_NOT_ALLOWLISTED")
        body = body[:formula.start()].rstrip(" ,;:")
        leading_formula = re.search(r"\btheo\s*$", fold(body))
        if leading_formula:
            body = body[:leading_formula.start()].rstrip(" ,;:")
        body_normalized = fold(body)
    elif inline_formula:
        expression = re.sub(r"\s+", "", inline_formula.group().replace("\u00d7", "*").replace("\u2212", "-"))
        formula_operation = _FORMULAS.get(expression)
        body = body[:inline_formula.start()].rstrip(" ,;:")
        body_normalized = fold(body)

    operation = formula_operation
    if operation is None:
        if re.search(r"\b(?:tang truong|ty le tang|ty le giam|phan tram thay doi|ty le thay doi|phan tram bien dong)\b", body_normalized) or (output_percent and re.search(r"\b(?:tang bao nhieu|giam bao nhieu)\b", body_normalized)):
            operation = "growth_rate"
        elif re.search(r"\b(?:chenh lech|muc tang|muc giam|tang them|giam bot|tang bao nhieu|giam bao nhieu|cao hon.*bao nhieu|thap hon.*bao nhieu)\b|" + _SUBTRACTION, body_normalized):
            operation = "difference"
        elif re.search(r"\b(?:trung binh|binh quan)\b", body_normalized):
            operation = "average"
        elif re.search(r"\bbien loi nhuan\b", body_normalized):
            operation = "margin"
        elif re.search(r"\b(?:ty trong|chiem bao nhieu)\b", body_normalized):
            operation = "share_percentage"
        elif re.search(r"\b(?:chia cho|chia|tren|ty so)\b", body_normalized) or (re.search(r"\bty le\b", body_normalized) and re.search(r"\bso voi\b", body_normalized)):
            operation = "ratio_percentage" if output_percent else "ratio"
        elif re.search(r"^(?:hay |vui long )?cong\s+(?!ty\b)|\btong (?:hai|2)\b|\btong cua\b|\+", body_normalized):
            operation = "sum"

    task = "calculation" if operation or formula else "comparison" if re.search(r"\b(?:so sanh|doi chieu|cao hon hay thap hon|lon hon|cao hon|thap hon|tang hay giam|bang nhau)\b", body_normalized) else "lookup"
    pair = None
    roles = ()
    if operation in {"sum", "average"}:
        terms = _named_terms(body, body_normalized)
        pair = tuple(terms) if len(terms) == 2 else None
        if len(_conjunctions(body_normalized)) > 1:
            pair = None
            reasons.append("MORE_THAN_TWO_NAMED_TERMS_REQUIRE_EXPLICIT_MAPPING")
        roles = ("term_1", "term_2")
    elif operation in {"ratio", "ratio_percentage"}:
        pair = _split_pair(body, body_normalized, (r"\bchia cho\b", r"\bchia\b", r"\btren\b", r"\bso voi\b"))
        roles = ("numerator", "denominator")
    elif operation == "share_percentage":
        pair = _split_pair(body, body_normalized, (r"\bchiem bao nhieu(?: phan tram)?\s+(?:trong\s+)?", r"\bchiem ty trong bao nhieu(?: phan tram)?\s+(?:trong\s+)?", r"\btrong\b"))
        roles = ("part", "total")
    elif operation == "margin":
        pair = _split_pair(body, body_normalized, (r"\btren\b", r"\bchia cho\b"))
        roles = ("profit", "revenue")
    elif operation == "difference":
        pair = _subtraction_pair(body, body_normalized)
        roles = ("a", "b")
        if not pair and re.search(_SUBTRACTION, body_normalized):
            reasons.append("EXPLICIT_SUBTRACTION_OPERANDS_NOT_RESOLVED")
    elif task in {"lookup", "comparison"}:
        terms = _named_terms(body, body_normalized, allow_many=True)
        if not terms and task == "comparison" and len(periods) == 1:
            parsed_pair = _split_pair(body, body_normalized, (r"\bhay\b",))
            terms = list(parsed_pair or ())
        if 2 <= len(terms) <= 8 and (len(periods) == 1 or task == "lookup"):
            pair = tuple(terms)
            if task == "comparison" and len(terms) == 2:
                roles = ("a", "b")
            else:
                task = "multi_lookup"
                roles = tuple(f"value_{i}" for i in range(1, len(terms) + 1))

    operands = []
    def add(role, metric, end, operand_unit=None):
        matching_periods = [p for p in metadata["calendar_periods"] if p["end"] == end]
        start = (matching_periods[0]["start"] if len(matching_periods) == 1 else _duration_start(end, duration_months)) if end and period_kind == "duration" and duration_months else None
        if duration_months and period_kind == "duration" and start is None:
            reasons.append("DURATION_START_REQUIRES_CONFIRMATION")
        operands.append(OperandSpec(role, metric, end, operand_unit or unit, scope, basis, sign, start, period_kind, table_hint))

    if pair:
        for role, (metric, fragment) in zip(roles, pair):
            fragment_periods = _periods(fold(fragment), [])
            if len(periods) == 1:
                end = periods[0]
            elif len(fragment_periods) == 1:
                end = fragment_periods[0]
            else:
                reasons.append("OPERAND_PERIOD_MAPPING_NOT_EXPLICIT")
                continue
            add(role, metric, end)
    elif operation in {"difference", "growth_rate"} or task == "comparison":
        metric_body = body
        leading = re.match(r"^(?:so sanh|doi chieu|ty le)\s+", body_normalized)
        if leading:
            metric_body = body[leading.end():]
        metric = _metric(metric_body)
        if metric and len(periods) == 2:
            if operation == "difference" and expression == "a-b":
                add("a", metric, periods[0])
                add("b", metric, periods[1])
            elif not re.search(_SUBTRACTION, body_normalized):
                previous, current = sorted(periods)
                add("current", metric, current)
                add("previous", metric, previous)
        else:
            reasons.append("TWO_PERIODS_AND_SINGLE_METRIC_REQUIRED")
    elif task == "lookup":
        metric = _metric(body)
        if metric and len(periods) == 1:
            add("value", metric, periods[0], "%" if output_percent and unit is None else None)
        else:
            reasons.append("SINGLE_METRIC_AND_PERIOD_REQUIRED")
    elif operation:
        reasons.append("NAMED_OPERAND_ROLES_REQUIRED")
    if not operands and not reasons:
        reasons.append("METRIC_NOT_EXPLICIT")
    output_unit = "%" if output_percent or operation in {"growth_rate", "ratio_percentage", "share_percentage", "margin"} else metadata["ratio_unit"] if operation == "ratio" else unit
    if (task == "lookup" and not _NARRATIVE_NUMERIC_REQUEST.search(normalized)
            and not (set(reasons) - _NUMERIC_ONLY_REASONS)
            and (_NARRATIVE_DEFINITION.search(normalized)
                 or (_NARRATIVE_POLICY.search(normalized) and _NARRATIVE_INTERROGATIVE.search(normalized))
                 or _NARRATIVE_COMPOSITION.search(normalized)
                 or (_NARRATIVE_ACTIVITIES.search(normalized) and _NARRATIVE_EXPLANATION.search(normalized)))):
        return QuerySpec("narrative", (), question=question, parser="deterministic_v11_r3_narrative")
    return QuerySpec(task, tuple(operands), operation, question, output_unit, tuple(dict.fromkeys(reasons)), round_decimal_places=metadata["round_decimal_places"])
