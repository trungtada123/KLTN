"""Literal, source-independent focus for news discovery and evidence selection.

This describes the user's request, never a verified event. In particular,
amount_literals contains unverified search hints, not facts to repeat as true.
Subject aliases come from a server-owned catalog and must actually occur in the
question. The same focus can be reused before downloads, retrieval and quoting.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace


@dataclass(frozen=True, slots=True)
class SearchFocus:
    subject_groups: tuple[tuple[str, ...], ...] = ()
    verification: bool = False
    amount_literals: tuple[str, ...] = ()
    event_groups: tuple[tuple[str, ...], ...] = ()
    search_queries: tuple[str, ...] = ()
    required_phrases: tuple[str, ...] = ()
    required_topic_groups: tuple[tuple[str, ...], ...] = ()
    event_anchors: tuple[str, ...] = ()
    corrected_subject: str | None = None
    fallback_search_query: str | None = None
    require_topic_passage: bool = False


_LITERAL_TOPIC_ALIASES = {
    "giai thuong": ("giải thưởng", "vinh danh", "đoạt giải", "nhận giải", "awards", "award"),
    "hang muc": ("hạng mục", "category", "categories"),
}

# Bilingual search vocabulary for project types. Company and partner names
# still come from the request, independently of these lexical alternatives.
_PROJECT_ALIASES = (
    ("nhà máy AI", "nhà máy trí tuệ nhân tạo", "AI Factory", "AI Factories"),
    ("trung tâm dữ liệu", "data center", "data centre"),
    ("nhà máy bán dẫn", "semiconductor plant", "semiconductor fab"),
)


def fold_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.casefold().replace("đ", "d"))
    plain = "".join(char for char in normalized if not unicodedata.combining(char))
    return " ".join(re.findall(r"[\w]+", plain))


def _contains(text: str, alias: str) -> bool:
    phrase = fold_text(alias)
    return bool(phrase and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text))


def project_aliases(project: str) -> tuple[str, ...]:
    folded = fold_text(project)
    return next((group for group in _PROJECT_ALIASES if any(
        fold_text(alias) == folded for alias in group
    )), (project,))


def literal_project_types(question: str) -> tuple[str, ...]:
    folded = fold_text(question)
    return tuple(group[0] for group in _PROJECT_ALIASES if any(
        _contains(folded, alias) for alias in group
    ))


# These are search alternatives for direction/event classes, not declarations
# that a company lost cash, market capitalization or its CEO's personal wealth.
# No mechanism, actor, cause, date or instrument is inferred from "mất".
_EVENT_CLASSES = (
    (
        ("mất", "bốc hơi", "thiệt hại", "lỗ", "giảm", "sụt", "sụt giảm", "lao dốc",
         "loss", "lost", "lose", "loses", "drop", "dropped", "decline", "declined",
         "decrease", "decreased", "fell", "fall", "slump", "wiped out"),
        "loss OR lost OR decline OR drop", "mất OR giảm OR bốc hơi",
    ),
    (
        ("tăng", "tăng trưởng", "bứt phá", "nhảy vọt", "gain", "gained", "rise", "rose",
         "surge", "surged", "growth", "grew"),
        "gain OR growth OR rise", "tăng OR tăng trưởng",
    ),
    (
        ("đầu tư", "rót vốn", "góp vốn", "huy động vốn", "invest", "investment", "investing",
         "funding", "capital injection", "fundraising"),
        "investment OR funding", "đầu tư OR huy động vốn",
    ),
    (
        ("cổ tức", "dividend", "dividends", "dividend payment"),
        "dividend", "cổ tức",
    ),
    (
        ("mua lại", "thâu tóm", "sáp nhập", "acquire", "acquisition", "merger", "takeover"),
        "acquisition OR merger", "mua lại OR sáp nhập",
    ),
    (
        ("hợp đồng", "ký kết", "contract", "agreement", "signed agreement"),
        "contract OR agreement", "hợp đồng OR ký kết",
    ),
)

_VERIFY = re.compile(
    r"\b(?:thuc hu|kiem chung|xac minh|co dung(?: la)?|dung khong|co that|tin don|"
    r"nghe noi|nghe bao|(?:toi|tui|minh|em) (?:moi )?nghe|hinh nhu|thi phai|"
    r"fact check|verify|verification|"
    r"is it true|true or false|rumou?r|heard)\b"
)
_DONT_VERIFY = re.compile(
    r"(?:\bkhong (?:can|muon|yeu cau)|\bdung|\bbo qua|\bdont|\bdo not)\s*$"
)

_NUMBER = r"[+-]?\d+(?:[.,]\d+)*"
_CURRENCY = r"(?:US\$|USD|VND|VNĐ|EUR|JPY|đô(?:\s+la)?|đôla|đô-la|đồng|dollars?|euros?|yen)"
_MONEY = re.compile(
    rf"(?<!\w)(?:{_NUMBER}\s*(?:nghìn|ngàn|triệu|tỷ|tỉ|nghin|ngan|trieu|ty|ti)\s*{_CURRENCY}"
    rf"|{_NUMBER}\s*(?:thousand|million|billion|trillion|bn)\s*(?:US\s+dollars?|{_CURRENCY})"
    rf"|(?:US\$|\$|€|£|¥)\s*{_NUMBER}(?:\s*(?:thousand|million|billion|trillion|bn))?"
    rf"|(?:USD|VND|VNĐ|EUR|JPY)\s*{_NUMBER}(?:\s*(?:thousand|million|billion|trillion|bn))?)"
    rf"(?!\w)",
    re.IGNORECASE,
)


def _verification(text: str) -> bool:
    return any(not _DONT_VERIFY.search(text[max(0, item.start()-50):item.start()])
               for item in _VERIFY.finditer(text))


def _aliases(group) -> tuple[str, ...]:
    values = (group,) if isinstance(group, str) else group
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        cleaned = " ".join(value.split())
        folded = fold_text(cleaned)
        if cleaned and len(cleaned) <= 160 and folded and folded not in seen:
            seen.add(folded)
            output.append(cleaned)
    return tuple(output[:8])


def _quote(text: str) -> str:
    return '"' + text.replace('"', "").replace("\\", " ").strip() + '"'


def _one_name_edit(typed: str, canonical: str) -> bool:
    if min(len(typed), len(canonical)) < 4 or abs(len(typed) - len(canonical)) > 1:
        return False
    if len(typed) == len(canonical):
        differences = [
            i for i, (left, right) in enumerate(zip(typed, canonical, strict=True)) if left != right
        ]
        if len(differences) == 1:
            return True
        if len(differences) == 2:
            left, right = differences
            return right == left + 1 and typed[left:right + 1] == canonical[left:right + 1][::-1]
        return False
    longer, shorter = sorted((typed, canonical), key=len, reverse=True)
    return any(longer[:i] + longer[i + 1:] == shorter for i in range(len(longer)))


def bind_literal_subject(
    focus: SearchFocus, mention: str, question: str, known_names: tuple[str, ...],
    *, topical: bool = False,
) -> SearchFocus:
    """Bind an explicit name and allow a single spelling edit for a unique known name."""
    literal = fold_text(mention)
    parts = literal.split()
    if not topical and (named := _NAMED_TOPIC_QUESTION.fullmatch(fold_text(question))):
        topical = named["subject"] == literal and bool(
            _BOARD_RESIGNATION_TOPIC.fullmatch(named["topic"])
        )
    topical_acronym = topical and _SUBJECT_ACRONYM.fullmatch(mention.strip())
    if (
        (not topical_acronym and not 2 <= len(parts) <= 5)
        or len(mention) > 100
        or (not topical_acronym and not all(word.isalpha() for word in parts))
        or not _contains(fold_text(question), literal)
    ):
        return focus
    exact = [name for name in known_names if fold_text(name) == literal]
    close = []
    if not exact and not topical_acronym:
        for name in known_names:
            canonical = fold_text(name).split()
            if canonical[1:] == parts[1:] and _one_name_edit(parts[0], canonical[0]):
                close.append(name)
    if (matches := exact or close) and len(matches) == 1:
        subject = matches[0]
    else:
        subject = mention.strip()
    return replace(
        focus,
        subject_groups=((subject,),),
        required_phrases=() if topical else (subject,),
        search_queries=(_quote(subject), subject),
        corrected_subject=subject if fold_text(subject) != literal else None,
    )


def literal_event_focus(
    event: str, topics: list[str], subject_groups: tuple[tuple[str, ...], ...],
) -> SearchFocus:
    """Search for a recovery clause's named subject and require direct source wording."""
    topic_groups = tuple(_LITERAL_TOPIC_ALIASES.get(fold_text(topic), (topic,)) for topic in topics)
    subject = _quote(event)
    variants = [subject]
    if topic_groups:
        variants = [
            f"{subject} " + " ".join(_quote(group[0]) for group in topic_groups),
            f"{subject} " + " ".join(_quote(group[-1]) for group in topic_groups),
            subject,
        ]
    return SearchFocus(
        subject_groups=subject_groups, verification=True, required_phrases=(event,),
        required_topic_groups=topic_groups,
        search_queries=tuple(dict.fromkeys(query[:500] for query in variants)),
    )


