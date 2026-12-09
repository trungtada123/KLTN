"""Answer a single balance-sheet cell from pinned sources once its date is known."""

import base64
import hashlib
import json
import re
from calendar import monthrange
from datetime import date
from decimal import Decimal, localcontext
from importlib.util import find_spec
from pathlib import Path
from threading import Lock

from app.integrations.financial_report_selection import (
    COMPANY_ALIASES,
    PERIOD,
    edition_period,
    fold,
)

_DAY = r"\d{1,2}/\d{1,2}/\d{4}"
_DATE_OPTION = re.compile(
    rf"(?:(?:tai(?: ngay)?|ngay) )?({_DAY}|\d{{4}}-\d{{2}}-\d{{2}})[.!?]*"
)
_QUESTION = re.compile(
    r"(?:theo|tren|trong) (?:bang can doi(?: ke toan)?|bao cao tinh hinh tai chinh)"
    r"(?P<interim> giua nien do)?(?: (?P<scope>rieng|hop nhat|cong ty me))?"
    r"(?: cua)? (?P<issuer>[^,]+), (?:dong )?(?P<label>[^(),]+?)"
    r"(?: \(ma (?:so )?(?P<code>\d{2,4}[a-z]?)\))?"
    rf"(?: (?:tai (?:ngay )?|ngay )(?P<date>{_DAY}))?"
    r" (?:la )?bao nhieu(?: (?P<unit>trieu (?:dong|vnd)|dong|vnd))?[?!.]*"
)
_SHORT_QUESTION = re.compile(
    r"(?P<label>[^(),?!:;]+?)(?: \(ma (?:so )?(?P<code>\d{2,4}[a-z]?)\))?"
    rf"(?: (?:o cot(?: ngay)?|tai(?: ngay)?|ngay) (?P<date>{_DAY}))?"
    r"(?: (?:la )?bao nhieu(?: (?P<unit>trieu (?:dong|vnd)|dong|vnd))?)?[?!.]*"
)
_CITATION_SUFFIX = re.compile(
    r"(?P<question>.+[?!.]) (?:vui long )?"
    r"(?:dan (?:o )?nguon|cho xem o nguon|kem nguon|trich dan nguon)[.!]?"
)
_INTEGER = r"(?:\d+|\d{1,3}(?:\.\d{3})+)"
_NUMBER = re.compile(rf"(?:[+\-−]?{_INTEGER}|\({_INTEGER}\))")
_COMMA_INTEGER = r"\d{1,3}(?:,\d{3}){2,}"
_COMMA_GROUPED_NUMBER = re.compile(rf"(?:[+\-−]?{_COMMA_INTEGER}|\({_COMMA_INTEGER}\))")
_SUBTRACTION = re.compile(
    rf"(?:tai(?: ngay)?|ngay) (?P<date>{_DAY}), (?:lay )?(?P<left>[^.,?!;]+?) tru "
    r"(?P<right>[^.,?!;]+?)[?.!]?"
    r"(?: (?:dan|cho xem) (?:ca )?hai (?:o|so)(?: va nguon)?(?: dung de tinh)?[?.!]?)?"
)
_DURATION_PAIR = re.compile(
    r"(?:trong|theo) (?:bctc|bao cao(?: tai chinh)?) (?P<scope>rieng|hop nhat|cong ty me) "
    r"(?:cua )?(?P<issuer>[^,]+), dat canh nhau (?P<left>[^,]+?) va (?P<right>[^,]+?), "
    r"(?:cung ky )?(?P<months>3|6|9|12) thang dau nam (?P<year>20\d\d)[?.!]?"
    r"(?: dan (?:nguon rieng cho tung so|ca hai nguon)[?.!]?)?"
)
_DURATION_METRICS = {
    "income": {
        "loi nhuan truoc thue", "loi nhuan ke toan truoc thue", "tong loi nhuan ke toan truoc thue",
    },
    "cash_flow": {"luu chuyen tien thuan tu hoat dong kinh doanh"},
}
_UNITS = {"vnd": "đồng", "million_vnd": "triệu đồng"}
_SCOPES = {"rieng": "separate", "hop nhat": "consolidated", "cong ty me": "separate"}
_TOTAL_ASSETS = {"tong tai san", "tong cong tai san"}
_TOTAL_ASSETS_FORMULA = re.compile(r" \(270\s*=\s*100\s*\+\s*200\)$")
_PDF_RENDER_LOCK = Lock()


def _normalize(text: str) -> str:
    return " ".join(fold(text).split())


