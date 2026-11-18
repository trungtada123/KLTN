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


_ASPECTS = (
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