def bind_scoped_event(
    focus: SearchFocus, label: str, *, project: str | None, fiscal_year: int | None,
) -> SearchFocus:
    """Keep a literal project or dividend program during article selection."""
    subjects = " ".join(_quote(group[0]) for group in focus.subject_groups[:3])
    event = _quote(project or "cổ tức")
    year = f" {fiscal_year}" if fiscal_year else ""
    query = f"{subjects} {event}{year}".strip()
    if project:
        return replace(focus, event_anchors=(project,), search_queries=(query,))
    if fiscal_year:
        dividend_topics = ("cổ tức", "dividend")
        if label.startswith("cổ tức tiền mặt"):
            dividend_topics = (
                "cổ tức tiền mặt", "cổ tức bằng tiền mặt", "cash dividend",
                f"cổ tức năm {fiscal_year} bằng tiền mặt",
            )
        return replace(
            focus,
            required_topic_groups=(dividend_topics, (str(fiscal_year),)),
            search_queries=(f"{subjects} {_quote(label)}".strip(), query),
        )
    return focus


_ANCHOR_SEPARATOR = re.compile(
    r"\b(?:cua|tai|o|voi|hop tac|doi tac|with|in|at|partnership|collaboration)\b"
)
_ANCHOR_TERMS = re.compile(r"\b(?:[A-Z]{2,}[A-Z0-9-]*|[A-Z][a-z]{2,}[\w-]*)\b")
_ANCHOR_GENERIC = frozenset({"vn", "viet nam", "vietnam"})
_TOPIC_CONNECTOR = re.compile(r"\b(?:của|tại|ở|với|về|in|at|with)\b", re.I)
_IPO_REQUEST = re.compile(
    r"\b(?:len san lan dau|chao ban co phieu lan dau|niem yet lan dau|ipo)\b"
)
_REGULATORY_REQUEST = re.compile(
    r"\b(?:quy dinh|dieu kien|luat|nghi dinh|thong tu|regulation|requirements)\b"
)
_PROPOSAL_SCOPE = re.compile(
    r"^(?P<action>kien nghi|de xuat|khuyen nghi|gop y) (?:cua )?"
    r"(?P<actor>.+?) (?:doi voi|lien quan den|ve) (?P<topic>.+)$"
)
_PROPOSAL_ACTION = re.compile(r"^(?P<action>kien nghi|de xuat|khuyen nghi|gop y) (?P<topic>.+)$")
_LEADING_PROPOSAL_ACTOR = re.compile(
    r"^(?P<actor>[A-Z][A-Z0-9]{2,9})\s+(?:(?:vừa|mới|đã)\s+)?"
    r"(?i:kiến nghị|đề xuất|khuyến nghị|góp ý)\s+"
)
_LOCATION_SEPARATOR = re.compile(r"\s+(?:tại|ở|o)\s+", re.I)
_PROPOSAL_ALIASES = ("kiến nghị", "đề xuất", "khuyến nghị", "góp ý")
_SUBJECT_ACRONYM = re.compile(r"[A-Z][A-Z0-9]{2,9}")
_VIETNAM_ALIASES = ("Việt Nam", "Vietnam", "VN")
_VIETNAM_IPO_ALIASES = (*_VIETNAM_ALIASES, "Luật Chứng khoán", "Quốc hội")
_RIGHTS_OFFER_TRIGGERS = (
    "co dong hien huu", "phat hanh cho co dong", "chao ban cho co dong", "quyen mua co phieu",
    "rights offering", "rights issue",
)
_EQUITY_OFFER_QUANTITY = r"(?:(?:\d[\d ]* (?:nghin |ngan |trieu |ty )?|bao nhieu ))?"
_PRIVATE_EQUITY_OFFERING = re.compile(
    r"\b(?:(?:chao ban|ban|phat hanh) "
    rf"(?:rieng le (?:moi )?{_EQUITY_OFFER_QUANTITY}(?:co phieu|co phan)|"
    rf"{_EQUITY_OFFER_QUANTITY}(?:co phieu|co phan) rieng le)|"
    r"private placement(?: of shares)?)\b"
)
_PRIVATE_EQUITY_ALIASES = (
    "chào bán riêng lẻ cổ phiếu", "bán riêng lẻ cổ phiếu", "phát hành riêng lẻ cổ phiếu",
    "chào bán cổ phiếu riêng lẻ", "phát hành cổ phiếu riêng lẻ", "cổ phiếu riêng lẻ",
    "chào bán riêng lẻ", "phát hành riêng lẻ", "private placement",
)
_PRIVATE_EQUITY_TERMS = ("cổ phiếu", "cổ phần", "shares", "equity", "common stock")