def _question_text(question: str) -> str:
    text = _normalize(question)
    # Only a complete, standalone presentation instruction may be separated.
    # Any added metric, date, scope, unit or question stays in the fullmatch input.
    suffix = _CITATION_SUFFIX.fullmatch(text)
    return suffix["question"] if suffix else text


def _amount(quote: str) -> Decimal:
    text = quote.replace(".", "").replace("−", "-")
    if _COMMA_GROUPED_NUMBER.fullmatch(quote):
        text = text.replace(",", "")
    return Decimal(f"-{text[1:-1]}" if text.startswith("(") else text)


def _format_amount(amount: Decimal) -> str:
    return f"{amount:,.0f}".replace(",", ".")


def _statement_metric(row: dict) -> str:
    label = _normalize(row["label"])
    if code := row.get("code"):
        # Keep the printed label for display; remove only its own row-code formula for matching.
        return re.sub(rf" \({re.escape(code)}\s*=\s*\d+(?:\s*[+\-]\s*\d+)+\)$", "", label)
    return label


def exact_date_option(label: str) -> str | None:
    match = _DATE_OPTION.fullmatch(_normalize(label))
    if not match:
        return None
    try:
        if "-" in match[1]:
            day = date.fromisoformat(match[1])
        else:
            d, m, y = map(int, match[1].split("/"))
            day = date(y, m, d)
    except ValueError:
        return None
    return day.strftime("%d/%m/%Y")


def _issuer_names(document: dict) -> set[str]:
    ticker = document.get("ticker")
    names = (ticker, document.get("company_name"), *COMPANY_ALIASES.get(ticker, ()))
    return {_normalize(name) for name in names if name}


def confirmed_company_question(original: str, reply: str, document: dict) -> str | None:
    """Use an explicit company reply to resolve a trailing, incomplete ticker."""
    if _normalize(reply).strip(" .?!") not in _issuer_names(document):
        return None
    question = _question_text(original)
    short = _SHORT_QUESTION.fullmatch(question)
    if short and (ticker := document.get("ticker")):
        metric, _, prefix = short["label"].rpartition(" ")
        full_ticker = _normalize(ticker)
        if len(prefix) >= 2 and prefix != full_ticker and full_ticker.startswith(prefix):
            question = metric.removesuffix(" cua") + question[short.end("label"):]
    return question


def _question_match(question: str, document: dict) -> dict | None:
    text = _question_text(question)
    names = _issuer_names(document)
    if formal := _QUESTION.fullmatch(text):
        issuer = formal["issuer"].strip()
        if issuer in names:
            return formal.groupdict()
        for edition in PERIOD.finditer(issuer):
            if edition.end() == len(issuer) and issuer[:edition.start()].strip() in names:
                matching = {edition_period(m) for m in PERIOD.finditer(_normalize(
                    document.get("period") or ""
                ))}
                if edition_period(edition) in matching:
                    return formal.groupdict()
        return None
    if not (short := _SHORT_QUESTION.fullmatch(text)):
        return None
    fields = short.groupdict()
    label = fields["label"].strip()
    scope = None
    for name in sorted(names, key=len, reverse=True):
        for qualifier in _SCOPES:
            if label.endswith(f" {name} {qualifier}"):
                label = label.removesuffix(f" {name} {qualifier}").removesuffix(" cua")
                scope = qualifier
                break
        if scope:
            break
        if label.endswith(" " + name):
            label = label.removesuffix(" " + name).removesuffix(" cua")
            for qualifier in _SCOPES:
                if label.endswith(" " + qualifier):
                    label = label.removesuffix(" " + qualifier)
                    scope = qualifier
                    break
            break
    return {**fields, "label": label, "scope": scope, "interim": None, "short": True}


def single_lookup_date(question: str, documents: list[dict]) -> str | None:
    """Recognize one date in a supported single-cell question."""
    dates = {
        match["date"] for doc in documents
        if (match := _question_match(question, doc))
        and match["date"] and match["label"].strip() in _TOTAL_ASSETS
    }
    return exact_date_option(dates.pop()) if len(dates) == 1 else None


def _box(geometry: dict | None) -> dict | None:
    if not geometry:
        return None
    x, y, right, bottom = (geometry.get(key) for key in ("xmin", "ymin", "xmax", "ymax"))
    if not all(type(v) in (int, float) and 0 <= v <= 1 for v in (x, y, right, bottom)):
        return None
    if right <= x or bottom <= y:
        return None
    return {"x": x, "y": y, "w": right - x, "h": bottom - y}


