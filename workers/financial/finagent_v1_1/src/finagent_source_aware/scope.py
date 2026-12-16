"""Conservative scope checks over the already admitted Top5 and canonical sources."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import date
import html
import json
import re
import unicodedata


VERSION = "source_scope_v1"
SOURCE_SCOPE_GUIDANCE = """+Đối chiếu phạm vi của từng số với yêu cầu. Phần source_scope_annotations chỉ
diễn giải các chứng cứ nguồn đã có trong input; ID và quote chỉ dùng để kiểm
phạm vi. Không dùng tổng của bảng chỉ gồm ngoại tệ/vàng như tổng toàn báo
cáo, không dùng một khu vực/cột như tổng toàn bộ, và không dùng tổng loại
trừ dự phòng như tổng trên bảng cân đối. Đơn vị trình bày VND không có
nghĩa là bảng đã bao gồm các số dư bằng VND. Ngày phải thuộc đúng ô, không
gán lại giá trị kỳ trước cho kỳ này. Có thể dùng nguồn khác nếu chứng minh
cùng chỉ tiêu, phạm vi, kỳ và cơ sở kế toán; trên bảng cân đối, tổng tài sản
bằng tổng nợ phải trả và vốn chủ sở hữu. Nếu yêu cầu đích danh một nguồn,
đáp án phải có đúng nguồn đó. Nếu thiếu bằng chứng cần thiết, ABSTAIN.
Không suy ra phạm vi, kỳ hoặc đơn vị chỉ vì câu hỏi có nêu chúng."""

_ASSETS = {"tong tai san", "tong cong tai san"}
_FUNDS = {"tong cong nguon von", "tong nguon von", "tong no phai tra va von chu so huu"}
_GEOGRAPHY = {"trong nuoc", "nuoc ngoai"}
_FOREIGN = {"usd", "eur", "jpy", "aud", "cad", "sgd", "gbp", "hkd", "chf", "cny", "vang"}
_TOTAL = {"tong", "tong cong", "tong so", "cong", "total"}
_NUM = re.compile(r"(?<![\w.,])(?:\([+-]?)?[+-]?\d+(?:[.,]\d+)*\)?(?!\w|[.,]\d)")
_DATE_VN = re.compile(r"\b(\d{1,2})(?:\s*[/.-]\s*|\s+thang\s+)(\d{1,2})(?:\s*[/.-]\s*|\s+nam\s+)((?:19|20)\d{2})\b")
_DATE_ISO = re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b")


def _plain(s):
    value = html.unescape(re.sub(r"<[^>]*>", " ", s or "")).lower().replace("đ", "d")
    value = unicodedata.normalize("NFKD", value)
    return " ".join("".join(ch for ch in value if not unicodedata.combining(ch)).split())


def _dates(s):
    dates = set()
    for y, m, d in [(y, m, d) for d, m, y in _DATE_VN.findall(_plain(s))] + _DATE_ISO.findall(_plain(s)):
        try:
            dates.add(date(int(y), int(m), int(d)).isoformat())
        except ValueError:
            pass
    return dates


def _number(s):
    s = s.strip().replace("−", "-").replace(" ", "")
    if not _NUM.fullmatch(s):
        return None
    # This is a comparison key for matching claimed and cited forms, never a
    # new value parser or a calculation.
    if re.fullmatch(r"[+-]?\d{1,3}(?:[.,]\d{3})+", s.strip("()")):
        s = s.replace(".", "").replace(",", "")
    return s.replace(",", ".")


def _numkey(s):
    return _number(s.rstrip(")") if not s.startswith("(") else s)


def _w(source):
    return {"source_id": source["source_id"], "quote": source["text"]}


def _span(source):
    return ((source.get("grounding") or {}).get("range") or {})


def _row_label(source):
    return re.sub(r"\s*\([ivxlcdm]+\)\s*$", "", _plain(source["text"])).strip()


class ScopeIndex:
    """Derive only scopes with an exact witness and canonical table ownership."""

    def __init__(self, prepared):
        self.catalog = prepared["source_catalog"]
        self.periods = prepared.get("source_context_states", {})
        self.tables = {}
        self.annotations = []
        cells = defaultdict(lambda: defaultdict(list))
        for source in self.catalog.values():
            if type(source.get("row")) is int and type(source.get("col")) is int:
                cells[source.get("table_id")][source["row"]].append(source)
        for hit in prepared["evidence_payload"]["evidence_top5"]:
            chunk = self.catalog.get(hit["evidence_id"]) or {}
            table_id = chunk.get("table_id")
            table = self.catalog.get(table_id) or {}
            if table_id not in cells or table.get("locator_precision") != "TABLE":
                continue
            self._index(table, cells[table_id], hit["source_context"]["items"])

    def _index(self, table, rows, context):
        table_id = table["source_id"]
        state = self.tables[table_id] = {"foreign": {}, "geo": {}, "basis": {}, "title": None}
        start = _span(table).get("start")
        end = _span(table).get("end")
        related = []
        for item in context:
            source = self.catalog.get(item.get("source_unit_id")) or {}
            if source.get("page") == table.get("page") and source.get("text") == item.get("quote"):
                related.append(source)
        if type(start) is int:
            for source in related:
                title_end = _span(source).get("end")
                if type(title_end) is not int or not 0 <= start - title_end <= 10:
                    continue
                label = _plain(source["text"]).strip("*_ ")
                if label.startswith(("bang can doi ke toan", "bao cao tinh hinh tai chinh")):
                    state["title"] = source
                    self._annotate(table_id, "BALANCE_SHEET", [_w(source)])
                    for row in rows.values():
                        for cell in row:
                            if cell["col"] <= 2 and re.sub(r"\s*\([\d\s=+]+\)$", "",
                                    _row_label(cell)) in _FUNDS:
                                self._annotate(table_id, "LIABILITIES_PLUS_EQUITY_BALANCE_IDENTITY",
                                    [_w(source), _w(cell)], rows=[cell["row"]])
                    break
        for row_no, row in sorted(rows.items())[:4]:
            headers = {_plain(s["text"]): s for s in row}
            currency = _FOREIGN.intersection(headers)
            total = _TOTAL.intersection(headers)
            # Require an actual multi-currency header; a presentation unit in
            # VND is separate from a VND balance column.
            if len(currency) >= 3 and total:
                domestic = any(re.search(r"\b(vnd|vndong|noi te|dong viet nam)\b", label)
                    for label in headers)
                other_header = [label for label in headers if label not in
                    _FOREIGN | _TOTAL | {"khac", "other", "ngoai te khac"} and label]
                selected = [headers[label] for label in sorted(currency | total)]
                if not domestic and not other_header:
                    state["foreign"] = {"header_row": row_no,
                        "columns": {headers[label]["col"] for label in currency | total},
                        "witnesses": [_w(s) for s in selected]}
                    self._annotate(table_id, "FOREIGN_CURRENCY_AND_GOLD_ONLY",
                        state["foreign"]["witnesses"], header_row=row_no)
                break

        geo = {s["row"]: s for row in rows.values() for s in row
               if s["col"] == 0 and _row_label(s) in _GEOGRAPHY}
        if len({_row_label(s) for s in geo.values()}) == 2:
            state["geo"] = geo
            self._annotate(table_id, "GEOGRAPHIC_COMPONENT_ROWS",
                [_w(s) for s in geo.values()], rows=sorted(geo))

        # Same-page context alone is not ownership. For an exclusion note,
        # require adjacent source spans and matching markers on constituent rows.
        if type(end) is not int:
            return
        for note in related:
            note_start = _span(note).get("start")
            if type(note_start) is not int or not 0 <= note_start - end <= 10:
                continue
            match = re.match(r"^\(([ivxlcdm]+)\).*\b(?:khong tinh den|khong bao gom|chua tru)\s+du phong\b",
                _plain(note["text"]))
            if not match:
                continue
            marker = "(" + match[1] + ")"
            component_rows = []
            for row_no, row in sorted(rows.items()):
                leading = next((s for s in row if s["col"] == 0), None)
                if leading is None:
                    continue
                label = _plain(leading["text"])
                if label in _ASSETS:
                    if component_rows:
                        state["basis"][row_no] = ("ASSET_TOTAL_EXCLUDES_PROVISIONS",
                            [_w(leading), _w(component_rows[0]), _w(note)])
                    component_rows = []
                elif label.startswith("muc chenh thanh khoan rong") and any(
                        role == "ASSET_TOTAL_EXCLUDES_PROVISIONS"
                        for role, _ in state["basis"].values()):
                    state["basis"][row_no] = ("LIQUIDITY_GAP_EXCLUDES_PROVISIONS",
                        [_w(leading), _w(note)])
                elif label.endswith(marker):
                    component_rows.append(leading)
            for row_no, (role, witnesses) in state["basis"].items():
                self._annotate(table_id, role, witnesses, rows=[row_no])

    def _annotate(self, table_id, role, witnesses, **extra):
        self.annotations.append({"table_id": table_id, "scope": role,
            "witnesses": witnesses, **extra})

    def augment(self, body, user_scope=None):
        output = deepcopy(body)
        output["systemInstruction"]["parts"][0]["text"] += "\n\n" + SOURCE_SCOPE_GUIDANCE
        if self.annotations or user_scope:
            payload = {"source_scope_annotations": self.annotations}
            if user_scope:
                payload["user_confirmed_request_context"] = user_scope
            output["contents"][0]["parts"].append({"text": json.dumps(
                payload, ensure_ascii=False,
                sort_keys=True, separators=(",", ":"))})
        return output

    def period_witness(self, source, expected):
        period = self.periods.get(source["source_id"], {}).get("period") or {}
        actual = (period.get("value") or {}).get("period_end")
        if period.get("status") != "VERIFIED" or not actual or actual == expected:
            return None
        # A date in an unrelated title or an unresolved range is not proof.
        witnesses = []
        for w in period.get("witnesses", []):
            record = self.catalog.get(w.get("source_unit_id")) or {}
            quote = w.get("exact_quote")
            if type(quote) is str and quote and quote in record.get("text", "") and actual in _dates(quote):
                witnesses.append({"source_id": record["source_id"], "quote": quote})
        return witnesses or None

    def _violations(self, question, claim, source):
        q = _plain(question)
        row, col = source.get("row"), source.get("col")
        state = self.tables.get(source.get("table_id")) or {}
        found = []
        title = state.get("title")
        if title:
            requested = {term for term in ("rieng", "hop nhat") if re.search(r"\b" + term + r"\b", q)}
            source_scopes = {term for term in ("rieng", "hop nhat")
                if re.search(r"\b" + term + r"\b", _plain(title["text"]))}
            if len(requested) == len(source_scopes) == 1 and requested != source_scopes:
                found.append(("EXPLICIT_BALANCE_SCOPE_MISMATCH", [_w(title)]))
        foreign = state.get("foreign") or {}
        foreign_requested = bool(re.search(r"\b(ngoai te|rui ro tien te|usd|eur|jpy|vang)\b", q))
        if re.search(r"\b(khong (?:phai|dung|lay)|loai tru)\b.{0,65}\b(ngoai te|rui ro tien te)\b", q):
            foreign_requested = False
        if foreign and row > foreign["header_row"] and col in foreign["columns"] and not foreign_requested:
            # A correctly described component can appear as additional context.
            # Merely saying "from a risk table" does not qualify the number.
            s = _plain(claim)
            labeled = bool(re.search(r"\b(?:bang|phan bo theo|rieng|chi tinh)\s+ngoai te\b", s))
            if not labeled:
                found.append(("FOREIGN_SUBTOTAL_USED_AS_FULL_AMOUNT", foreign["witnesses"]))

        geo = state.get("geo") or {}
        if row in geo and col > 0 and not any(term in q for term in _GEOGRAPHY | {"khu vuc", "dia ly"}):
            found.append(("REGIONAL_COMPONENT_USED_FOR_UNQUALIFIED_AMOUNT", [_w(geo[row])]))

        basis = (state.get("basis") or {}).get(row)
        adjusted_requested = bool(re.search(r"\b(khong tinh den|khong bao gom|chua tru|truoc du phong|gross)\b", q))
        if basis and not adjusted_requested:
            role, witnesses = basis
            s = _plain(claim)
            if role == "ASSET_TOTAL_EXCLUDES_PROVISIONS" and any(phrase in s for phrase in _ASSETS):
                found.append((role, witnesses))
            if role == "LIQUIDITY_GAP_EXCLUDES_PROVISIONS" and "thanh khoan" not in q:
                found.append((role, witnesses))

        claim_dates = _dates(claim)
        question_dates = _dates(question)
        expected = next(iter(claim_dates)) if len(claim_dates) == 1 else (
            next(iter(question_dates)) if not claim_dates and len(question_dates) == 1 else None)
        if expected:
            witnesses = self.period_witness(source, expected)
            if witnesses:
                found.append(("EXPLICIT_SOURCE_DATE_MISMATCH", witnesses))
        return found

    def contradictions(self, question, claims):
        findings = []
        for claim_index, claim in enumerate(claims):
            claim_text = claim["text"]
            claim_values = {_numkey(match.group()) for match in _NUM.finditer(claim_text)}
            by_value = defaultdict(list)
            for sid in claim["source_ids"]:
                source = self.catalog[sid]
                if type(source.get("row")) is not int or type(source.get("col")) is not int:
                    continue
                value = _number(source["text"])
                if value is not None and value in claim_values:
                    by_value[value].append((source, self._violations(question, claim_text, source)))
            for matches in by_value.values():
                if any(not violations for _, violations in matches):
                    # A citation to a second source with an explicitly wrong
                    # basis is not enough to reject a value supported elsewhere.
                    continue
                for source, violations in matches:
                    findings.extend({"claim_index": claim_index, "source_id": source["source_id"],
                        "code": code, "witnesses": [_w(source), *witnesses]}
                        for code, witnesses in violations)
        return findings
