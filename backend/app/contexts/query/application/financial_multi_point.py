"""Bind explicit multi-step financial questions to certified report cells."""

import re
from collections.abc import Mapping, Sequence
from calendar import monthrange
from datetime import date
from decimal import Decimal, localcontext

from app.contexts.query.application.financial_accounting_intent import has_extra_financial_requirement
from app.contexts.query.application.query_plan import FINANCIAL_TWO_PERIOD_FORMULAS, QueryPlan, QueryTask
from app.integrations.financial_balance_contribution import balance_contribution_intent, evaluate_balance_contribution
from app.integrations.financial_report_selection import fold, has_requested_scope

INVENTORY = "inventory_net"
RECEIVABLES = "Các khoản phải thu ngắn hạn"
CURRENT_ASSETS = "Tài sản ngắn hạn"
CURRENT_LIABILITIES = "Nợ ngắn hạn"
REVENUE = "Doanh thu thuần"
PROFIT = "Lợi nhuận sau thuế"
GROSS_LOANS = "Cho vay khách hàng trước dự phòng"
DEPOSITS = "Tiền gửi của khách hàng"
REPORT_METRICS = {
    "combined_asset_share": (INVENTORY, RECEIVABLES, CURRENT_ASSETS),
    "growth_and_margin": (REVENUE, PROFIT),
    "deposit_loan_ratio": (GROSS_LOANS, DEPOSITS),
    "liquidity_and_working_capital": (CURRENT_ASSETS, CURRENT_LIABILITIES),
}
_QUARTER = re.compile(r"\bquy\s*(iv|iii|ii|i|[1-4])(?:\s*[/ -]?\s*(?:nam )?(20\d{2}))?\b")
_ENDS_OF_MONTH = re.compile(r"\bcuoi thang (\d{1,2})(?:\s*[/ -]\s*(20\d{2}))?\b")
_EXACT_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b")
_YEAR_TO_DATE = re.compile(r"\bluy ke (?:0?([1-9]|1[0-2])) thang\b")
_CURRENT_RATIO = re.compile(r"\b(?:he so thanh toan hien hanh|cu (?:1|mot) dong no ngan han)\b")
_WORKING_CAPITAL = re.compile(r"\b(?:von luu dong rong|tai san ngan han tru no ngan han)\b")
_ADDEND_BOUNDARY = re.compile(r"[.!?;\n]\s*(?:ngoai ra|them nua|ben canh do)\b\s*[:,]?\s*")
_SAME_DATES = re.compile(r"\b(?:moi|tung|hai|ca hai) moc\b")
_QUARTER_NUMBER = {"i": 1, "ii": 2, "iii": 3, "iv": 4}
_UNSUPPORTED_RESTRICTION = re.compile(
    r"\b(?:khong lay|khong gom|loai tru|chi tinh rieng|khong tinh|tren web|kho tin|tin tuc|"
    r"du bao|gia dong cua|thuyet minh|kiem toan|soat xet|dieu chinh|ngoai te|usd|"
    r"toi thieu|toi da)\b"
)


def _month_end(year, month):
    return date(year, month, monthrange(year, month)[1])