def _candidates(rows, match, day: str):
    unit = match["unit"]
    unit = ("million_vnd" if unit.startswith("trieu ") else "vnd") if unit else None
    scope = _SCOPES.get(match["scope"])
    label = match["label"].strip()
    total_assets = match.get("short") and label in _TOTAL_ASSETS
    return {
        row["source_id"]: row for row in rows
        if (not match["code"] or row["code"] == match["code"])
        and (
            _normalize(row["label"]) == label
            or (
                total_assets
                and _TOTAL_ASSETS_FORMULA.sub("", _normalize(row["label"])) in _TOTAL_ASSETS
            )
        )
        and row["day"] == day and row["unit"] in _UNITS and (not unit or row["unit"] == unit)
        and (not scope or row["scope"] == scope)
        and (match["scope"] != "cong ty me" or "cong ty me" in _normalize(row["heading"]))
        and (not match["interim"] or "giua nien do" in _normalize(row["heading"]))
    }


def indexed_report_end(entry: object, pdf_sha256: str) -> str | None:
    """Read the closing date attested by the indexed cover of this exact PDF."""
    if not isinstance(entry, dict) or entry.get("sha256") != pdf_sha256:
        return None
    period = entry.get("report_period")
    if not isinstance(period, dict):
        return None
    value = period.get("value")
    witnesses = period.get("witnesses")
    if not isinstance(value, dict) or not isinstance(witnesses, list):
        return None
    try:
        end = date.fromisoformat(value["end"])
        duration = value.get("kind") == "duration" and date.fromisoformat(value["start"]) < end
    except (KeyError, TypeError, ValueError):
        return None
    # An instant date on a cover can also be the day a notice was published.
    day, month, year = end.day, end.month, end.year
    closing_date = (
        rf"(?:ket thuc (?:vao )?ngay|tai ngay|as at|as of|ended(?: on)?)\s+"
        rf"(?:{end.isoformat()}|0?{day}[/.\-]0?{month}[/.\-]{year}|"
        rf"0?{day}\s+thang\s+0?{month}(?:\s+nam)?\s+{year})\b"
    )
    for witness in witnesses:
        if (
            not isinstance(witness, dict) or witness.get("kind") != "CANONICAL_REPORT_COVER"
            or witness.get("page") != 1 or not witness.get("source_unit_id")
        ):
            continue
        quote = witness.get("exact_quote")
        if isinstance(quote, str) and quote.strip() and (
            duration or (value.get("kind") == "instant"
                         and re.search(closing_date, " ".join(fold(quote).split())))
        ):
            return end.isoformat()
    return None