def is_private_equity_offering(text: str) -> bool:
    return bool(_PRIVATE_EQUITY_OFFERING.search(fold_text(text)))


_TAX_DECLARATION_TERMS = (
    "khai sai thuế", "kê khai sai thuế", "khai thiếu thuế", "kê khai thiếu thuế",
    "khai sai dẫn đến thiếu thuế", "khai sai dẫn đến thiếu số tiền thuế",
    "khai sai căn cứ tính thuế", "kê khai không đúng dẫn đến thiếu thuế",
)
_SANCTION_TERMS = ("bị phạt", "xử phạt", "phạt tiền", "tiền phạt", "xử phạt hành chính")
_TAX_DECLARATION = r"(?:ke )?khai (?:sai|thieu) (?:so tien |can cu tinh )?thue"
_SANCTION = r"(?:bi xu ly|bi (?:xu )?phat|xu phat|tien phat|phat tien)"
_TAX_DECLARATION_REQUEST = re.compile(rf"\b{_TAX_DECLARATION}\b")
_SANCTION_REQUEST = re.compile(rf"\b{_SANCTION}\b")
_TAX_PENALTY_TOPIC = re.compile(
    rf"(?:(?:viec )?{_SANCTION} (?:(?:vi|do) )?)?{_TAX_DECLARATION}(?: {_SANCTION})?"
)
_ROBOTICS_COMPETITION = (
    r"(?:(?:cuoc thi|hoi thi|giai dau|san choi) (?:ai (?:va )?)?robot(?:ics)?"
    r"|(?:ai (?:and )?)?robotics (?:competition|challenge|contest))"
)
_ROBOTICS_COMPETITION_TERMS = (
    "cuộc thi robotics", "cuộc thi robot", "sân chơi robotics", "sân chơi robot",
    "hội thi robotics", "giải đấu robotics", "robotics competition", "robotics challenge",
    "robotics contest",
)
_BOND_WITH_WARRANT_TERMS = ("trái phiếu kèm chứng quyền", "bonds with warrants")
_SHAREHOLDER_VOTE_TERMS = ("lấy ý kiến", "xin ý kiến", "lấy biểu quyết", "shareholder vote")
_PARTNERSHIP_TERMS = ("hợp tác", "bắt tay", "ký kết", "partnership", "collaboration")
_STAKE_PURCHASE_TERMS = ("mua", "mua lại", "nhận chuyển nhượng", "acquire", "purchase")
_STAKE_SALE_TERMS = ("bán", "chuyển nhượng", "thoái vốn", "sell", "divest")
_BOND_VOTE_TOPIC = re.compile(
    r"(?:chot danh sach co dong (?:de )?)?(?:(?:lay|xin) y kien "
    r"(?:(?:sua(?: doi)? (?:phuong an )?)|ve )?)?trai phieu kem chung quyen"
)
_NAMED_TOPIC_QUESTION = re.compile(
    r"(?:(?:theo|chi (?:xem|doc|dung)) (?:tin (?:trong kho|da luu)|kho) )?"
    r"(?P<subject>[\w ]{2,100}?) co tin gi moi ve (?P<topic>[\w ]{3,100})"
)
_TOPIC_FRAMING = re.compile(
    r"\b(?:hom nay|hom qua|gan day|moi nhat|ngay|tuan|thang|nam|neu|va|hoac|"
    r"tai sao|vi sao|the nao|ra sao|bao nhieu|tim them|dan link|trich nguon)\b"
)