def _requested_quarter(words, year):
    quarters = {_QUARTER_NUMBER.get(value) or int(value) for value, explicit in _QUARTER.findall(words)
                if not explicit or int(explicit) == year}
    explicit_range = re.search(r"\bthang (\d{1,2}) den (?:het )?thang (\d{1,2})\b", words)
    if explicit_range:
        start, end = map(int, explicit_range.groups())
        if end not in {3, 6, 9, 12} or start + 2 != end:
            return None
        quarters.add(end // 3)
    if len(quarters) != 1:
        return None
    [quarter] = quarters
    return date(year, quarter * 3 - 2, 1), _month_end(year, quarter * 3)


def _ratio_intent(words):
    return bool(re.search(r"\b(?:ty le|ty trong|chiem|bao nhieu phan tram|phan tram)\b", words))


def _liquidity_dates(words, months, quarter):
    if not (_CURRENT_RATIO.search(words) and _WORKING_CAPITAL.search(words)
            and re.search(r"\b(?:tang|giam|chenh|thay doi|bien dong)\b", words)):
        return None
    try:
        exact = {date(int(year), int(month), int(day)) for day, month, year in _EXACT_DATE.findall(words)}
        month_ends = {_month_end(year, month) for month, year in months}
    except ValueError:
        return None
    if len(exact) == 2 and month_ends <= exact:
        current, prior = sorted(exact, reverse=True)
        if quarter is None or current == quarter[1]:
            return [current, prior]
    if not exact and quarter and "dau nam" in words and month_ends <= {quarter[1]}:
        return [quarter[1]]
    return None


def _recognized_breakdown(words, year):
    months = {(int(month), int(y) if y else year) for month, y in _ENDS_OF_MONTH.findall(words)}
    if (
        len(months) == 2 and all(1 <= month <= 12 for month, _ in months)
        and all(term in words for term in ("hang ton kho", "phai thu ngan han", "tai san ngan han"))
        and re.search(r"\b(?:gop|cong|tong)\b", words) and _ratio_intent(words)
        and "diem phan tram" in words
    ):
        return "combined_asset_share", sorted(
            (_month_end(y, month) for month, y in months), reverse=True,
        )
    quarter = _requested_quarter(words, year)
    ytd_months = {int(month) for month in _YEAR_TO_DATE.findall(words)}
    growth_period = quarter if "luy ke" not in words else None
    if len(ytd_months) == 1 and quarter is None and not _QUARTER.search(words):
        [month] = ytd_months
        growth_period = date(year, 1, 1), _month_end(year, month)
    if (
        growth_period and not months and not _EXACT_DATE.search(words)
        and not re.search(r"\b(?:ca nam|quy truoc|ky lien truoc)\b", words)
        and all(term in words for term in ("doanh thu thuan", "phan tram"))
        and re.search(r"\b(?:lai|loi nhuan) sau thue\b", words)
        and re.search(r"\bcung (?:quy|ky)(?: nam)? truoc\b", words)
        and re.search(r"\b(?:bien (?:lai|loi nhuan) rong|(?:moi|cu) (?:100|mot tram) dong doanh thu)\b", words)
    ):
        start, end = growth_period
        other_quarters = {(label, int(explicit)) for label, explicit in _QUARTER.findall(words) if explicit}
        if all(int(_QUARTER_NUMBER.get(label) or label) * 3 == end.month and explicit in {year, year - 1}
               for label, explicit in other_quarters):
            return "growth_and_margin", [growth_period, (start.replace(year=year - 1), _month_end(year - 1, end.month))]
    if (
        re.search(r"\b(?:moi|cu) (?:100|mot tram) dong tien gui (?:cua )?khach hang\b", words)
        and re.search(r"\b(?:du no )?cho vay khach hang (?:truoc|chua tru) du phong\b", words)
        and len(months) == 1 and "diem phan tram" in words
        and (prior := re.search(r"\bcuoi nam (20\d{2})\b", words))
    ):
        [(month, y)] = months
        if 1 <= month <= 12 and int(prior[1]) < y:
            return "deposit_loan_ratio", [_month_end(y, month), date(int(prior[1]), 12, 31)]
    if dates := _liquidity_dates(words, months, quarter):
        return "liquidity_and_working_capital", dates
    return None


def _opening_date(document, end):
    dates = set(document.get("instant_dates", ()))
    opening = date(end.year, 1, 1)
    preceding = date(end.year - 1, 12, 31)
    return next((day for day in (opening, preceding) if day.isoformat() in dates), None)


def _edition_end(document):
    return document.get("edition_end") or (document.get("report_period") or {}).get("end")


def _entity_and_reports(words, context):
    entities = [
        row for row in context.get("entities", [])
        if row.get("ticker") and "financial" in row.get("services", [])
        and any(re.search(rf"(?<!\w){re.escape(fold(alias))}(?!\w)", words)
                for alias in (row["ticker"], *row.get("aliases", [])) if isinstance(alias, str) and alias.strip())
    ]
    if len(entities) != 1:
        return None, []
    [entity] = entities
    documents = [doc for doc in context.get("documents", []) if doc.get("ticker") == entity["ticker"]]
    scope_words = re.sub(r"\brieng (?=(?:ba|3) thang\b)", "", words)
    explicit = {scope for scope in ("separate", "consolidated", "combined")
                if has_requested_scope(scope_words, scope=scope)}
    if re.search(r"\b(?:ca nhom|toan nhom|ca tap doan)\b", words):
        explicit.add("consolidated")
    if not explicit and re.search(r"\brieng\b (?!quy|thang|nam|ky|cot|dong|phan|muc)", scope_words):
        explicit.add("separate")
    if len(explicit) > 1:
        return None, []
    return entity, [doc for doc in documents if not explicit or doc.get("scope") in explicit]


def bind_multi_point_financial(question: str, context: Mapping) -> QueryPlan | None:
    """Prefer typed local planning only when the requested operations and report are clear."""
    if context.get("selected_report") or len(question) > 1600:
        return None
    words = fold(question)
    if _UNSUPPORTED_RESTRICTION.search(words) or has_extra_financial_requirement(question):
        return None
    years = {int(year) for year in re.findall(r"\b20\d{2}\b", words)}
    if not 1 <= len(years) <= 2:
        return None
    recognized = _recognized_breakdown(words, max(years))
    if recognized:
        formula, periods = recognized
        metrics = REPORT_METRICS[formula]
    else:
        recognized = balance_contribution_intent(question)
        if not recognized:
            return None
        formula, metrics, end = recognized
        periods = [end]
    if any(period is None for period in periods):
        return None
    current = periods[0][-1] if isinstance(periods[0], tuple) else periods[0]
    entity, documents = _entity_and_reports(words, context)
    if not entity:
        return None
    matches = [doc for doc in documents if _edition_end(doc) == current.isoformat()]
    if len(matches) != 1:
        return None
    [document] = matches
    if len(periods) == 1:
        if not (opening := _opening_date(document, current)):
            return None
        periods.append(opening)
    if formula == "liquidity_and_working_capital" and periods[1].isoformat() not in document.get("instant_dates", ()):
        return None
    if formula == "combined_asset_share":
        earlier = [doc for doc in documents if _edition_end(doc) == periods[1].isoformat()
                   and doc.get("scope") == document.get("scope")]
        if len(earlier) != 1:
            return None
    scope = document.get("scope") or "unspecified"
    intervals = [{"start": span[0], "end": span[1]} if isinstance(span, tuple) else {"date": span}
                 for span in periods]
    ticker = entity["ticker"]
    task = QueryTask(
        task_id="financial_breakdown", service="financial", operation="calculate",
        interpreted_question=question,
        entities=[{"mention": ticker, "ticker": ticker, "entity_id": entity["id"], "provenance": "explicit_user"}],
        metrics=list(metrics), parameters={"formula": formula, "operands": list(metrics)},
        constraints={"scope": scope, "document_id": None if formula == "combined_asset_share" else document["id"]},
        time_scope={"kind": "comparison", "intervals": intervals},
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def split_financial_breakdown_addendum(question: str, context: Mapping) -> tuple[QueryPlan, str] | None:
    """Give a same-report, same-date addition its own planning budget."""
    boundaries = list(_ADDEND_BOUNDARY.finditer(fold(question)))
    if len(boundaries) != 1 or len(fold(question)) != len(question):
        return None
    [boundary] = boundaries
    extra = question[boundary.end():].strip()
    extra_words = fold(extra)
    if (not _SAME_DATES.search(extra_words) or has_extra_financial_requirement(extra)
            or re.search(r"\b(?:ket qua|chenh lech do|so tren|tang do|giam do|20\d{2})\b", extra_words)
            or _UNSUPPORTED_RESTRICTION.search(extra_words)):
        return None
    main = bind_multi_point_financial(question[:boundary.start() + 1], context)
    if main is None:
        return None
    [task] = main.tasks
    entity, _ = _entity_and_reports(fold(question), context)
    if not entity or entity["ticker"] != task.entities[0].ticker or has_requested_scope(extra):
        return None
    selected = next((doc for doc in context.get("documents", []) if doc.get("id") == task.constraints.document_id), None)
    periods = task.time_scope.intervals
    if not selected or not all(span.date for span in periods) or not selected.get("title"):
        return None
    days = " và ".join(f"{span.date:%d/%m/%Y}" for span in reversed(periods))
    return main, f"Theo {selected['title']}, tính riêng cho từng ngày {days}. {extra}"


def attach_financial_addendum(question: str, primary: QueryPlan, extra: QueryPlan) -> QueryPlan | None:
    """Preserve the original verified report binding and require both requested dates."""
    [main] = primary.tasks
    dates = {span.date for span in main.time_scope.intervals}
    if extra.action != "execute" or len(extra.tasks) > 3 or extra.services != ["financial"]:
        return None
    prepared, observed = [], set()
    for task in extra.tasks:
        if (task.operation != "calculate" or task.depends_on or len(task.entities) != 1
                or task.entities[0].ticker != main.entities[0].ticker
                or task.constraints.scope not in {"unspecified", main.constraints.scope}
                or task.constraints.document_id not in {None, main.constraints.document_id}):
            return None
        scope = task.time_scope
        if task.expression:
            selected = {leaf.time_scope.date for leaf in task.expression.inputs}
            if len(selected) != 1:
                return None
        elif task.parameters.formula in FINANCIAL_TWO_PERIOD_FORMULAS:
            selected = {span.date for span in scope.intervals}
        else:
            selected = {scope.date}
        if not selected or not selected <= dates:
            return None
        observed.update(selected)
        prepared.append(task.model_copy(update={"constraints": task.constraints.model_copy(update={
            "scope": main.constraints.scope, "document_id": main.constraints.document_id,
        })}))
    if observed != dates or any(task.task_id == main.task_id for task in prepared):
        return None
    return QueryPlan(original_question=question, action="execute", tasks=[main, *prepared])


def breakdown_constraint(formula, metric):
    table = "income_statement" if formula == "growth_and_margin" else "statement_of_financial_position"
    code = {REVENUE: "10", PROFIT: "60"} if formula == "growth_and_margin" else {
        INVENTORY: "140", RECEIVABLES: "130", CURRENT_ASSETS: "100", CURRENT_LIABILITIES: "310",
        "Nợ dài hạn": "330", "Tổng nợ phải trả": "300", "Nợ phải trả": "300",
    }
    return table, code.get(metric)


def _display(number, places=0):
    return f"{number:,.{places}f}".translate(str.maketrans(",.", ".,"))


def _change(number, unit, places=0):
    if not number:
        return "không đổi"
    return f"{'tăng' if number > 0 else 'giảm'} {_display(abs(number), places)}{unit}"


def evaluate_multi_point(formula: str, proofs: Sequence[Mapping]) -> tuple[list[str], dict] | None:
    """Evaluate the complete request using only verified periods and inputs."""
    if formula in {"reconcile_component_changes", "change_contribution"}:
        return evaluate_balance_contribution(formula, proofs)
    scale = {"vnd": Decimal(1), "million_vnd": Decimal(1000000)}
    if len(proofs) != 2 * len(REPORT_METRICS[formula]) or any(proof["unit"] not in scale for proof in proofs):
        return None
    measures = {tuple(proof[key] for key in ("ticker", "scope")) for proof in proofs}
    editions = {tuple(proof[key] for key in ("document_id", "document_sha256")) for proof in proofs}
    if len(measures) != 1 or len(editions) != (2 if formula == "combined_asset_share" else 1):
        return None
    if len({(proof["document_id"], proof["source_id"]) for proof in proofs}) != len(proofs):
        return None
    periods = [
        {(proof.get("period_start"), proof["day"], proof["document_id"]) for proof in proofs[index::2]}
        for index in (0, 1)
    ]
    if any(len(period) != 1 for period in periods) or proofs[0]["day"] <= proofs[1]["day"]:
        return None
    with localcontext() as arithmetic:
        arithmetic.prec = 60
        results = [Decimal(proof["value"]) * scale[proof["unit"]] for proof in proofs]
        current, previous = results[0::2], results[1::2]
        days = [date.fromisoformat(proofs[index]["day"]).strftime("%d/%m/%Y") for index in (1, 0)]
        if formula == "combined_asset_share":
            if min(current[2], previous[2]) <= 0:
                return None
            old, new = ((a + b) / total * 100 for a, b, total in (previous, current))
            change = new - old
            line = (f"Hàng tồn kho và phải thu ngắn hạn chiếm {_display(old, 2)}% tài sản ngắn hạn ngày "
                    f"{days[0]} và {_display(new, 2)}% ngày {days[1]}, {_change(change, ' điểm phần trăm', 2)}.")
            values = {"prior_share": old, "current_share": new, "difference_pp": change}
        elif formula == "growth_and_margin":
            if min(current[0], *previous) <= 0:
                return None
            revenue, profit = ((a / b - 1) * 100 for a, b in zip(current, previous, strict=True))
            old, new = (profit / sales * 100 for sales, profit in (previous, current))
            line = (f"Doanh thu thuần {_change(revenue, '%', 2)} và lãi sau thuế {_change(profit, '%', 2)}. "
                    f"Lãi sau thuế trên mỗi 100 đồng doanh thu là {_display(new, 2)} đồng so với "
                    f"{_display(old, 2)} đồng cùng kỳ, {_change(new - old, ' điểm phần trăm', 2)}.")
            values = {"revenue_growth": revenue, "profit_growth": profit, "prior_margin": old,
                      "current_margin": new, "difference_pp": new - old}
        elif formula == "deposit_loan_ratio":
            if min(current[1], previous[1]) <= 0:
                return None
            old, new = (loans / deposits * 100 for loans, deposits in (previous, current))
            change = new - old
            line = (f"Cứ 100 đồng tiền gửi khách hàng, dư nợ trước dự phòng là {_display(old, 2)} đồng ngày "
                    f"{days[0]} và {_display(new, 2)} đồng ngày {days[1]}, {_change(change, ' điểm phần trăm', 2)}.")
            values = {"prior_ratio": old, "current_ratio": new, "difference_pp": change}
        else:
            if min(current[1], previous[1]) <= 0:
                return None
            old, new = (assets / debt for assets, debt in (previous, current))
            change = (current[0] - current[1]) - (previous[0] - previous[1])
            line = (f"Cứ 1 đồng nợ ngắn hạn, doanh nghiệp có {_display(old, 2)} đồng tài sản ngắn hạn ngày "
                    f"{days[0]} và {_display(new, 2)} đồng ngày {days[1]}. "
                    f"Tài sản ngắn hạn trừ nợ ngắn hạn {_change(change, ' đồng')}.")
            values = {"prior_current_ratio": old, "current_ratio": new, "working_capital_change_vnd": change}
        return [line], {"formula": formula, "results": {key: str(value) for key, value in values.items()}}
