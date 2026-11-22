"""Evidence requirements for accounting rules that can be confused in nearby prose."""

from dataclasses import dataclass
import re
import unicodedata


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return " ".join("".join(char for char in normalized if not unicodedata.combining(char)).split())


@dataclass(frozen=True)
class DisclosureAspect:
    label: str
    request_terms: re.Pattern
    source_terms: re.Pattern
    answer_terms: re.Pattern
    answer_request_terms: re.Pattern | None = None

    def source_span(self, lines: list[str]) -> tuple[int, int] | None:
        for start in range(len(lines)):
            for end in range(start + 1, min(len(lines), start + 4) + 1):
                if self.source_terms.search(_fold(" ".join(lines[start:end]))):
                    return start + 1, end
        return None

    def answered(self, text: str) -> bool:
        return bool(self.answer_terms.search(_fold(text)))

    def requires_answer(self, question: str) -> bool:
        return self.answer_request_terms is None or bool(self.answer_request_terms.search(_fold(question)))


_DEPOSIT_CLASSIFICATION = re.compile(
    r"^(?=.*\btien gui\b)(?=.*\bky han goc\b)"
    r"(?=.*\b(?:con lai|con (?:khoang )?(?:\d+|[a-z]+) (?:ngay|thang|nam))\b)"
    r"(?=.*\b(?:xep vao|thuoc nhom|phan loai|tuong duong tien|dau tu (?:tai chinh )?ngan han)\b)"
)
_INVENTORY_SELLING_PRICE = re.compile(
    r"^(?=.*\b(?:xang|xang dau|xe bon)\b)(?=.*\b(?:xuat kho|ban|lay gia lo)\b)"
    r"(?=.*\b(?:lay gia|tinh gia|phuong phap|lo nao truoc)\b)"
)
_INVENTORY_WRITEDOWN = re.compile(
    r"^(?=.*\bgia tri thuan co the thuc hien duoc\b)(?=.*\bgia goc\b)"
    r"(?=.*\b(?:du phong|xu ly|lam gi)\b)"
)