def bind_partner_pair(focus: SearchFocus, question: str, names: tuple[str, ...]) -> SearchFocus:
    """Bind both named parties when the question asks about their collaboration."""
    if len(names) != 2 or focus.required_phrases or focus.amount_literals or focus.event_anchors:
        return focus
    folded_names = tuple(fold_text(name) for name in names)
    if len(set(folded_names)) != 2 or any(not 2 <= len(name) <= 100 for name in folded_names):
        return focus
    folded = fold_text(question)
    partnership = r"(?:hop tac|bat tay|ky ket)"
    first, second = map(re.escape, folded_names)
    if not any(re.search(
        rf"\b{left} (?:(?:va|voi) {right} (?:(?:da|vua) )?{partnership}"
        rf"|(?:(?:da|vua|co tin gi moi ve) )?{partnership} voi {right})\b", folded,
    ) for left, right in ((first, second), (second, first))):
        return focus
    search = " ".join(_quote(name) for name in names)
    return replace(
        focus,
        subject_groups=tuple((name,) for name in names),
        event_anchors=names,
        required_topic_groups=(_PARTNERSHIP_TERMS,),
        search_queries=(f"{search} hợp tác", search),
        require_topic_passage=True,
    )


def bind_stake_transaction(
    focus: SearchFocus, question: str, names: tuple[str, ...],
) -> SearchFocus:
    """Keep both named parties and the direction of an explicit equity transfer."""
    if len(names) != 2 or focus.required_phrases or focus.amount_literals or focus.event_anchors:
        return focus
    folded_names = tuple(fold_text(name) for name in names)
    if len(set(folded_names)) != 2 or any(not 2 <= len(name) <= 100 for name in folded_names):
        return focus
    folded = fold_text(question)
    actor, target = map(re.escape, folded_names)
    direction = re.search(
        rf"\b{actor} (?:(?:muon|du kien|da|se) )?(?P<action>mua|ban|thoai von|chuyen nhuong) "
        rf"[^.!?]{{0,80}}\b(?:co phan|co phieu|von dieu le) (?:cua |tai )?{target}\b",
        folded,
    )
    if not direction:
        return focus
    purchase = direction["action"] == "mua"
    search = " ".join(_quote(name) for name in names)
    action = "mua cổ phần" if purchase else "chuyển nhượng cổ phần"
    return replace(
        focus,
        subject_groups=tuple((name,) for name in names),
        event_anchors=names,
        required_topic_groups=(
            _STAKE_PURCHASE_TERMS if purchase else _STAKE_SALE_TERMS,
            ("cổ phần", "cổ phiếu", "vốn điều lệ", "shares", "stake"),
        ),
        search_queries=(f"{search} {action}",),
        require_topic_passage=True,
    )
# Search vocabulary only. A match must still be present in the publisher text.
_RECENT_TOPIC_ALIASES = (
    (
        ("huy dong von", "nha dau tu rieng le", "chao ban rieng le", "co phieu rieng le"),
        ("chào bán riêng lẻ", "cổ phiếu riêng lẻ", "phát hành riêng lẻ", "private placement"),
    ),
    (
        ("kiem soat rui ro", "quan tri rui ro", "rui ro lai suat"),
        ("rủi ro lãi suất", "IRRBB", "interest rate risk"),
    ),
    (
        _RIGHTS_OFFER_TRIGGERS,
        ("cổ đông hiện hữu", "thực hiện quyền mua", "tỷ lệ thực hiện quyền", "rights offering",
         "cổ phiếu cho cổ đông"),
    ),
    (
        ("len san lan dau", "chao ban co phieu lan dau", "ipo", "niem yet lan dau"),
        ("IPO", "chào bán cổ phiếu lần đầu", "chào bán lần đầu ra công chúng",
         "đưa cổ phiếu lần đầu ra công chúng"),
    ),
    (
        ("ke nhiem ceo", "ke nhiem giam doc dieu hanh", "thay ceo",
         "ceo succession", "ceo transition"),
        ("kế nhiệm CEO", "CEO transition", "Interim CEO", "interim Chief Executive Officer"),
    ),
    (
        ("basel",),
        ("Basel", "BCBS", "Basel Committee on Banking Supervision"),
    ),
)
_DIVIDEND_PLAN_ALIASES = (
    "phương án cổ tức", "phương án trả cổ tức", "phương án chi trả cổ tức",
    "kế hoạch cổ tức", "kế hoạch trả cổ tức", "kế hoạch chi trả cổ tức",
)
_BUSINESS_TOPIC = r"(?:hoat dong kinh doanh|kinh doanh|business operations)"
_BUSINESS_NEWS = re.compile(
    rf"\b(?:tin(?: (?:tuc|gi|moi))* (?:ve )?(?P<topic>{_BUSINESS_TOPIC})|business news)\b"
)
_BUSINESS_LIST_ITEM = rf"(?:{_BUSINESS_TOPIC}|doanh thu|loi nhuan|hop dong|co tuc)"
_BUSINESS_ALTERNATIVES = re.compile(
    rf"\b(?:ve|about) (?P<items>(?:{_BUSINESS_LIST_ITEM} ){{1,3}}(?:hoac|or) "
    rf"{_BUSINESS_LIST_ITEM})\b"
)
_BUSINESS_EVIDENCE = (
    "kết quả kinh doanh", "doanh thu", "lợi nhuận", "sản lượng", "đơn hàng",
    "ký hợp đồng", "trúng thầu", "ra mắt sản phẩm", "ra mắt dịch vụ", "mở rộng sản xuất",
    "revenue", "earnings", "signed a contract", "product launch",
)
_REGISTERED_SHARE_TRADE = re.compile(
    r"(?:giao dich )?dang ky (?:giao dich )?"
    r"(?P<side>mua|ban)(?: (?:co phieu|co phan|quyen mua(?: co phieu)?))?"
)
_REGISTERED_PURCHASE = ("đăng ký mua", "đăng ký nhận chuyển nhượng")
_REGISTERED_SALE = ("đăng ký bán", "đăng ký chuyển nhượng")