class ExactLookup:
    def __init__(self, bundle: Path, index: Path, expected_hash: str):
        raw = index.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_hash:
            raise ValueError("Unexpected lookup index hash")
        data = json.loads(raw)
        self.manifest = bundle / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
        self.manifest_hash = data["source_manifest_sha256"]
        if not self._registered() or find_spec("pymupdf") is None:
            raise ValueError("The exact lookup index requires a matching catalog and PDF renderer")
        self.documents = data["documents"]
        self.bundle = bundle
        self.pdf_root = (bundle / "assets/pdfs").resolve()

    def _registered(self) -> bool:
        return hashlib.sha256(self.manifest.read_bytes()).hexdigest() == self.manifest_hash

    def dates(self, question: str, document: dict) -> list[str]:
        match = _question_match(question, document)
        entry = self.documents.get(document["document_id"])
        if not match or match["date"] or not entry or entry["sha256"] != document["sha256"]:
            return []
        days = sorted({row["day"] for row in entry["rows"]}, reverse=True)
        options = []
        for day in days:
            matches = _candidates(entry["rows"], match, day)
            if len(matches) == 1 and self._valid_cell(next(iter(matches.values()))):
                options.append(date.fromisoformat(day).strftime("%d/%m/%Y"))
        if options:
            self.pdf({"path": self.bundle / entry["pdf"], "sha256": entry["sha256"]})
        return options

    def missing_requested_date(self, question: str, document: dict) -> tuple[str, list[str]] | None:
        match = _question_match(question, document)
        if not match or not match["date"] or not self._registered():
            return None
        day, month, year = map(int, match["date"].split("/"))
        requested = date(year, month, day).isoformat()
        entry = self.documents.get(document["document_id"])
        if not entry or entry["sha256"] != document["sha256"]:
            return None
        if _candidates(entry["rows"], match, requested):
            return None
        available = []
        for day in sorted({row["day"] for row in entry["rows"]}, reverse=True):
            matching = _candidates(entry["rows"], match, day)
            if len(matching) == 1 and self._valid_cell(next(iter(matching.values()))):
                available.append(date.fromisoformat(day).strftime("%d/%m/%Y"))
        if available:
            self.pdf(self.registered_pdf(document))
            return match["date"], available
        return None

    @staticmethod
    def _valid_cell(row: dict) -> bool:
        literal = row["quote"]
        # Multiple comma groups prove grouping. A single comma can denote a decimal.
        numeric = _NUMBER.fullmatch(literal) or _COMMA_GROUPED_NUMBER.fullmatch(literal)
        return bool(numeric and _box(row["box"]) and _box(row["table_box"]))

    def pair(self, question: str, document: dict) -> tuple[str, list[dict]] | None:
        text = _question_text(question)
        if match := _SUBTRACTION.fullmatch(text):
            return self._subtract(match, document)
        if match := _DURATION_PAIR.fullmatch(text):
            return self._duration_pair(match, document)
        return None

    def _subtract(self, match: re.Match, document: dict) -> tuple[str, list[dict]] | None:
        day = match["date"]
        left = self.find(f"{match['left']} tại {day}", document)
        right = self.find(f"{match['right']} tại {day}", document)
        if (left is None or right is None or left["unit"] != right["unit"]
                or left["scope"] != right["scope"] or left["source_id"] == right["source_id"]):
            return None
        a, b = _amount(left["quote"]), _amount(right["quote"])
        with localcontext() as arithmetic:
            arithmetic.prec = max(len(a.as_tuple().digits), len(b.as_tuple().digits)) + 1
            result = _format_amount(a - b)
        unit = _UNITS[left["unit"]]
        return (
            f"Tại {day}, {left['label']} của {document['ticker']} là {_format_amount(a)} {unit}, "
            f"và {right['label']} là {_format_amount(b)} {unit}. "
            f"Lấy số thứ nhất trừ số thứ hai, kết quả là {result} {unit}.",
            [left, right],
        )

    def _duration_pair(self, match: re.Match, document: dict) -> tuple[str, list[dict]] | None:
        if match["issuer"].strip() not in _issuer_names(document):
            return None
        entry = self.documents.get(document["document_id"])
        if not entry or entry["sha256"] != document["sha256"]:
            return None
        months, year = int(match["months"]), int(match["year"])
        day = date(year, months, monthrange(year, months)[1])
        scope = _SCOPES[match["scope"]]
        rows = []
        for operand in (match["left"], match["right"]):
            matches = {
                row["source_id"]: row for row in entry.get("duration_rows", [])
                if operand in _DURATION_METRICS.get(row["statement"], ())
                and _statement_metric(row) in _DURATION_METRICS[row["statement"]]
                and row["day"] == day.isoformat() and row["duration_months"] == months
                and row["scope"] == scope and row["unit"] in _UNITS
                and (match["scope"] != "cong ty me" or "cong ty me" in _normalize(row["heading"]))
            }
            if len(matches) != 1 or not self._valid_cell(row := next(iter(matches.values()))):
                return None
            amount, unit = _format_amount(_amount(row["quote"])), _UNITS[row["unit"]]
            sentence = f"{row['label']}: {amount} {unit}"
            rows.append(self._source_row(row, entry, sentence, sentence))
        if rows[0]["statement"] == rows[1]["statement"]:
            return None
        self.pdf(rows[0])
        return (
            f"Theo báo cáo của {document['ticker']}, lũy kế {months} tháng kết thúc ngày "
            f"{day:%d/%m/%Y}: {rows[0]['answer']}. {rows[1]['answer']}.",
            rows,
        )

    def find(self, question: str, document: dict, confirmed_date: str | None = None) -> dict | None:
        match = _question_match(question, document)
        if not match or bool(match["date"]) == bool(confirmed_date) or not self._registered():
            return None
        ticker = document.get("ticker")
        if not ticker:
            return None
        entry = self.documents.get(document["document_id"])
        if not entry or entry["sha256"] != document["sha256"]:
            return None
        date_text = match["date"] or confirmed_date
        assert date_text is not None
        d, m, y = map(int, date_text.split("/"))
        try:
            day = date(y, m, d).isoformat()
        except ValueError:
            return None
        matches = _candidates(entry["rows"], match, day)
        if len(matches) != 1:
            return None
        row = next(iter(matches.values()))
        if not self._valid_cell(row):
            return None
        metric = row["label"]
        if match["code"]:
            metric += f" (mã {row['code']})"
        answer = (f"{metric} của {ticker} tại {d:02d}/{m:02d}/{y} "
                  f"là {row['quote']} {_UNITS[row['unit']]}.")
        context = (
            f"Theo {row['heading']} của {ticker}, dòng {metric}, đơn vị {_UNITS[row['unit']]}"
        )
        value = self._source_row(row, entry, answer, context)
        self.pdf(value)
        return value

    def _source_row(self, row: dict, entry: dict, answer: str, context: str) -> dict:
        citation_keys = ("source_id", "quote", "page", "table_id", "row", "col")
        citation = {key: row[key] for key in citation_keys}
        citation["claim_text"] = answer
        return {**row, "answer": answer, "citation": citation,
                "path": self.bundle / entry["pdf"], "sha256": entry["sha256"], "context": context}

    def pdf(self, row: dict, *, cache_dir: Path | None = None) -> bytes:
        if not self._registered():
            raise ValueError("PDF registration changed")
        return pinned_pdf(self.pdf_root, row["path"], row["sha256"], cache_dir=cache_dir)

    def registered_pdf(self, document: dict) -> dict:
        entry = self.documents.get(document["document_id"])
        if not entry or entry["sha256"] != document["sha256"]:
            raise ValueError("PDF is not registered for this report")
        return {"path": self.bundle / entry["pdf"], "sha256": entry["sha256"]}

    def lookup_rows(self, document: dict) -> list[dict]:
        """Expose checked index rows for typed lookups, independent of user phrasing."""
        entry = self.documents.get(document["document_id"])
        if not self._registered() or not entry or entry["sha256"] != document["sha256"]:
            return []
        return [
            row for kind in ("rows", "duration_rows") for row in entry.get(kind, [])
            if self._valid_cell(row) and row.get("unit") in _UNITS
        ]

    def lookup_source(self, document: dict, row: dict, answer: str) -> dict:
        entry = self.documents[document["document_id"]]
        source = self._source_row(row, entry, answer, row["heading"])
        self.pdf(source)
        return source

    def supports_report_end(self, document: dict, day: str, scope: str) -> bool:
        entry = self.documents.get(document["document_id"])
        if not entry or indexed_report_end(entry, document["sha256"]) != day:
            return False
        if not self._registered():
            return False
        rows = [*entry["rows"], *entry.get("duration_rows", [])]
        return any(row["day"] == day and row["scope"] == scope and self._valid_cell(row)
                   for row in rows)

    def source(self, row: dict, *, cache_dir: Path | None = None) -> dict:
        return source_preview(self.pdf(row, cache_dir=cache_dir), row)