_ASPECTS = (
    DisclosureAspect(
        "cách tính giá xuất kho xăng dầu",
        re.compile(r"^(?=.*\b(?:xang|xang dau)\b)" + _INVENTORY_SELLING_PRICE.pattern[1:]),
        re.compile(r"\bxang(?: dau)?\b[^.!?]{0,160}\bnhap truoc\W+xuat truoc\b"),
        re.compile(r"^(?=.*\bxang(?: dau)?\b)(?=.*\b(?:nhap truoc\W+xuat truoc|lo nhap truoc)\b)"),
    ),
    DisclosureAspect(
        "điều kiện lập dự phòng giảm giá hàng tồn kho",
        _INVENTORY_WRITEDOWN,
        re.compile(r"\bdu phong giam gia hang ton kho\b[^.!?]{0,90}\bduoc trich lap khi\b"
                   r"[^.!?]{0,80}\bbang chung tin cay\b[^.!?]{0,80}"
                   r"(?:\bsuy giam cua gia tri thuan co the thuc hien duoc so voi gia goc\b|"
                   r"\bgia tri thuan co the thuc hien duoc thap hon gia goc\b)"),
        re.compile(r"^(?=.*\b(?:lap|trich) (?:lap )?du phong\b)(?=.*\bgia tri thuan\b)"
                   r"(?=.*\b(?:thap hon|giam so voi) gia goc\b)"),
    ),
    DisclosureAspect(
        "cách tính giá xuất kho xe bồn",
        re.compile(r"^(?=.*\bxe bon\b)" + _INVENTORY_SELLING_PRICE.pattern[1:]),
        re.compile(r"\bxe bon\b[^.!?]{0,100}\b(?:thuc te )?dich danh\b"),
        re.compile(r"^(?=.*\bxe bon\b)(?=.*\bdich danh\b)"),
    ),
    DisclosureAspect(
        "thời điểm bắt đầu khấu hao",
        re.compile(r"\b(?:khi nao|bao gio|luc nao)\b[^?!.]{0,60}\bkhau hao\b"
                   r"|\bkhau hao\b[^?!.]{0,40}\b(?:khi nao|bao gio|luc nao)\b"),
        re.compile(r"\bkhau hao\b[^.!?]{0,200}\b(?:bat dau|ke tu)\b[^.!?]{0,140}"
                   r"\b(?:san sang su dung|dua vao su dung)\b"),
        re.compile(r"^(?=.*\bkhau hao\b)(?=.*\b(?:san sang|dua vao)\b)(?=.*\bsu dung\b)"),
    ),
    DisclosureAspect(
        "tỷ giá áp dụng cho doanh thu",
        re.compile(r"^(?=.*\bty gia\b)(?=.*\btai san\b)(?=.*\bdoanh thu\b)"),
        re.compile(r"\b(?:ket qua hoat dong kinh doanh|doanh thu)\b[^.!?;]{0,180}"
                   r"\bty gia\b[^.!?;]{0,100}\b(?:phat sinh giao dich|ngay giao dich)\b"),
        re.compile(r"^(?=.*\bdoanh thu\b)(?=.*\bty gia\b)"
                   r"(?=.*\b(?:phat sinh giao dich|ngay giao dich|thoi diem giao dich)\b)"),
    ),
    DisclosureAspect(
        "điều kiện xếp tiền gửi vào tương đương tiền",
        _DEPOSIT_CLASSIFICATION,
        re.compile(r"\btien gui (?:co )?ky han goc\b[^.!?]{0,100}\bkhong qua\b"),
        re.compile(r"^(?=.*\btuong duong tien\b)(?=.*\bky han goc\b)"),
    ),
    DisclosureAspect(
        "điều kiện về kỳ hạn còn lại của đầu tư ngắn hạn",
        _DEPOSIT_CLASSIFICATION,
        re.compile(r"\btien gui\b[^.!?]{0,120}\bky han goc\b[^.!?]{0,80}"
                   r"\bky han con lai\b[^.!?]{0,100}\bkhong qua\b"),
        re.compile(r"^(?=.*\bdau tu (?:tai chinh )?ngan han\b)(?=.*\b(?:con lai|con \d+ thang)\b)"
                   r"(?=.*\b(?:khong qua|toi da|trong (?:gioi han|nguong|pham vi)|khong vuot(?: qua)?|"
                   r"duoi|toi|den|nho hon|nam trong)\b)"),
        answer_request_terms=re.compile(r"\bdau tu (?:tai chinh )?ngan han\b"),
    ),
)


def requested_disclosure_aspects(question: str) -> list[DisclosureAspect]:
    text = _fold(question)
    return [aspect for aspect in _ASPECTS if aspect.request_terms.search(text)]


def inventory_policy_scenario(question: str) -> bool:
    text = _fold(question)
    if re.search(r"\b(?:bao nhieu|doanh thu|lai gop|lai sau thue|hien tai|con bao nhieu)\b", text):
        return False
    clauses = [clause.strip() for clause in re.split(r"[?!.;]+", text) if clause.strip()]
    return bool(
        _INVENTORY_SELLING_PRICE.search(text) and _INVENTORY_WRITEDOWN.search(text)
        and all(_INVENTORY_SELLING_PRICE.search(clause) or _INVENTORY_WRITEDOWN.search(clause)
                for clause in clauses)
    )


def apply_verified_inventory_policy(question: str, quotes: list[str]) -> str | None:
    """Render only the policy applications directly supported by the selected passages."""
    if not inventory_policy_scenario(question):
        return None
    aspects = requested_disclosure_aspects(question)
    if not aspects or not all(any(aspect.source_span(quote.splitlines()) for quote in quotes) for aspect in aspects):
        return None
    applications = {
        "cách tính giá xuất kho xăng dầu": "Khi tính giá xuất kho xăng dầu, công ty lấy giá của lô nhập trước.",
        "điều kiện lập dự phòng giảm giá hàng tồn kho": (
            "Công ty trích lập dự phòng giảm giá hàng tồn kho khi có bằng chứng tin cậy rằng "
            "giá trị thuần có thể thực hiện được thấp hơn giá gốc."
        ),
        "cách tính giá xuất kho xe bồn": "Với xe bồn, dùng giá thực tế đích danh của chính chiếc xe được bán.",
    }
    if not all(aspect.label in applications for aspect in aspects):
        return None
    return "\n\n".join(applications[aspect.label] for aspect in aspects)