_BRAND_RANKING = re.compile(
    r"\b(?:bang xep hang|xep hang|top) (?:[0-9]+ )?(?:cac )?thuong hieu "
    r"(?:cua )?(?P<publisher>forbes(?: viet nam)?)$"
)
_BRAND_RANKING_TERMS = ("thương hiệu", "brand", "brands")
_RANKING_TERMS = ("xếp hạng", "đứng thứ", "top", "dẫn đầu", "ranked", "ranking")


_BOARD_ROLE = r"(?:hdqt|hoi dong quan tri)"
_BOARD_RESIGNATION_TOPIC = re.compile(
    rf"(?:viec )?(?:mot )?thanh vien (?:{_BOARD_ROLE} (?:xin |nop don )?tu nhiem|"
    rf"roi {_BOARD_ROLE})"
)
_BOARD_MEMBER_TERMS = ("thành viên HĐQT", "thành viên Hội đồng quản trị")
_BOARD_RESIGNATION_TERMS = ("xin từ nhiệm", "đơn từ nhiệm")
_BOARD_DEPARTURE_TERMS = ("rời HĐQT", "rời Hội đồng quản trị")


def _recent_topic_group(phrase: str, original: str) -> tuple[str, ...]:
    for triggers, aliases in _RECENT_TOPIC_ALIASES:
        matches = any(_contains(phrase, trigger) for trigger in triggers)
        if triggers == _RIGHTS_OFFER_TRIGGERS and phrase in {
            "phat hanh co phieu", "chao ban co phieu", "share issuance",
        }:
            matches = any(_contains(original, trigger) for trigger in triggers)
        if matches:
            if _contains(phrase, "huy dong von") and not _contains(original, "rieng le"):
                continue
            if (
                _contains(phrase, "kiem soat rui ro") or _contains(phrase, "quan tri rui ro")
            ) and not _contains(original, "rui ro lai suat"):
                continue
            return aliases
    return (phrase,)


def _recent_topic_groups(phrase: str, original: str) -> tuple[tuple[str, ...], ...]:
    if re.fullmatch(_BUSINESS_TOPIC, phrase) or phrase == "business news":
        return (_BUSINESS_EVIDENCE,)
    if re.fullmatch(
        r"(?:(?:huy dong|hoan tat|hoan thanh|ky ket|thu xep) )?(?:khoan )?vay hop von|syndicated loan",
        phrase,
    ):
        return (("khoản vay hợp vốn", "vay hợp vốn", "syndicated loan"),)
    if trade := _REGISTERED_SHARE_TRADE.fullmatch(phrase):
        side = trade["side"]
        if re.search(rf"\bdang ky (?:giao dich )?{side}\b", original):
            actions = _REGISTERED_PURCHASE if side == "mua" else _REGISTERED_SALE
            assets = ("quyền mua",) if _contains(original, "quyen mua") else ("cổ phiếu", "cổ phần")
            return actions, assets
    # These reporting phrases name the same dividend plan. Match the complete
    # topic so cash/share qualifiers keep their more specific source contract.
    if phrase in {fold_text(alias) for alias in _DIVIDEND_PLAN_ALIASES}:
        return (_DIVIDEND_PLAN_ALIASES,)
    if _PRIVATE_EQUITY_OFFERING.fullmatch(phrase):
        return _PRIVATE_EQUITY_ALIASES, _PRIVATE_EQUITY_TERMS
    if re.fullmatch(_ROBOTICS_COMPETITION, phrase):
        return (_ROBOTICS_COMPETITION_TERMS,)
    if re.fullmatch(r"hop tac (?:ve |trong )?(?:san xuat|phat trien) thep", phrase):
        return (
            (*_PARTNERSHIP_TERMS, "phối hợp"),
            ("sản xuất thép", "loại thép", "dòng thép", "mác thép", "steel production"),
        )
    if _TAX_DECLARATION_REQUEST.search(original) and _SANCTION_REQUEST.search(original):
        if _TAX_PENALTY_TOPIC.fullmatch(phrase):
            return _TAX_DECLARATION_TERMS, _SANCTION_TERMS
        if _SANCTION_REQUEST.fullmatch(phrase):
            return (_SANCTION_TERMS,)
    if _BOARD_RESIGNATION_TOPIC.fullmatch(phrase):
        if not _contains(phrase, "roi"):
            return _BOARD_MEMBER_TERMS, _BOARD_RESIGNATION_TERMS
        return (
            (*_BOARD_MEMBER_TERMS, "thành viên rời HĐQT", "thành viên rời Hội đồng quản trị"),
            (*_BOARD_RESIGNATION_TERMS, *_BOARD_DEPARTURE_TERMS),
        )
    if match := re.fullmatch(r"(.+?) (?:da )?(?:tang von|nang von dieu le)", phrase):
        if 2 <= len(match[1].split()) <= 7:
            return (
                (_display_phrase(match[1], original),),
                ("tăng vốn", "tăng vốn điều lệ", "nâng vốn điều lệ", "nâng vốn"),
            )
    if match := re.fullmatch(r"(?:vu )?(?:rut von khoi|thoai von tai) (.+)", phrase):
        if 2 <= len(match[1].split()) <= 7:
            return (
                ("rút vốn", "rút sạch vốn", "rút toàn bộ vốn", "thoái vốn", "thoái toàn bộ vốn"),
                (_display_phrase(match[1], original),),
            )
    if phrase in _ANCHOR_GENERIC:
        return (_VIETNAM_ALIASES,)
    return (_recent_topic_group(phrase, original),)


def _display_phrase(phrase: str, original: str) -> str:
    """Recover the user's spelling for an already matched, normalized phrase."""
    words = list(re.finditer(r"\w+", unicodedata.normalize("NFC", original)))
    normalized = fold_text(phrase)
    length = len(normalized.split())
    for start in range(len(words) - length + 1):
        candidate = " ".join(match[0] for match in words[start:start + length])
        if fold_text(candidate) == normalized:
            return candidate
    return phrase