def pinned_pdf(root: Path, path: Path, sha256: str, *, cache_dir: Path | None = None) -> bytes:
    path = path.resolve()
    if not path.is_relative_to(root):
        raise ValueError("PDF registration changed")
    try:
        pdf = path.read_bytes()
    except FileNotFoundError:
        if cache_dir is None:
            raise
        # Only an already-authorized, pinned document may use the local restore cache.
        # Resolve the content key inside that directory and check the bytes below.
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise ValueError("Invalid financial PDF source pin") from None
        cache_root = cache_dir.resolve()
        cached_pdf = (cache_root / f"{sha256}.pdf").resolve()
        if not cached_pdf.is_relative_to(cache_root):
            raise ValueError("Financial PDF cache object escapes the cache directory") from None
        pdf = cached_pdf.read_bytes()
    if not pdf.startswith(b"%PDF-") or hashlib.sha256(pdf).hexdigest() != sha256:
        raise ValueError("PDF does not match its source pin")
    return pdf


def source_preview(data: bytes, row: dict) -> dict:
    import pymupdf

    with _PDF_RENDER_LOCK, pymupdf.open(stream=data, filetype="pdf") as pdf:
        if not 1 <= row["page"] <= len(pdf):
            raise ValueError("Invalid PDF page")
        page = pdf[row["page"] - 1]
        if page.rect.width * page.rect.height * 2.25 > 6_000_000:
            raise ValueError("PDF page exceeds preview size")
        png = page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5)).tobytes("png")
    box, context = _box(row.get("box")), _box(row.get("table_box"))
    return {"page": row["page"], "boxes": [box] if box else [],
            "context_boxes": [context] if context else [],
            "png_base64": base64.b64encode(png).decode("ascii")}