def bind_named_proposal(
    focus: SearchFocus, event: str | None, question: str, subject: str,
) -> SearchFocus:
    """Keep the named actor, proposal, object and place in a natural-language event."""
    if focus.required_phrases or focus.amount_literals or (event and len(event) > 160):
        return focus
    original = fold_text(question)
    normalized = fold_text(event or "")
    if not subject and (named := _LEADING_PROPOSAL_ACTOR.match(question.lstrip())):
        subject = named["actor"]
    actor = fold_text(subject)
    if not actor or (normalized and not _contains(original, normalized)):
        return focus
    recycle = re.fullmatch(r"ty le tai che dien thoai(?: di dong)?", normalized)
    if recycle and re.search(
        r"\b" + re.escape(actor) + r" (?:kien nghi|de xuat) (?:giam|dieu chinh) "
        r"ty le tai che dien thoai\b", original,
    ):
        return replace(
            focus,
            subject_groups=focus.subject_groups or ((subject,),),
            required_topic_groups=(
                ("tỷ lệ tái chế", "nghĩa vụ tái chế"), ("điện thoại",), _PROPOSAL_ALIASES,
            ),
            search_queries=(f"{subject} tỷ lệ tái chế điện thoại",),
            fallback_search_query=f"{subject} tái chế điện thoại",
            require_topic_passage=True,
        )
    proposal = _PROPOSAL_SCOPE.fullmatch(normalized)
    if proposal:
        if not (actor == proposal["actor"] or any(
            _contains(proposal["actor"], alias)
            for group in focus.subject_groups for alias in group
        )):
            return focus
    else:
        actor_prefix = r"(?<!\w)" + re.escape(actor) + r" (?:vua |moi |da )?"
        if not _PROPOSAL_ACTION.fullmatch(normalized):
            for clause in re.split(r"[.!?;]", question):
                match = re.search(actor_prefix + r"(.+)", fold_text(clause))
                if match and _PROPOSAL_ACTION.fullmatch(match[1]) and (
                    not normalized or _contains(match[1], normalized)
                ):
                    normalized = re.sub(r"\b(?:the nao|ra sao|nhu the nao)$", "", match[1]).strip()
                    break
        proposal = _PROPOSAL_ACTION.fullmatch(normalized)
        if not proposal or not re.search(
            actor_prefix + re.escape(normalized) + r"(?!\w)", original,
        ):
            return focus
    # Keep accents while splitting the location. "tái" (re-) and "tại" (at)
    # have the same folded spelling.
    shown_scope = _display_phrase(proposal["topic"], question)
    parts = _LOCATION_SEPARATOR.split(shown_scope, maxsplit=1)
    topic = re.sub(r"^viec\s+", "", fold_text(parts[0]))
    location = fold_text(parts[1]) if len(parts) == 2 else ""
    if not location and re.search(r"\b(?:tai|o) viet nam\b", original):
        location = "viet nam"
    if not topic or len(topic.split()) < 2:
        return focus
    shown_topic = _display_phrase(topic, question)
    groups = [(shown_topic,)]
    # An obligation concerning recycling can be reported as a mandatory rate.
    if match := re.fullmatch(
        r"(?:thay doi |dieu chinh )?(?:nghia vu|ty le(?: bat buoc)?) tai che (.+)", topic,
    ):
        item = _display_phrase(match[1], question)
        groups = [("nghĩa vụ tái chế", "tỷ lệ tái chế", "tái chế bắt buộc"), (item,)]
        shown_topic = f"tái chế {_display_phrase(match[1].removesuffix(' cu'), question)}"
    groups.append(_PROPOSAL_ALIASES)
    if location:
        groups.append(
            (*_VIETNAM_ALIASES, "người Việt") if location in _ANCHOR_GENERIC
            else (_display_phrase(location, question),)
        )
    short = f"{subject} {shown_topic}"[:500]
    full = f"{short} {_display_phrase(proposal['action'], question)}"
    if location:
        full += f" {_display_phrase(location, question)}"
    return replace(
        focus,
        subject_groups=focus.subject_groups or ((subject,),),
        required_topic_groups=tuple(groups),
        search_queries=(full,),
        fallback_search_query=short,
        require_topic_passage=True,
    )


def bind_recent_topics(
    focus: SearchFocus, topics: list[str], question: str, issuers: tuple[str, ...],
    *, event: str | None = None,
) -> SearchFocus:
    """Carry literal topics into a recent-news search, including issuer-free topics."""
    if focus.event_anchors or focus.required_topic_groups:
        return focus
    original = fold_text(question)
    named = _NAMED_TOPIC_QUESTION.fullmatch(original)
    bound_named_topic = False
    if named and focus.subject_groups and all(
        any(_contains(named["subject"], alias) for alias in group) for group in focus.subject_groups
    ) and not focus.verification:
        # Keep the explicitly named business unit even if the plan only
        # resolved its listed parent. Preserve literal topic words on fallback.
        topic = named["topic"]
        subject = named["subject"]
        known_subjects = {fold_text(alias) for group in focus.subject_groups for alias in group}
        if subject not in known_subjects:
            focus = replace(focus, subject_groups=((_display_phrase(subject, question),),))
        topic_is_specific = (
            2 <= len(topic.split()) <= 8 and not _TOPIC_FRAMING.search(topic)
        ) or _BOARD_RESIGNATION_TOPIC.fullmatch(topic)
        if not (event or topics) and topic_is_specific:
            event = topic
        bound_named_topic = bool(event or topics)
    tax_penalty = bool(
        _TAX_DECLARATION_REQUEST.search(original) and _SANCTION_REQUEST.search(original)
    )
    private_equity = is_private_equity_offering(original)
    # A complete compound at the end of the question can survive a missing
    # planner topic. Leave additional qualifiers to the plan's topic groups.
    robotics_competition = bool(re.search(rf"\b{_ROBOTICS_COMPETITION}$", original))
    bond_vote = bool(
        _contains(original, _BOND_WITH_WARRANT_TERMS[0])
        and _contains(original, "chot danh sach co dong")
        and any(_contains(original, term) for term in _SHAREHOLDER_VOTE_TERMS)
    )
    if focus.required_phrases:
        # A literal subject remains required via its subject group when the
        # user's text independently supplies a topic.
        grounded_topic = (
            tax_penalty or robotics_competition or private_equity or bond_vote or bound_named_topic
        )
        if not (
            grounded_topic
            and not focus.verification
            and focus.subject_groups == (focus.required_phrases,)
        ):
            return focus
        focus = replace(focus, required_phrases=())
    original_words = set(original.split())
    topics = [
        topic for topic in topics
        if fold_text(topic) and set(fold_text(topic).split()) <= original_words
    ]
    # The planner can supply both compact topics and an event that repeats
    # them in a full sentence. Requiring that sentence undoes topic matching.
    event_repeats_topics = (
        event and len(topics) > 1 and all(_contains(fold_text(event), topic) for topic in topics)
        and not _LOCATION_SEPARATOR.search(event)
    )
    if event and not event_repeats_topics:
        topics.append(event)
    if not topics:
        if alternatives := _BUSINESS_ALTERNATIVES.search(original):
            topics.extend(re.findall(_BUSINESS_LIST_ITEM, alternatives["items"]))
        elif business := _BUSINESS_NEWS.search(original):
            topics.append(business["topic"] or "business news")
    groups: list[tuple[str, ...]] = []
    ipo_policy = bool(_IPO_REQUEST.search(original) and _REGULATORY_REQUEST.search(original))
    if ipo_policy:
        groups.extend((
            _recent_topic_group("ipo", original),
            ("quy định", "điều kiện", "Luật Chứng khoán", "sửa thủ tục",
             "IPO rules", "listing requirements"),
        ))
        if any(_contains(original, name) for name in ("viet nam", "vietnam")):
            groups.append(_VIETNAM_IPO_ALIASES)
    if tax_penalty:
        groups.extend((_TAX_DECLARATION_TERMS, _SANCTION_TERMS))
    if bond_vote:
        groups.extend((_BOND_WITH_WARRANT_TERMS, _SHAREHOLDER_VOTE_TERMS))
    if private_equity:
        groups.extend((_PRIVATE_EQUITY_ALIASES, _PRIVATE_EQUITY_TERMS))
    if robotics_competition:
        groups.append(_ROBOTICS_COMPETITION_TERMS)
    for topic in topics:
        text = fold_text(topic)
        displayed = _display_phrase(text, question)
        phrases = [fold_text(part) for part in _TOPIC_CONNECTOR.split(displayed)]
        for issuer in issuers:
            name = fold_text(issuer)
            if name:
                phrases = [
                    " ".join(re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", p).split())
                    for p in phrases
                ]
        # A planner can omit connecting words or repeat an issuer in its topic.
        # Require the actual terms to occur in the original clause.
        if not set(text.split()) <= original_words:
            continue
        if ranking := _BRAND_RANKING.search(text):
            for group in (_BRAND_RANKING_TERMS, _RANKING_TERMS, (ranking["publisher"],)):
                if group not in groups:
                    groups.append(group)
            continue
        for phrase in phrases:
            if not phrase or len(phrase) > 100:
                continue
            if bond_vote and (
                _BOND_VOTE_TOPIC.fullmatch(phrase)
                or phrase in {"lay y kien", "xin y kien", "chot danh sach co dong"}
            ):
                continue
            if private_equity and phrase in {
                "co phieu", "co phan", "rieng le", "chao ban rieng le",
            }:
                continue
            if robotics_competition and phrase in {"cuoc thi", "robot", "robotics", "san choi"}:
                continue
            if ipo_policy and (
                _IPO_REQUEST.search(phrase) or _REGULATORY_REQUEST.search(phrase)
                or phrase in {"len san", "chao ban co phieu", "doanh nghiep", *_ANCHOR_GENERIC}
            ):
                continue
            for group in _recent_topic_groups(phrase, original):
                if group not in groups:
                    groups.append(group)
    if not groups or len(groups) > 4:
        return focus
    if any("IPO" in group for group in groups) and _VIETNAM_ALIASES in groups:
        groups[groups.index(_VIETNAM_ALIASES)] = _VIETNAM_IPO_ALIASES
    subjects = " ".join(group[0] for group in focus.subject_groups[:3])
    # A literal list ending in an alternative can be answered by any listed
    # topic. Preserve compound groups that need evidence for both parts.
    if len(topics) == len(groups) and len(groups) >= 2 and _BUSINESS_EVIDENCE in groups:
        ordered = sorted(map(fold_text, topics), key=original.find)
        prefix = " ".join(ordered[:-1])
        if any(_contains(original, f"{prefix} {joiner} {ordered[-1]}") for joiner in ("hoac", "or")):
            queries = tuple(
                f"{subjects} {_display_phrase(group[0], question)}".strip() for group in groups
            )
            return replace(
                focus,
                required_topic_groups=(tuple(dict.fromkeys(term for group in groups for term in group)),),
                search_queries=queries,
                require_topic_passage=True,
            )
    keywords = " ".join(_display_phrase(group[0], question) for group in groups)
    query = f"{subjects} {keywords}".strip()
    # Keep the core topic and any issuer. For issuer-free requests, keep a
    # second anchor so the fallback does not turn into general news.
    lead = groups[0]
    alternate = lead[1] if len(lead) > 1 else lead[0]
    if subjects and len(groups) > 1:
        short = f"{subjects} {_display_phrase(groups[-1][0], question)}"
    elif subjects:
        short = f"{subjects} {_display_phrase(alternate, question)}"
    else:
        anchors = [lead[0], groups[-1][0]] if len(groups) > 2 else [alternate]
        short = " ".join(_display_phrase(anchor, question) for anchor in anchors)
    short = short[:500]
    return replace(
        focus,
        required_topic_groups=tuple(groups),
        search_queries=(query, f"{query} tin mới"),
        fallback_search_query=short if short != query else None,
        require_topic_passage=True,
    )


def bind_named_event(
    focus: SearchFocus, event: str, question: str, issuers: tuple[str, ...],
) -> SearchFocus:
    """Keep distinct, literal project and place/partner phrases from a request."""
    if focus.required_phrases or focus.amount_literals or not 1 <= len(event) <= 160:
        return focus
    folded = fold_text(question)
    named = {fold_text(item[0]) for item in _ANCHOR_TERMS.finditer(question)}
    event_text = fold_text(event)
    if _BRAND_RANKING.search(event_text):
        return focus
    for issuer in issuers:
        name = fold_text(issuer)
        if name:
            event_text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", event_text)
    anchors = tuple(dict.fromkeys(
        phrase for part in _ANCHOR_SEPARATOR.split(event_text)
        if (phrase := " ".join(part.split())) and phrase not in _ANCHOR_GENERIC
    ))
    if (
        not 2 <= len(anchors) <= 4
        or not any(len(phrase.split()) >= 2 for phrase in anchors)
        or not any(set(phrase.split()) & named for phrase in anchors)
        or not all(_contains(folded, phrase) for phrase in anchors)
        or any(len(phrase.split()) > 8 or any(ch.isdigit() for ch in phrase) for phrase in anchors)
    ):
        return focus
    anchors = tuple(sorted(anchors, key=lambda phrase: -len(phrase.split())))
    subjects = " ".join(_quote(group[0]) for group in focus.subject_groups[:3])
    terms = " ".join(_quote(_display_phrase(phrase, question)) for phrase in anchors)
    return replace(focus, event_anchors=anchors, search_queries=(
        f"{subjects} {terms}".strip(),
        f"{subjects} {terms} latest announcement".strip(),
    ))


def _english_money(literal: str) -> str:
    """A search-only translation preserving digits and denomination ambiguity."""
    text = fold_text(literal)
    number = re.search(_NUMBER, literal)
    if number is None:
        return literal
    scale = next((english for vietnamese, english in (
        (("nghin", "ngan"), "thousand"), (("trieu",), "million"), (("ty", "ti"), "billion"),
    ) if any(re.search(r"\b" + word + r"\b", text) for word in vietnamese)), None)
    if scale is None:
        return literal
    # The user's colloquial "đô" does not prove USD rather than another dollar.
    if re.search(r"\b(?:do|dola|dollar|dollars)\b", text):
        currency = "dollars"
    elif re.search(r"\busd\b", text):
        currency = "USD"
    elif re.search(r"\b(?:dong|vnd|vndong)\b", text):
        currency = "VND"
    elif re.search(r"\b(?:eur|euro|euros)\b", text):
        currency = "EUR"
    elif re.search(r"\b(?:jpy|yen)\b", text):
        currency = "JPY"
    else:
        return literal
    return f"{number.group()} {scale} {currency}"


def build_search_focus(question: str, tickers=(), subject_alias_groups=()) -> SearchFocus:
    """Extract only literal subjects, event classes and unverified money hints.

    Extra query variants deliberately omit the amount: a user may have heard
    the number incorrectly. Callers should not hard-filter an otherwise relevant
    event by exact amount, nor declare its truth from this request metadata.
    """
    text = fold_text(question[:4000])
    groups: list[tuple[str, ...]] = []
    seen: set[str] = set()
    for supplied in subject_alias_groups:
        group = _aliases(supplied)
        if not group or not any(_contains(text, alias) for alias in group):
            continue
        identities = {fold_text(alias) for alias in group}
        if identities & seen:
            continue
        seen.update(identities)
        groups.append(group)
    for ticker in tickers:
        if not isinstance(ticker, str) or not _contains(text, ticker):
            continue
        group = _aliases((ticker,))
        if group and fold_text(group[0]) not in seen:
            seen.add(fold_text(group[0]))
            groups.append(group)
    groups = groups[:8]
    amounts = tuple(dict.fromkeys(m.group() for m in _MONEY.finditer(question[:4000])))[:4]
    # Event verbs retain accents: Vietnamese "mặt" (cash/face) and
    # "mất" (lost) are different meanings even though both fold to "mat".
    # Folding is useful for catalog names, but must not invent a loss event.
    literal = " ".join(unicodedata.normalize("NFC", question[:4000]).casefold().split())
    events = tuple(item for item in _EVENT_CLASSES if any(
        re.search(r"(?<!\w)" + re.escape(alias.casefold()) + r"(?!\w)", literal)
        for alias in item[0]
    ))[:4]
    verification = _verification(text)
    subjects = " ".join(_quote(group[0]) for group in groups[:4])
    event_vi = " ".join(f"({item[2]})" for item in events)
    event_en = " ".join(f"({item[1]})" for item in events)
    literal_money = " ".join(_quote(amount) for amount in amounts[:2])
    english_money = " ".join(_quote(_english_money(amount)) for amount in amounts[:2])
    queries: list[str] = []
    if subjects:
        if events or amounts:
            queries.extend((f"{subjects} {event_vi} {literal_money}",
                            f"{subjects} {event_en} {english_money}"))
            # Related event search remains useful when the remembered figure is
            # wrong. Never replace it with unrelated same-company latest news.
            queries.append(f"{subjects} {event_en}" if events
                           else f"{subjects} {literal_money} fact check")
        else:
            queries.append(f"{subjects} {'fact check' if verification else 'latest news'}")
    bounded = tuple(dict.fromkeys(
        " ".join(query.split())[:500] for query in queries if query.strip()
    ))
    return SearchFocus(
        tuple(groups), verification, amounts, tuple(item[0] for item in events), bounded,
    )
