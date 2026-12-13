"""Recognize explicit evidence needs in common multi-part news questions."""

from __future__ import annotations

import re
import unicodedata

from app.contexts.news.application.event_scope import (
    asks_dividend_form_choice,
    asks_dividend_revision,
    dividend_fiscal_years,
    named_news_scope,
    normalize_dividend_question,
    saved_project_history,
)
from app.contexts.news.application.search_focus import is_private_equity_offering, project_aliases
from app.contexts.news.domain.models import NewsDocument

_FX_SWAP = re.compile(
    r"\b(?:hoan doi (?:(?:giua )?ngoai te|giua cac dong tien|tien te)|"
    r"(?:fx|foreign exchange|currency) swaps?)\b"
)
_SWAP_TENOR_ASK = re.compile(
    r"\b(?:ky han (?:bao lau|bao nhieu|the nao|may)|"
    r"(?:bao lau|bao nhieu|may) (?:ngay|tuan|thang|nam)|(?:what|how long) (?:is the )?(?:tenor|term))\b"
)
_SWAP_CURRENCY_ASK = re.compile(
    r"\b(?:dong(?: tien)? nao|loai tien nao|which currency|what currency)\b"
)
_SWAP_TENOR = re.compile(
    r"\b(?:ky han\s+(?:la\s+)?\d+\s+(?:ngay|tuan|thang|nam)"
    r"|\d+[- ](?:day|week|month|year)s? (?:tenor|term|currency swap|fx swap))\b"
)
_SWAP_FUNDING_CURRENCY = re.compile(
    r"\b(?:ho tro|cung cap|bo sung|suppl(?:y|ies)|provides?)\b[^.!?;]{0,40}"
    r"\b(?:nguon von|thanh khoan|funding|liquidity)\s+(?:bang |in )?"
    r"(?:vnd|usd|eur|jpy|cny|gbp|dong viet nam|do la my|usdollar|vietnamese dong)\b"
)

_PROJECT_INVESTMENT_SOURCE = re.compile(
    r"\b(?:plans? to invest|intends? to invest|expected to invest|du kien (?:dau tu|rot von)|"
    r"ke hoach (?:dau tu|rot von))\b[^.!?;]{0,85}"
    r"(?:\b(?:usd|vnd)\s*\d|\d[\d.,]*\s*(?:million|billion|trieu|ty|usd|vnd))\b"
)
_PROJECT_SERVICE_SOURCE = re.compile(
    r"\b(?:will be ready to provide services|(?:will|plans? to|expects? to) "
    r"(?:provide|offer|launch) (?:its )?(?:commercial )?services|"
    r"(?:du kien|se) (?:san sang )?(?:bat dau )?(?:cung cap|mo) dich vu)\b"
    r"[^.!?;]{0,100}\b(?:thang\s+\d{1,2}|\d{1,2}/20\d{2}|january|february|march|april|may|june|"
    r"july|august|september|october|november|december)\b"
)
_PROJECT_REVENUE_SOURCE = re.compile(
    r"\b(?:generated|recorded|earned|ghi nhan|dat|thu ve)\b[^.!?;]{0,60}"
    r"\b(?:revenue|doanh thu)\b[^.!?;]{0,55}(?:\d[\d.,]*\s*(?:million|billion|trieu|ty|usd|vnd))\b"
)
_LAND_LEASE = re.compile(r"\b(?:thue dat|cho thue|dien tich thue)\b")
_LAND_CONVERSION = re.compile(r"\b(?:chuyen muc dich|chuyen doi dat)\b")
_AREA_VALUE = re.compile(r"\b\d[\d.,]*\s*(?:m ?2|met vuong|ha|hecta)\b")
_TRADE_ACTION = r"mua|ban|nhan chuyen nhuong|chuyen nhuong"
_TRADE_INSTRUMENT = r"quyen mua(?: co phieu)?|co phieu|co phan"
_TRADE_AMOUNT = r"\d[\d.,]*(?:\s+(?:ty|trieu|nghin|ngan))?"
_TRADE_REQUEST = re.compile(
    rf"\b(?:(?P<stage>dang ky|du kien|se|sap|thuc te(?: da)?|da)\s+)?"
    rf"(?P<action>{_TRADE_ACTION})(?: (?:vao|ra|duoc|thanh cong))* "
    rf"(?:bao nhieu|may)\b(?:\s+(?P<unit>{_TRADE_INSTRUMENT})\b)?"
)
_TRADE_QUANTITY = re.compile(
    rf"\b(?P<action>{_TRADE_ACTION})(?: (?:vao|ra|duoc|thanh cong|khoang|gan|hon))*\s+"
    rf"(?P<amount>{_TRADE_AMOUNT})\s+(?P<unit>{_TRADE_INSTRUMENT})\b"
)
_TRADE_ZERO = re.compile(
    rf"\b(?:khong|chua) (?P<action>{_TRADE_ACTION})(?: (?:vao|ra|duoc))*\s+"
    rf"(?P<unit>{_TRADE_INSTRUMENT}) nao\b"
)
_TRADE_PLAN_PREFIX = re.compile(
    r"\b(?P<stage>dang ky|du kien|sap|se|ke hoach)"
    r"(?: (?:giao dich|thuc hien|dat|tiep tuc))*\s*$"
)
_TRADE_UNCERTAIN_PREFIX = re.compile(
    r"\b(?:chua|khong|co the|neu|de|muon|tuong duong|duoc quyen)"
    r"(?:\s+\w+){0,4}\s*$"
)
_TRADE_RIGHTS_EQUIVALENCE = re.compile(
    rf"\btuong duong(?: voi)?(?: (?:duoc quyen|quyen|co the)?\s*mua)?"
    rf"(?: (?:gan|khoang|hon))?\s+{_TRADE_AMOUNT}\s+(?:co phieu|co phan)\b"
)
_INSIDER_QUANTITY_TARGETS = {
    ("registered", "mua", "shares"): "insider_registered_purchase",
    ("registered", "ban", "shares"): "insider_registered_sale",
    ("executed", "mua", "shares"): "insider_share_quantity",
    ("executed", "ban", "shares"): "insider_executed_sale",
    ("registered", "mua", "rights"): "insider_registered_rights_purchase",
    ("registered", "ban", "rights"): "insider_registered_rights_sale",
    ("executed", "mua", "rights"): "insider_executed_rights_purchase",
    ("executed", "ban", "rights"): "insider_executed_rights_sale",
}
_INSIDER_EXPLICIT_PLANS = {"dang ky", "du kien", "se", "sap"}
_TRADE_PLANNED_CONTEXT = re.compile(
    r"\b(?:dang ky|du kien|sap|se|ke hoach|neu|gia su)\b"
)
_TRADE_EXECUTED_CONTEXT = re.compile(
    rf"\b(?:da (?:{_TRADE_ACTION})|(?:{_TRADE_ACTION}) (?:duoc|thanh cong)|"
    r"bao cao ket qua|sau khi (?:mua|ban))\b"
)
_INSIDER_CONTEXT = re.compile(
    r"\b(?:nguoi noi bo|nguoi lien quan|vo|chong|nguoi nha|lanh dao|giam doc|"
    r"chu tich|co dong lon|thanh vien hdqt)\b"
)
_SHARE_TRADE_END = re.compile(
    r"\b(?:giao dich|thuc hien|hoan tat)\b[^!?;]{0,90}\b(?:den ngay|ket thuc|hoan tat vao ngay)\b"
)
_SHARE_TRADE_OWNERSHIP = re.compile(r"\b(?:sau giao dich|sau khi (?:mua|ban))\b")
_INSIDER_OWNERSHIP_QUESTION = re.compile(
    r"\b(?:con )?(?:nam(?: giu)?|so huu|giu) (?:lai )?(?:bao nhieu|may) "
    r"(?:phan tram|%)"
)
_BRAND_VALUATION = re.compile(
    r"\b(?:gia tri thuong hieu|thuong hieu[^.!?]{0,30}dinh gia)\b"
)
_BRAND_VALUE = re.compile(
    r"\bgia tri thuong hieu\b[^!?;]{0,45}\b\d[\d.,]*\s+(?:ty|trieu)\s+(?:usd|dong|vnd)\b"
)
_PRIVATE_BANK_RANK = re.compile(r"\b(?:top|vi tri|thu hang)\s+\d+[^.!?]{0,40}\bngan hang tu nhan\b")
_DIVIDEND = re.compile(r"\b(?:co tuc|dividends?)\b")
_RIGHTS_OFFER = re.compile(
    r"\b(?:co dong hien huu|(?:phat hanh|chao ban)[^.!?;]{0,75} cho co dong|"
    r"quyen mua co phieu|rights (?:offering|issue))\b"
)
_RIGHTS_TERMS = re.compile(r"\b(?:dieu khoan|thong so|chi tiet dot|offering terms|issue terms)\b")
_RIGHTS_PRICE = re.compile(r"\b(?:gia (?:chao ban|phat hanh|dat mua)|(?:issue|offer) price)\b")
_RIGHTS_RATIO = re.compile(r"\b(?:ty le (?:thuc hien quyen|quyen mua|phat hanh)|rights ratio)\b")
_RIGHTS_RECORD = re.compile(r"\b(?:ngay dang ky cuoi cung|chot (?:danh sach|quyen)|record date)\b")
_RIGHTS_TRANSFER = re.compile(r"\b(?:chuyen nhuong quyen mua|rights transfer)\b")
_RIGHTS_SUBSCRIBE = re.compile(
    r"\b(?:dang ky (?:dat )?mua|nop tien mua|subscription (?:period|deadline))\b"
)
_RIGHTS_QUANTITY_REQUEST = re.compile(
    r"\b(?:so luong co phieu|bao nhieu co phieu|(?:offer|issue) size|number of shares)\b"
)
_RIGHTS_OFFERED_SHARES = re.compile(
    r"\b(?:chao ban|phat hanh|offer(?:ing|ed)?|issu(?:e|ing|ed))\b[^.;]{0,65}"
    r"\b\d[\d.,]*(?:\s+(?:nghin|ngan|trieu|ty|thousand|million|billion))?"
    r"\s+(?:co phieu|shares?)\b"
)
_RIGHTS_PRICE_VALUE = re.compile(
    r"\b\d[\d.,]*\s*(?:dong|vnd|usd)\s*(?:/|moi|per)\s*(?:co phieu|cp|shares?)\b"
)
_RIGHTS_RATIO_VALUE = re.compile(r"\b\d[\d.,]*\s*(?::|/)\s*\d[\d.,]*\b")
_PLACEMENT_QUANTITY_REQUEST = re.compile(
    r"\b(?:so luong co (?:phieu|phan)|bao nhieu co (?:phieu|phan)|"
    r"(?:offer|issue) size|(?:number of|how many) shares)\b"
)
_PLACEMENT_PRICE_REQUEST = re.compile(
    r"\b(?:gia (?:chao ban|ban|phat hanh)|(?:issue|offer(?:ing)?) price)\b"
)
_PLACEMENT_INVESTORS_REQUEST = re.compile(
    r"\b(?:(?:bao nhieu|may|so luong) nha dau tu|(?:number of|how many) investors)\b"
)
_PLACEMENT_QUANTITY = re.compile(
    r"\b(?:chao ban|ban|phat hanh|offer(?:ing|ed)?|issu(?:e|ing|ed)|private placement)\b"
    r"[^.;]{0,45}?"
    r"\b\d[\d.,]*(?:\s+(?:nghin|ngan|trieu|ty|thousand|million|billion))?"
    r"\s+(?:co phieu|co phan|shares?)\b"
)
_PLACEMENT_PRICE = re.compile(
    r"\b(?:gia (?:chao ban|ban|phat hanh)|voi gia|(?:issue|offer(?:ing)?) price)"
    r"(?:\s+(?:la|du kien|at|of|is|set at)){0,3}\s*[:=]?\s*"
    + _RIGHTS_PRICE_VALUE.pattern
)
_PLACEMENT_INVESTORS = re.compile(
    r"\b(?:cho|gom|gom co|bao gom|danh sach|to)\s+\d{1,5}\s+(?:nha dau tu|investors?)\b"
)
_CASH = re.compile(r"\b(?:tien mat|cash)\b")
_STOCK_DIVIDEND = re.compile(r"\b(?:co tuc bang co phieu|stock dividend)\b")
_FINAL_DIVIDEND_REQUEST = re.compile(r"\b(?:cuoi cung|phuong an chot|chot lai)\b")
_FINAL_DIVIDEND_SOURCE = re.compile(
    r"\b(?:nghi quyet|phe duyet|thong qua|chot phuong an|quyet dinh)\b"
)
_DIVIDEND_ORIGINAL_PLAN = re.compile(
    r"\b(?:ban dau|truoc do|du kien|ke hoach|de xuat|trinh dai hoi|"
    r"initial(?:ly)?|original(?:ly)?|previous(?:ly)?|propos(?:al|ed))\b"
)
_DIVIDEND_AMENDMENT = re.compile(
    r"\b(?:thay doi|dieu chinh|sua doi|thay the|giu nguyen|"
    r"amend(?:ed|ment)?|revis(?:ed|ion)|replac(?:ed|ement)|unchanged)\b"
)
_DIVIDEND_DECIDED_AMENDMENT = re.compile(
    r"\b(?:da (?:thay doi|dieu chinh|sua doi|thay the|giu nguyen)|"
    r"(?:was|has been) (?:amended|revised|replaced|left unchanged))\b"
)
_DIVIDEND_HYPOTHETICAL_AMENDMENT = re.compile(
    r"\b(?:chua|co the|du kien|de xuat|de nghi|kien nghi|xem xet|"
    r"may|might|could|proposed|considering)\b[^.?!;]{0,40}" + _DIVIDEND_AMENDMENT.pattern
)
_DIVIDEND_REPLACED_TERMS = re.compile(
    r"\b(?:thay vi|instead of|replacing)\b[^.?!;]{0,60}\d+(?:[.,]\d+)?\s*%"
)
_DIVIDEND_TRADING_NOTICE = re.compile(
    r"\b(?:ngay giao dich|first trading date)\b"
)
_DIVIDEND_TRADING_QUESTION = re.compile(
    r"\b(?:giao dich|mua ban|trade)\b[^?;.]{0,45}"
    r"\b(?:khi nao|(?:hom|ngay) (?:nao|may)|when|what date)\b"
    r"|\b(?:khi nao|(?:hom|ngay) (?:nao|may)|when|what date)\b[^?;.]{0,45}"
    r"\b(?:co phieu|shares?)\b[^?;.]{0,25}\b(?:giao dich|mua ban|trade)\b"
    r"|\b(?:ngay giao dich|first trading date)\b"
)
_CASH_PER_SHARE_QUESTION = re.compile(
    r"\b(?:moi co(?: phieu| phan)?|mot co(?: phieu| phan)?)\b[^?;.]{0,35}"
    r"\b(?:bao nhieu tien|bao nhieu dong|may dong)\b"
)
_CASH_PER_SHARE = re.compile(
    r"\b(?P<per_share>\d+(?:[.,]\s*\d+)*)\s*(?:dong|vnd|usd)\s*(?:/|moi|per)\s*"
    r"(?:co phieu|co phan|cp|shares?)\b"
    r"|\b(?:1|mot|moi)\s+co (?:phan|phieu)\s+(?:nhan|duoc)\s+"
    r"(?P<received>\d+(?:[.,]\s*\d+)*)\s*(?:dong|vnd|usd)\b"
)
_CASH_AMOUNT = re.compile(r"\b(\d+(?:[.,]\d+)*)\s*(?:dong|vnd|usd)\b")
_DIVIDEND_PAYER_ASK = re.compile(
    r"\b(?:hay (?:cong ty|ngan hang) (?:me|con)|(?:parent company|parent) or (?:its )?subsidiary)\b"
)
_DIVIDEND_PAYER = re.compile(
    r"\b(?:ma(?: chung khoan)?|ticker)\s*(?::\s*|\s+)"
    r"(?P<ticker>[a-z][a-z0-9]{1,5})\s*[)\]]?\s+"
    r"(?:(?:vua|da|se)\s+)?(?:cong bo|thong bao|phe duyet|announced|approved)"
    r"\b[^.!?;\n]{0,100}" + _DIVIDEND.pattern
)
_DIVIDEND_PAYER_RELATION = re.compile(
    r"^(?P<ticker>[a-z][a-z0-9]{1,5})\s+(?:hien )?la\s+cong ty con cua\b"
)
_DIVIDEND_INSTALLMENT = re.compile(r"\b(?:dot|tam ung|interim|installment)\b")
_DIVIDEND_COMPARISON_ASK = re.compile(
    r"\b(?:so (?:do|nay)|muc (?:do|nay))\b[^?;.]{0,50}"
    r"\b(?:phai|thuoc)\b[^?;.]{0,24}\bdot\b"
)
_DIVIDEND_FULL_YEAR_TOTAL = re.compile(
    r"\b(?:tong cong|tong co tuc|ca nam|full.year|annual total)\b"
)
_DIVIDEND_SHARE_ISSUE = re.compile(r"\b(?:phat hanh|issuing|issuance|issued)\b")
_DIVIDEND_AMOUNT_REQUEST = re.compile(
    r"\b(?:muc|ty le|bao nhieu|how much|amount|rate|payout ratio)\b"
)
_PAYMENT = re.compile(
    r"\b(?:thanh toan|chi tra|tra co tuc|tra vao|payment|payable|paid)\b"
)
_PAYMENT_DAY = re.compile(
    r"\b(?:(?:ngay|lich|thoi gian) (?:du kien )?(?:thanh toan|chi tra)(?: co tuc)?"
    r"|(?:thanh toan|chi tra|tra) co tuc(?: (?:bang )?tien mat)?|tra"
    r"|(?:dot )?thanh toan"
    r"|payment (?:date|is)|payable|paid)"
    r"(?:\s+(?:\d+(?:[.,]\d+)?%\s+con lai|la|vao|trong|ngay|on|in|is|du kien)){0,4}\s*$"
)
_RECORD = re.compile(r"\b(?:chot quyen|dang ky cuoi cung|record date)\b")
_RECORD_REQUEST = re.compile(rf"{_RECORD.pattern}|\bchot danh sach\b")
_ASK_WHEN = re.compile(r"\b(?:khi nao|(?:ngay|luc|thoi diem) nao|ngay may|when|what date)\b")
_ASK_DAY = re.compile(r"\b(?:ngay (?:nao|may)|what date|which date)\b")
_LOAN_TOPIC = r"\b(?:khoan (?:vay|tin dung)|vay hop von|han muc tin dung|(?:syndicated )?loan|credit facility)\b"
_LOAN_AMOUNT_ASK = re.compile(
    r"\b(?:(?:tri gia|gia tri|quy mo)\b.{0,70}\b(?:bao nhieu|the nao)"
    r"|(?:bao nhieu (?:tien|usd|vnd|dong)|how much|loan amount|value of the loan))\b"
)
_LOAN_AMOUNT_SOURCE = re.compile(
    rf"{_LOAN_TOPIC}(?:(?![;!?]|\b(?:lai suat|tiet kiem|phi|du an|du no|tai san bao dam"
    r"|interest rate|fees|collateral)\b).){0,85}?"
    r"\d[\d.,]*\s*(?:(?:nghin|tram)\s+)?"
    r"(?:(?:ty|trieu|million|billion|nghin)\s+)?(?:usd|vnd|eur|jpy|dong|dollars?)\b"
)
_LOAN_BACKGROUND = re.compile(r"\b(?:ke tu|truoc do|truoc day|tung vay|tung huy dong|previously|since)\b")
_LOAN_FIRST = re.compile(rf"{_LOAN_TOPIC}(?: (?:hop von|quoc te|cua doanh nghiep))* dau tien\b|\bfirst (?:syndicated )?loan\b")
_LOAN_EVENT_YEAR = re.compile(
    rf"{_LOAN_TOPIC}(?: (?:hop von|quoc te|cua doanh nghiep))* (?:vao )?nam ((?:19|20)\d{{2}})\b"
)
_WARRANT_BOND = re.compile(r"\b(?:trai phieu kem chung quyen|bonds with warrants)\b")
_VOTE = re.compile(r"\b(?:(?:lay|xin) y kien|lay bieu quyet|shareholder vote)\b")
_ASK_PAYMENT_WHEN = re.compile(
    r"\b(?:chi|tra|thanh toan|pay)\b[^?;]{0,45}\b(?:khi nao|(?:hom|ngay) (?:nao|may)|when|what date)\b"
    r"|\b(?:khi nao|(?:hom|ngay) (?:nao|may)|when|what date)\s+"
    r"(?:(?:se|du kien)\s+)?(?:chi tra|tra|thanh toan|pay)\b"
)
_DATE_REQUEST = re.compile(
    r"\b(?:lich (?:chi tra|thanh toan)|ngay (?:thanh toan|chi tra)|payment date|"
    r"(?:thanh toan|chi tra) la ngay (?:nao|may))\b"
)
_ACTUAL_PAYMENT_REQUEST = re.compile(
    r"\b(?:da (?:thanh toan|chi tra|tra)|thuc te (?:thanh toan|chi tra|tra)|"
    r"(?:co dong|nha dau tu) (?:thuc te |da |thuc su )*nhan (?:tien|co tuc)|"
    r"(?:thanh toan|chi tra|tra) [^?;.]{0,50}(?:thuc te|chua)|"
    r"(?:was|were|actually|already) paid)\b"
)
_ACTUAL_PAYMENT = re.compile(
    r"\b(?:da (?:thanh toan|chi tra|tra) co tuc|hoan tat (?:thanh toan|chi tra)(?: co tuc)?|"
    r"(?:co dong|nha dau tu) da nhan (?:tien )?co tuc|"
    r"(?:was|were|has been|have been) paid|completed payment)\b"
)
_DAY = re.compile(
    r"(?<!\d)(?:0?[1-9]|[12]\d|3[01])\s*[/.-]\s*(?:0?[1-9]|1[0-2])"
    r"(?:\s*[/.-]\s*(?:19|20)\d{2})?(?!\d)"
    r"|\b(?:19|20)\d{2}-\d{2}-\d{2}\b"
    r"|\b(?:ngay\s+)?(?:0?[1-9]|[12]\d|3[01])\s+thang\s+(?:0?[1-9]|1[0-2])\b"
    r"|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\s+(?:0?[1-9]|[12]\d|3[01])\b"
)
_DIVIDEND_AMOUNT_VALUE = re.compile(
    r"\b(?:co tuc|dividends?)\b[^.;]{0,48}?"
    r"(?:\b\d+(?:[.,]\s*\d+)*\s*(?:%|(?:dong|vnd|usd)\s*(?:/|moi|per)\s*"
    r"(?:co phieu|cp|shares?)\b)|\b\$\s*\d+(?:\.\d+)?\s+per share\b)"
)
_APPROVAL = re.compile(
    r"\b(?:dai hoi|phe duyet|thong qua|chot muc|approved|approval|shareholders? meeting)\b"
)
_APPROVED = re.compile(
    r"\b(?:da (?:phe duyet|thong qua)|(?:co dong|dhdcd|dai hoi)[^.;]{0,70}"
    r"(?:phe duyet|thong qua)|approved|adopted)\b"
)
_APPROVED_AMOUNT = re.compile(
    r"\b(?:phe duyet|thong qua|approved|adopted)\b[^.;]{0,115}"
    r"\b(?:co tuc|dividends?)\b"
)
_OWNERSHIP = re.compile(
    r"\b(?:nam (?:giu )?(?:gian tiep|truc tiep)|ty le so huu|"
    r"nam giu[^?;.]{0,45}von|(?:direct|indirect) ownership|"
    r"(?:holds?|owns?) (?:an? )?(?:direct|indirect))\b"
)
_PERCENT_VALUE = re.compile(r"\b\d+(?:[.,]\d+)?\s*%")
_CONDITIONAL_OWNERSHIP_ASK = re.compile(
    r"\b(?:da dat|dat duoc|muc hon|neu|if|would reach|already reached)\b"
)
_OWNERSHIP_CONDITION_ASK = re.compile(
    r"\b(?:dieu kien (?:gi|nao)|can (?:them |xay ra )?(?:chuyen )?gi|"
    r"neu (?:co them|xay ra|hoan tat|thanh cong) [^?;.]{0,40}\b(?:gi|nao)|"
    r"what (?:else |has to happen|conditions?))\b"
)
_CONDITIONAL_OWNERSHIP = re.compile(
    r"\b(?:neu (?:thanh cong|hoan tat|duoc chap thuan)|"
    r"(?:se|would) dat|du kien|if (?:successful|completed)|subject to)\b"
)
_OWNERSHIP_TRANSACTION = re.compile(
    r"\b(?:chao mua(?: cong khai)?|mua (?:them |lai )?co phan|"
    r"mua them|chuyen nhuong co phan|public tender offer|acquir(?:e|ing) an additional)\b"
)
_OWNERSHIP_PENDING_TRANSACTION = re.compile(
    rf"\b(?:du kien|ke hoach|se|can|phai|plans? to|subject to|depending on)\b[^?;]{{0,65}}"
    rf"{_OWNERSHIP_TRANSACTION.pattern}"
)
_DIVESTMENT = re.compile(
    r"\b(?:thoai(?: toan bo)? von|ban (?:xong )?(?:(?:phan )?von|co phan)|"
    r"chuyen nhuong(?: toan bo)?(?: \d+(?:[.,]\d+)*(?: (?:trieu|ty|nghin))?)?"
    r" (?:co phan|von|co phieu)|divest(?:ment|iture)?)\b"
)
_DIVESTMENT_RATIO_ASK = re.compile(
    r"\b(?:ban|nhuong|thoai)\b[^?;.]{0,35}\b(?:phan tram|ty le|bao nhieu|percentage)\b"
)
_DIVESTMENT_COMPLETE = re.compile(
    r"\b(?:da (?:ban|chuyen nhuong)(?: xong)?|(?:da )?(?:hoan tat|hoan thanh)"
    r" (?:viec )?(?:chuyen nhuong|thoai von|giao dich)|divestment (?:was|is) complete)\b"
)
_APPROVAL_PENDING = re.compile(
    r"\b(?:cho phe duyet|trinh[^.;]{0,75}phe duyet|pending approval)\b"
)
_DIVESTMENT_PROPOSAL = re.compile(
    r"\b(?:thong qua chu truong|approved (?:the )?(?:proposal|plan))\b"
)
_PLAN_CHANGE = re.compile(r"\b(?:dieu chinh|nang|giam|tang|revis(?:ed|ion))\b")
_AFTER_TAX = re.compile(r"\b(?:loi nhuan sau thue|lai sau thue|lnst|after.tax profit)\b")
_PLAN_NUMBER = r"\d+(?:[.,]\d+)*"
_PLAN_UNIT = r"(?:ty|trieu)\s*(?:dong|usd|vnd)"
_PLAN_TARGET_PAIR = re.compile(
    rf"\btu\s+({_PLAN_NUMBER})(?:\s*{_PLAN_UNIT})?\s+(?:len|xuong|sang)\s+({_PLAN_NUMBER})\s*{_PLAN_UNIT}\b"
    rf"|\b(?:du kien (?:dat|la)|len|xuong|sang)\s+({_PLAN_NUMBER})\s*{_PLAN_UNIT}\b[^!?;]{{0,125}}"
    rf"\b(?:(?:muc tieu|ke hoach) (?:ban dau|cu|truoc do)|previous target)"
    rf"\s*(?:la |o muc |of |: )?({_PLAN_NUMBER})\s*{_PLAN_UNIT}\b"
    rf"|\b(?:muc tieu|ke hoach) (?:ban dau|cu|truoc do)"
    rf"\s*(?:la |o muc |: )?({_PLAN_NUMBER})\s*{_PLAN_UNIT}\b[^!?;]{{0,85}}"
    rf"\b(?:nang|giam|tang|dieu chinh)[^!?;]{{0,28}}\b(?:len|xuong|sang|con)\s+({_PLAN_NUMBER})\s*{_PLAN_UNIT}\b"
)
_RECORDED_RESULT = re.compile(
    r"\b(?:ghi nhan|thuc hien duoc|da dat|ket qua thuc te|actual result)\b"
)
_APPOINTMENT_ASK = re.compile(
    r"\b(?:ai|nguoi nao|who)\b[^?;]{0,65}"
    r"\b(?:tong giam doc|giam doc|chu tich|ceo|chair(?:person|man)?)\b"
)
_APPOINTMENT = re.compile(
    r"\b(?:bo nhiem|giao\s+[\w ]{1,45}\s+giu chuc|appoint(?:ed|s|ment))\b"
    r"[^.;]{3,110}\b(?:tong giam doc|giam doc|chu tich|ceo|chair(?:person|man)?)\b"
)
_ROLE_PATTERN = (
    r"(?:(?:quyen )?(?:pho )?(?:tong giam doc|giam doc|chu tich)|"
    r"(?:acting )?(?:deputy )?(?:ceo|chair(?:person|man)?))"
)
_APPOINTMENT_ROLE = re.compile(rf"\b{_ROLE_PATTERN}\b")
_APPOINTMENT_DESTINATION = re.compile(
    rf"\b(?:giu chuc(?: vu)?|giu vi tri|lam|as)\s+(?P<role>{_ROLE_PATTERN})\b"
)
_EFFECTIVE_FROM = re.compile(
    r"\b(?:ke tu|bat dau tu|co hieu luc tu|tu ngay|effective (?:from|on))\b"
)
_PROJECT = re.compile(r"\b(?:du an|project|plant|nha may|cong trinh)\b")
_HANDOVER = r"(?:ban giao|handovers?)"
_HANDOVER_SCHEDULE = re.compile(
    rf"\b(?:(?:lich|tien do|moc|thoi han|cam ket)(?: \w+){{0,3}} {_HANDOVER}"
    rf"|{_HANDOVER} (?:da cam ket|theo cam ket|dung han|dung tien do|schedule|deadlines?))\b"
)
_HANDOVER_IMPACT = re.compile(
    r"\b(?:anh huong|tac dong|thay doi|dieu chinh|cham|tre|lui|doi|giu nguyen|giu dung|"
    r"dung (?:han|tien do|lich)|affect(?:s|ed)?|impact(?:s|ed)?|change[ds]?|delay(?:s|ed)?|"
    r"postpone[ds]?|unchanged|on schedule|on time)\b"
)
_MILESTONE = re.compile(
    r"\b(?:hoan thanh|hoan tat|(?:dua |di )?vao van hanh|dua vao hoat dong|"
    r"chinh thuc van hanh|complet(?:e|ed|ion)|went into operation|began operations)\b"
)
_PLAN = re.compile(
    r"\b(?:du kien|ke hoach|tien toi|muc tieu|chuan bi|se|plans?|expected|"
    r"scheduled|will|prepar(?:e|ation)|target)\b"
)
_NOT_CONFIRMED = re.compile(
    r"\b(?:chua|khong|du kien|ke hoach|tien toi|phan dau|se|sau khi|"
    r"not|never|yet to|expected|scheduled|will|aims? to)\b"
)
_NEGATED_OPERATION = re.compile(
    r"\b(?:chua|khong|se|du kien) (?:duoc |chinh thuc )?(?:dua vao |di vao )?"
    r"(?:van hanh|hoat dong)\b"
)
_OBSERVED = re.compile(
    r"\b(?:danh dau (?:viec )?hoan thanh|da (?:chinh thuc )?(?:hoan thanh|hoan tat|"
    r"di vao van hanh|van hanh|duoc dua vao van hanh)|chinh thuc (?:di vao )?van hanh|"
    r"di vao van hanh|da duoc dua vao hoat dong|"
    r"was completed|has been completed|went into operation|began operations)\b"
)
_WHOLE = re.compile(r"\b(?:toan bo|dong bo|(?:toan|ca) du an|entire|whole|fully)\b")
_BOTH_STAGES = re.compile(
    r"\b(?:hai moc|2 moc|cac moc|tu luc|tu khi|tien do|dien bien|"
    r"tung moc|tu (?:buoc )?(?:chuan bi|ke hoach|cong bo)[^?.;]{0,55}"
    r"(?:den|toi) (?:khi )?(?:hoan thanh|van hanh)|"
    r"two milestones|both stages|from planning)\b"
)
_EARLIER_STAGE_TIME = (
    r"\b(?:luc (?:dau|do|ay|cong bo)|khi (?:do|ay|cong bo)|hoi (?:do|ay|thang \d{1,2})|"
    r"ban dau|o thoi diem (?:do|ay)|at (?:the time|that point)|back then)\b"
)
_EARLIER_STAGE_STATUS = (
    r"\b(?:"
    r"(?:hoan thanh|hoan tat|xong|van hanh|hoat dong)[^?!.;]{0,30}\b(?:chua|hay moi)"
    r"|chua (?:hoan thanh|hoan tat|xong|van hanh|hoat dong)[^?!.;]{0,26}\bdung khong"
    r"|(?:thi cong|trien khai|lam|tien trien) den dau|moi (?:den|toi) dau"
    r"|(?:buoc|giai doan|moc) nao"
    r"|(?:finished|completed|operational) (?:yet|already)|what stage)\b"
)
_EARLIER_STAGE_QUESTION = re.compile(
    rf"{_EARLIER_STAGE_TIME}[^?!.;]{{0,80}}{_EARLIER_STAGE_STATUS}"
    rf"|{_EARLIER_STAGE_STATUS}[^?!.;]{{0,30}}{_EARLIER_STAGE_TIME}"
)
_LATER_STAGE = re.compile(r"\b(?:sau do|sau day|ve sau|cuoi cung|later(?: on)?|afterwards?|eventually)\b")
_ASK_CONFIRMED_MILESTONE = re.compile(
    r"\b(?:sau do )?co (?:cong bo|thong bao|nguon|tin) (?:nao )?xac nhan "
    r"(?:da )?(?:hoan thanh|hoan tat|van hanh)[^?.;]{0,30}\b(?:chua|khong)\b"
)
_EQUIPMENT = re.compile(
    r"\b(?:lo(?: thoi| cao| tinh luyen)?|thiet bi|may duc|may moc|day chuyen|"
    r"equipment|furnaces?|production lines?)\b"
)
_WHICH_EQUIPMENT = re.compile(
    r"\b(?:lo|thiet bi|may moc|day chuyen) nao\b|\bwhich (?:equipment|furnaces?|lines?)\b"
)
_NEXT_STEP_QUESTION = re.compile(
    r"\b(?:san sang|chuan bi) (?:cho |de )?"
    r"(?:buoc (?:tiep theo |ke tiep )?nao|giai doan nao|viec gi|lam gi)\b"
    r"|\b(?:what (?:next step|stage) (?:was|were|is|are)\b[^?!;]{0,55}\b(?:ready|prepar\w*)"
    r"|(?:ready|prepar\w*) for (?:what|which) (?:next )?(?:step|stage))\b"
)
_NEXT_STEP_LINK = re.compile(
    r"\b(?:(?:buoc )?chuan bi(?: quan trong)? (?:de|cho)|san sang (?:de|cho)|"
    r"buoc (?:tiep theo|ke tiep) la|(?:prepared|preparation|ready) (?:to|for)|"
    r"(?:the )?next step (?:was|is|will be)(?: to)?)\s+"
)
_NEXT_STEP_ACTION = re.compile(
    r"(?:chinh thuc )?(?:dua\b[^?!.;]{1,110}\bvao (?:hoat dong|van hanh|san xuat)|"
    r"(?:khoi dong|trien khai|thi cong|khoi cong|khai truong|khai mac|van hanh|"
    r"chay thu|thu nghiem|ra mat|dua vao su dung|kiem dinh|ban giao|tich hop|"
    r"giai doan (?:tiep theo|ke tiep|[0-9]+)|"
    r"begin|start|commission|launch|test|open|build|deploy|introduce)\b\s+[^?!.;,]{2,})"
)
_MONTH = re.compile(
    r"\b(?:thang\s+(?:0?[1-9]|1[0-2])|quy\s+[1-4iv]+|q[1-4])\b"
    r"|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(?:19|20)\d{2}\b"
)

# These cues rank excerpts for open questions. They do not by themselves prove
# that a value belongs to the requested event or that an ask is fully answered.
_EXCERPT_DETAILS = (
    ("profit_after_tax", r"\b(?:loi nhuan sau thue|lai sau thue|lnst)\b",
     r"\b(?:loi nhuan sau thue|lai sau thue|lnst)\b[^.?!;]*\d"),
    ("profit_before_tax", r"\b(?:loi nhuan truoc thue|lai truoc thue|lntt)\b",
     r"\b(?:loi nhuan truoc thue|lai truoc thue|lntt)\b[^.?!;]*\d"),
    ("revenue", r"\b(?:doanh thu|revenue)\b", r"\b(?:doanh thu|revenue)\b[^.?!;]*\d"),
    ("accounting_method", r"\b(?:hach toan|phuong phap|accounting)\b",
     r"\b(?:phuong phap|method|accounting treatment)\b"),
    ("ratio", r"\b(?:ty le|phan tram|percent(?:age)?)\b|%",
     r"\d[\d.,]*\s*(?:%|phan tram|percent\b)"),
    ("shares", r"\b(?:bao nhieu|so luong) co(?: phieu| phan)?\b",
     r"\d[\d.,]*(?:\s+(?:nghin|ngan|trieu|ty|million|billion))?\s+co (?:phieu|phan)\b"),
    ("category", r"\b(?:hang muc (?:nao|gi)|(?:nhung|cac) hang muc(?: nao)?|"
     r"giai thuong (?:nao|gi)|(?:which|what) (?:categories|awards?))\b",
     r"\b(?:(?:vinh danh|gianh|nhan|dat)\b[^.!?]{0,150}\b(?:tai|o) giai thuong "
     r"[a-z0-9]+\s+[a-z0-9]+|"
     r"(?:hang muc|giai thuong)\s*(?:gom|bao gom|cu the la|la|:)|"
     r"(?:vinh danh|gianh|nhan|dat)\b[^.!?]{0,160}\b(?:hang muc|giai thuong)\s*:|"
     r"(?:giai nhat|giai nhi|giai ba|top\s+\d+)\b[^.!?]{0,240}"
     r"\b(?:va|cung voi)\b[^.!?]{0,80}\b(?:giai|top\s+\d+)|"
     r"(?:categories|awards)\s*(?:include|were|:))"),
    ("amount", r"\b(?:bao nhieu|how (?:many|much)|(?<!hang )muc nao|so luong|gia tri)\b",
     r"\d[\d.,]*\s*(?:nghin|ngan|trieu|ty|dong|usd|vnd|co phieu|co phan|"
     r"thousand|million|billion|shares?|tonnes?|tan)\b"),
    ("time", r"\b(?:khi nao|(?:ngay|hom|thang|thoi diem) (?:nao|may)|moc nao|"
     r"(?:doi|doi lai|lui) lich|what date|when)\b", f"(?:{_DAY.pattern}|{_MONTH.pattern})"),
    ("condition", r"\b(?:dieu kien|tieu chi|nguong|dieu khoan|can gi|can dat|"
     r"muc cao hon|threshold|conditions?|requirements?)\b",
     r"\b(?:dieu kien|neu|chi khi|toi thieu|it nhat|vuot nguong|cao hon|"
     r"subject to|only if|at least|provided that)\b"),
    ("change", r"\b(?:thay doi|dieu chinh|doi sang|doi lich|lui lich|nang muc tieu|"
     r"chuyen sang|was revised|changes?)\b",
     r"\b(?:thay doi|dieu chinh|doi lich|lui lich|thay vi|"
     r"tu [^.;?!]{1,60} (?:len|xuong|sang)|revised|instead of)\b"),
    ("outcome", r"\b(?:ket qua|thuc te|thuc ban|ban duoc|"
     r"da (?:dat|ban duoc|thu ve|hoan tat|hoan thanh)|"
     r"dat (?:bao nhieu|muc nao)|thu (?:ve|duoc) bao nhieu|"
     r"trien khai den dau|actual(?:ly)?|outcome|results?)\b",
     r"\b(?:da (?:dat|ban|thu ve|hoan tat|hoan thanh|di vao van hanh)|"
     r"ghi nhan|dat (?=\d)|thu ve|ban duoc|da (?:duoc )?phan phoi|phan phoi thanh cong|"
     r"completed|actually|raised|sold)\b"),
    ("stage", r"\b(?:(?:thuc hien|hoan tat|hoan thanh|thong qua|phe duyet|"
     r"trien khai|chot|xong) (?:[\w-]+ ){0,3}(?:chua|hay chua)|"
     r"dang (?:o |den )?(?:buoc|giai doan|moc) nao|"
     r"da (?:lam|trien khai|ban|mua|dat) (?:[\w-]+ ){0,3}chua|"
     r"(?:hay|van) (?:moi|dang) (?:chi |la )?(?:thong qua|de xuat|ke hoach|cho phe duyet)|"
     r"(is it|has it been) (?:complete|approved))\b",
     r"\b(?:(?:da|chua) (?:duoc |thuc su )?(?:thuc hien|hoan tat|hoan thanh|"
     r"thong qua|phe duyet|chot|trien khai|ban|mua|xong)|"
     r"(?:dang |se |du kien )?(?:lay |xin )y kien|"
     r"(?:cho|dang xin|can) (?:[\w-]+ ){0,6}(?:chap thuan|thong qua|phe duyet)|"
     r"thong qua chu truong|trinh[^.;]{0,60}phe duyet|"
     r"approved|pending (?:approval|review)|not completed)\b"),
    ("treatment", r"\b(?:hach toan|phan loai|giai trinh|ghi nhan (?:vao dau|"
     r"the nao|ra sao)|xu ly (?:the nao|ra sao)|account(?:ing|ed)|classif(?:y|ied))\b",
     r"\b(?:hach toan|phan loai|giai trinh|ghi nhan (?:vao|tai|la|trong)|"
     r"tinh (?:vao|trong)|khong (?:xep|tinh|ghi nhan) vao|"
     r"phuong phap (?:hop nhat|von chu so huu)|"
     r"accounted for|recogniz(?:e|ed) (?:as|in)|classified as)\b"),
)
_DETAIL_PATTERNS = tuple(
    (key, re.compile(question), re.compile(passage)) for key, question, passage in _EXCERPT_DETAILS
)

TARGET_LABELS = {
    "news_rate": "tỷ lệ",
    "news_average_change": "mức thay đổi trung bình",
    "news_money": "số tiền",
    "loan_amount": "giá trị khoản vay",
    "land_leased_area": "diện tích thuê đất",
    "land_converted_area": "diện tích đất chuyển mục đích",
    "insider_share_quantity": "số cổ phiếu đã mua",
    "insider_executed_sale": "số cổ phiếu đã bán",
    "insider_registered_purchase": "số cổ phiếu đăng ký mua",
    "insider_registered_sale": "số cổ phiếu đăng ký bán",
    "insider_registered_rights_purchase": "số quyền mua đăng ký nhận chuyển nhượng",
    "insider_registered_rights_sale": "số quyền mua đăng ký chuyển nhượng",
    "insider_executed_rights_purchase": "số quyền mua đã nhận chuyển nhượng",
    "insider_executed_rights_sale": "số quyền mua đã chuyển nhượng",
    "insider_trade_end": "ngày kết thúc giao dịch",
    "insider_trade_ownership": "tỷ lệ sở hữu sau giao dịch",
    "insider_planned_trade_end": "ngày dự kiến kết thúc giao dịch",
    "insider_planned_trade_ownership": "tỷ lệ sở hữu dự kiến sau giao dịch",
    "brand_valuation": "giá trị thương hiệu theo bảng xếp hạng",
    "brand_private_bank_rank": "vị trí trong nhóm ngân hàng tư nhân",
    "swap_tenor": "kỳ hạn hoán đổi ngoại tệ",
    "swap_funding_currency": "đồng tiền được hỗ trợ vốn",
    "project_planned_investment": "mức đầu tư dự kiến của dự án",
    "project_service_schedule": "mốc dự kiến cung cấp dịch vụ",
    "project_actual_revenue": "doanh thu thực tế của dự án",
    "handover_schedule_impact": "ảnh hưởng đến lịch bàn giao",
    "dividend_original_plan": "phương án cổ tức ban đầu",
    "dividend_revision": "kết quả xem xét lại phương án cổ tức",
    "dividend_implementation_notice": "thông báo triển khai cổ tức",
    "dividend_trading_date": "ngày giao dịch cổ phiếu trả cổ tức",
    "dividend_amount": "mức cổ tức",
    "dividend_payer": "doanh nghiệp công bố chi trả",
    "dividend_payer_relation": "doanh nghiệp chi trả và công ty mẹ",
    "dividend_quoted_amount": "mức cổ tức được nhắc tới",
    "payment_date": "lịch thanh toán cổ tức",
    "record_date": "ngày đăng ký cuối cùng",
    "actual_payment": "xác nhận cổ tức đã được thanh toán",
    "ownership_actual": "tỷ lệ sở hữu đã ghi nhận",
    "ownership_conditional": "tỷ lệ nếu giao dịch tiếp theo thành công",
    "ownership_condition": "giao dịch cần hoàn tất để đạt tỷ lệ đó",
    "divestment_status": "tình trạng thoái vốn",
    "divestment_ratio": "tỷ lệ vốn dự kiến chuyển nhượng",
    "divestment_pending_approval": "bước phê duyệt phương án",
    "profit_target_change": "mục tiêu lợi nhuận sau thuế trước và sau điều chỉnh",
    "appointment": "người được bổ nhiệm",
    "appointment_date": "thời điểm bắt đầu nhiệm vụ",
    "merger_reason": "lý do đề xuất sáp nhập theo nguồn",
    "next_project_step": "bước tiếp theo được chuẩn bị",
    "planned_milestone": "mốc chuẩn bị hoặc kế hoạch",
    "observed_milestone": "mốc hoàn thành hoặc vận hành đã được xác nhận",
    "operating_milestone": "thiết bị hoặc dây chuyền đã vận hành",
    "offering_quantity": "số cổ phiếu chào bán",
    "offering_price": "giá chào bán",
    "offering_ratio": "tỷ lệ thực hiện quyền mua",
    "offering_record_date": "ngày đăng ký cuối cùng",
    "offering_transfer": "thời gian chuyển nhượng quyền mua",
    "offering_subscription": "thời gian đăng ký mua và nộp tiền",
    "placement_quantity": "số cổ phiếu chào bán riêng lẻ",
    "placement_price": "giá chào bán riêng lẻ",
    "placement_investors": "số nhà đầu tư trong đợt chào bán",
    "bond_vote_record_date": "ngày chốt danh sách cổ đông để lấy ý kiến về trái phiếu",
}


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.casefold().replace("đ", "d"))
    return "".join(char for char in normalized if not unicodedata.combining(char))


_UNITS = {
    _fold(unit): unit for unit in (
        "khách hàng", "người dùng", "nhân viên", "lao động", "cửa hàng", "chi nhánh",
        "doanh nghiệp", "đối tác", "hợp đồng", "dự án", "sản phẩm", "thị trường",
        "phiên", "cổ phiếu", "cổ đông", "nhà máy", "hành khách", "chuyến bay",
        "người", "xe", "căn hộ", "đơn hàng", "điểm bán",
    )
}
TARGET_LABELS.update({"count_" + key.replace(" ", "_"): "số " + unit for key, unit in _UNITS.items()})
_COUNT_ASK = re.compile(
    rf"\b(?:bao nhieu|may|so luong|so) (?:trieu |nghin |ty )?({'|'.join(_UNITS)})\b"
)


def quantity_checks(question: str) -> dict[str, re.Pattern]:
    """Additional unit checks for semantic excerpts, after specialized targets."""
    text = _fold(question)
    if not re.search(r"\b(?:bao nhieu|so luong)\b", text) and "mấy " not in question.casefold():
        return {}
    checks = {}
    for unit in _COUNT_ASK.finditer(text):
        checks["count_" + unit[1].replace(" ", "_")] = re.compile(
            rf"\d[\d.,]*\s*(?:(?:nghin|ngan|trieu|ty)\s+)?{unit[1]}\b"
        )
    percent = r"\d[\d.,]*\s*(?:%|phan tram\b)"
    currency = re.search(r"\b(?:usd|vnd|dong)\b", text)
    money_unit = currency[0] if currency and currency[0] == "usd" else r"(?:dong|vnd)"
    money = rf"\d[\d.,]*\s*(?:(?:ty|trieu|nghin)\s+)?{money_unit}\b"
    change = r"\b(?:tang|giam|dieu chinh|thay doi)\b"
    if re.search(change, text) and re.search(r"\b(?:trung binh|binh quan)\b", text):
        checks["news_average_change"] = re.compile(
            rf"{change}[^;!?%\n]{{0,80}}(?:trung binh|binh quan)[^;!?\n]{{0,32}}"
            rf"(?:{percent}|\d[\d.,]*\s*(?:dong|usd|vnd)\b)"
        )
    elif re.search(r"phan tram|%|\bty le\b", text):
        checks["news_rate"] = re.compile(percent)
    if re.search(r"\b(?:bao nhieu (?:ty |trieu )?(?:dong|usd|vnd)|so tien)\b", text):
        checks["news_money"] = re.compile(money if currency else rf"(?:{money}|[\d.,]+\s*(?:ty |trieu )?usd\b)")
    # Leave mixed questions with additional unrecognized asks to normal synthesis.
    return checks if len(re.findall(r"\bbao nhieu\b", text)) <= len(checks) <= 3 else {}


def quantity_spans(document, spans, question):
    """Separate future plans from actual results without rewriting source text."""
    intent = _fold(question)
    years = set(re.findall(r"\bnam ((?:19|20)\d{2})\b", intent))
    plan = re.compile(r"\b(?:ke hoach|du kien|se|dat muc tieu|du bao|ky vong|dang ky)\b")
    wants_plan = bool(plan.search(intent))
    price = re.search(r"\b(?:tang|giam|dieu chinh|thay doi) gia\b", intent)
    activity = re.search(r"\b(?:du ban|dang ky mua|dang ky ban)\b", intent)
    subject = re.search(
        r"\b(?:gia tri thuong hieu|loi nhuan|doanh thu|sai sot|lai suat|nang suat|chi phi)\b",
        intent,
    )
    year_pattern = re.compile(r"\b(?:19|20)\d{2}\b")
    result = []
    for start, end, text in spans:
        prefix = document.title + " "
        if text.startswith(prefix) and len(text) > len(prefix):
            start += len(prefix)
            text = text[len(prefix):]
        bounds = [start] + [
            start + match.start() for match in re.finditer(
                r"(?:[,;]\s*|\s+(?:và|còn|nhưng|đồng thời)\s+)"
                r"(?=(?:lên kế hoạch|dự kiến|sẽ|đặt mục tiêu|dự báo|kỳ vọng|năm \d{4})\b)",
                text, re.I,
            )
        ] + [end]
        for left, right in zip(bounds, bounds[1:]):
            part = document.text[left:right]
            left += len(part) - len(part.lstrip())
            part = document.text[left:right]
            folded = _fold(part)
            dates = set(year_pattern.findall(part))
            if years and dates != years:
                continue
            if wants_plan and not plan.search(folded):
                continue
            if not wants_plan and plan.search(folded) and (price and not years or "da " in intent):
                continue
            if subject and subject[0] not in folded:
                continue
            if activity and activity[0] not in folded:
                continue
            linked_price = left > start and price and "gia" in _fold(document.text[start:left])
            if price and not linked_price and not re.search(
                r"\b(?:tang|giam|dieu chinh|thay doi) gia\b", folded
            ):
                continue
            if "trung binh" in intent and "gia" in intent and re.search(
                r"\b(?:loi nhuan|doanh thu|nang suat)\b[^;]{0,30}(?:trung binh|binh quan)", folded
            ):
                continue
            if part:
                connector = re.match(r"(?:(?:[,;]|và|còn|nhưng|đồng thời)\s+)+", part, re.I)
                if connector:
                    left += connector.end()
                result.append((left, right, document.text[left:right]))
    return result


def matching_quantities(checks, quote: str) -> set[str]:
    text = _fold(quote)
    return {key for key, pattern in checks.items() if pattern.search(text)}


def ownership_transaction_named(text: str) -> bool:
    return bool(_OWNERSHIP_TRANSACTION.search(_fold(text)))


def profit_target_values(text: str) -> tuple[str, ...]:
    """Return source amounts with explicit old and new target wording."""
    if pair := _PLAN_TARGET_PAIR.search(_fold(text)):
        return tuple(value for value in pair.groups() if value)
    return ()


def asks_cash_per_share(question: str) -> bool:
    return bool(_CASH_PER_SHARE_QUESTION.search(_fold(question)))


def requested_excerpt_details(question: str) -> tuple[str, ...]:
    folded = _fold(question)
    requested = tuple(key for key, pattern, _ in _DETAIL_PATTERNS if pattern.search(folded))
    if "shares" in requested:
        requested = tuple(key for key in requested if key != "amount")
    if re.search(r"\b(?:muc tieu|ke hoach) loi nhuan\b", folded) and not (
        {"profit_after_tax", "profit_before_tax"} & set(requested)
    ):
        return ("profit_after_tax", "profit_before_tax", *requested)
    return requested


def matching_excerpt_details(requested: tuple[str, ...], quote: str) -> frozenset[str]:
    folded = _fold(quote)
    matched = frozenset(
        key for key, _, pattern in _DETAIL_PATTERNS if key in requested and pattern.search(folded)
    )
    if "outcome" in matched and re.search(
        r"\b(?:du kien|muc tieu|ke hoach|expected|projected) (?:se )?(?:dat|thu|ban|ghi nhan)\b",
        folded,
    ):
        return matched - {"outcome"}
    return matched


def excerpt_detail_position(kind: str, quote: str) -> int:
    """Prefer the clause directly naming a requested field over incidental mentions."""
    text = _fold(quote)
    for key, _, pattern in _DETAIL_PATTERNS:
        if key == kind and (match := pattern.search(text)):
            return match.start()
    return len(text)


def asks_final_dividend_amount(question: str) -> bool:
    return bool(_FINAL_DIVIDEND_REQUEST.search(_fold(question)))


_MERGER = re.compile(r"\b(?:sap nhap|hop nhat doanh nghiep|merger|merge)\b")
_ASK_REASON = re.compile(r"^\s*sao\b|\b(?:vi sao|tai sao|ly do|why)\b")
_MERGER_REASON = re.compile(
    r"\b(?:ly do|vi muc dich|voi muc dich|nham|xuat phat tu|"
    r"nhung khong du (?:kha nang|nang luc)|because|due to|in order to)\b"
)


def _asks_earlier_and_later_milestones(question: str, text: str) -> bool:
    earlier = _EARLIER_STAGE_QUESTION.search(text)
    if earlier is None:
        return False
    subsequent = text[earlier.end():earlier.end() + 180]
    for clause in re.split(r"[?!.;]", subsequent):
        if (
            _LATER_STAGE.search(clause)
            and _MILESTONE.search(clause)
            and (_ASK_WHEN.search(clause) or _ASK_CONFIRMED_MILESTONE.search(clause)
                 or re.search(r"\b(?:thang|hom) (?:nao|may)\b", clause))
            and not re.search(r"\b(?:du an khac|cong trinh khac|another project)\b", clause)
        ):
            projects = {
                scope.project for part in re.split(r"[?!.;]", question)
                if (scope := named_news_scope(part)) and scope.project
            }
            return len(projects) <= 1
    return False


def _insider_trade_side(action: str) -> str:
    return "mua" if action in {"mua", "nhan chuyen nhuong"} else "ban"


def _insider_trade_instrument(unit: str) -> str:
    return "rights" if unit.startswith("quyen") else "shares"


def _insider_trade_requirements(text: str) -> tuple[str, ...]:
    if not _INSIDER_CONTEXT.search(text):
        return ()
    requests = list(_TRADE_REQUEST.finditer(text))
    units = {_insider_trade_instrument(unit) for request in requests if (unit := request["unit"])}
    targets = []
    for request in requests:
        unit = (
            _insider_trade_instrument(request["unit"]) if request["unit"]
            else next(iter(units)) if len(units) == 1 else None
        )
        if unit is None:
            continue
        stage = "registered" if request["stage"] in _INSIDER_EXPLICIT_PLANS else "executed"
        targets.append(_INSIDER_QUANTITY_TARGETS[stage, _insider_trade_side(request["action"]), unit])
    if not targets:
        return ()
    planned_only = all(target.startswith("insider_registered_") for target in targets)
    if re.search(r"\b(?:ket thuc|hoan tat) (?:ngay nao|khi nao)\b", text):
        targets.append("insider_planned_trade_end" if planned_only else "insider_trade_end")
    if _OWNERSHIP.search(text) or _INSIDER_OWNERSHIP_QUESTION.search(text):
        targets.append("insider_planned_trade_ownership" if planned_only else "insider_trade_ownership")
    return tuple(dict.fromkeys(targets))


def coverage_requirements(question: str) -> tuple[str, ...]:
    """Return requirements only when the question makes these outputs explicit."""
    if project := saved_project_history(question):
        return project.targets
    question = normalize_dividend_question(question)
    text = _fold(question)
    # A preceding event can locate the requested fact without being a second
    # requested output (e.g. asking for capital after a dividend payment).
    text = re.sub(
        r"(?:^|(?<=,))\s*(?:sau khi|truoc khi|after|before)\b[^,;?!]*,\s*"
        r"(?=[^.!?;]*\b(?:bao nhieu|the nao|muc nao|ra sao|khi nao|how much|what)\b)",
        " ",
        text,
    )
    if _HANDOVER_SCHEDULE.search(text) and _HANDOVER_IMPACT.search(text):
        return ("handover_schedule_impact",)
    if _LAND_LEASE.search(text) and re.search(r"\b(?:met vuong|m2|dien tich|bao nhieu ha)\b", text):
        return ("land_leased_area", "land_converted_area") if _LAND_CONVERSION.search(text) else (
            "land_leased_area",
        )
    if insider_trade := _insider_trade_requirements(text):
        return insider_trade
    if re.search(_LOAN_TOPIC, text) and _LOAN_AMOUNT_ASK.search(text):
        return ("loan_amount",)
    if _BRAND_VALUATION.search(text) and "bao nhieu" in text:
        if "ngan hang tu nhan" in text:
            return ("brand_valuation", "brand_private_bank_rank")
        return ("brand_valuation",)
    if _FX_SWAP.search(text):
        requested_swap_details = tuple(
            target for target, pattern in (
                ("swap_tenor", _SWAP_TENOR_ASK), ("swap_funding_currency", _SWAP_CURRENCY_ASK),
            ) if pattern.search(text)
        )
        if requested_swap_details:
            return requested_swap_details
    if all(pattern.search(text) for pattern in (_WARRANT_BOND, _VOTE, _RIGHTS_RECORD, _ASK_DAY)):
        return ("bond_vote_record_date",)
    if is_private_equity_offering(question):
        return tuple(
            target for target, pattern in (
                ("placement_quantity", _PLACEMENT_QUANTITY_REQUEST),
                ("placement_price", _PLACEMENT_PRICE_REQUEST),
                ("placement_investors", _PLACEMENT_INVESTORS_REQUEST),
            ) if pattern.search(text)
        )
    if _RIGHTS_OFFER.search(text):
        broad = _RIGHTS_TERMS.search(text)
        return tuple(
            target for target, pattern in (
                ("offering_quantity", _RIGHTS_QUANTITY_REQUEST),
                ("offering_price", _RIGHTS_PRICE),
                ("offering_ratio", _RIGHTS_RATIO),
                ("offering_record_date", _RIGHTS_RECORD),
                ("offering_transfer", _RIGHTS_TRANSFER),
                ("offering_subscription", _RIGHTS_SUBSCRIBE),
            ) if broad or pattern.search(text)
        )
    payer_requested = bool(
        _DIVIDEND_PAYER_ASK.search(text) and (
            _DIVIDEND.search(text)
            or _CASH_PER_SHARE.search(text) and re.search(r"\b(?:tam ung|chi tra|pay)\b", text)
        )
    )
    if _DIVIDEND.search(text) or payer_requested:
        revision = asks_dividend_revision(question)
        trading_date = _DIVIDEND_TRADING_QUESTION.search(text)
        cash_per_share = asks_cash_per_share(question)
        amount = _DIVIDEND_AMOUNT_REQUEST.search(text) or cash_per_share
        actual = _ACTUAL_PAYMENT_REQUEST.search(text)
        scheduled_payment = _DATE_REQUEST.search(text) or any(
            _ASK_PAYMENT_WHEN.search(clause)
            and not (
                _RECORD_REQUEST.search(clause)
                or _ACTUAL_PAYMENT_REQUEST.search(clause)
                or _DIVIDEND_TRADING_QUESTION.search(clause)
            )
            for clause in re.split(r"[?!;,]|\b(?:va|and)\b", text)
        )
        payment_date = scheduled_payment or (
            _ASK_WHEN.search(text) and not (trading_date or actual or _RECORD_REQUEST.search(text))
        )
        return tuple(
            key for key, found in (
                ("dividend_original_plan", revision),
                ("dividend_revision", revision),
                ("dividend_amount", amount and not revision),
                ("dividend_payer", payer_requested),
                ("dividend_payer_relation", payer_requested),
                ("dividend_quoted_amount", cash_per_share and _DIVIDEND_COMPARISON_ASK.search(text)),
                ("record_date", _RECORD_REQUEST.search(text)),
                ("payment_date", payment_date),
                ("dividend_trading_date", trading_date),
                ("actual_payment", actual),
            ) if found
        )
    if _OWNERSHIP.search(text) and (
        _PERCENT_VALUE.search(text) or re.search(r"\b(?:bao nhieu|may) phan tram\b", text)
    ):
        if _OWNERSHIP_CONDITION_ASK.search(text):
            return ("ownership_actual", "ownership_conditional", "ownership_condition")
        if _CONDITIONAL_OWNERSHIP_ASK.search(text):
            return ("ownership_actual", "ownership_conditional")
        return ("ownership_actual",)
    if _DIVESTMENT.search(text) and (
        _DIVESTMENT_RATIO_ASK.search(text) or re.search(r"\b(?:chua|chu truong|xong)\b", text)
    ):
        return ("divestment_status", "divestment_ratio") if (
            _DIVESTMENT_RATIO_ASK.search(text)
        ) else ("divestment_status",)
    if (
        _AFTER_TAX.search(text)
        and _PLAN.search(text)
        and _PLAN_CHANGE.search(text)
        and re.search(r"\b(?:tu bao nhieu|bao nhieu len|bao nhieu sang|from how much)\b", text)
    ):
        return ("profit_target_change",)
    if _APPOINTMENT_ASK.search(text):
        return ("appointment", "appointment_date") if (
            _ASK_WHEN.search(text) or _EFFECTIVE_FROM.search(text)
            or re.search(r"\b(?:hom nao|hom may)\b", text)
        ) else ("appointment",)
    if _MERGER.search(text) and _ASK_REASON.search(text):
        return ("merger_reason",)
    next_step = _NEXT_STEP_QUESTION.search(text)
    if _MILESTONE.search(text) and (
        _PROJECT.search(text) or (scope := named_news_scope(question)) and scope.project
    ):
        both = bool(_BOTH_STAGES.search(text)) or _asks_earlier_and_later_milestones(question, text)
        equipment = _WHICH_EQUIPMENT.search(text)
        planned = _PLAN.search(text)
        wants_actual = (
            both or _OBSERVED.search(text) or _ASK_CONFIRMED_MILESTONE.search(text)
            or not planned and _ASK_WHEN.search(text)
        )
        return tuple(
            key for key, found in (
                ("next_project_step", next_step),
                ("planned_milestone", (both or planned) and not equipment),
                ("observed_milestone", wants_actual and (not equipment or _WHOLE.search(text))),
                ("operating_milestone", equipment),
            ) if found
        )
    return ("next_project_step",) if next_step else ()


def disclosure_history_requested(question: str) -> bool:
    """Identify a specific transaction or plan rather than a recent-news roundup."""
    return bool(
        {"divestment_status", "ownership_conditional", "profit_target_change"}
        .intersection(coverage_requirements(question))
    )


def answer_target_context(
    document: NewsDocument, start: int, end: int, *, question: str = "",
) -> str:
    """Keep title context available for exact sentences that omit the topic."""
    if _DIVIDEND_PAYER_ASK.search(_fold(question)):
        # Attach the nearest declaration only to a schedule or an explicit same-ticker
        # relationship in the same retained passage. A truncated gap is a hard boundary.
        preceding = _fold(document.text[:start].rsplit("\n", 1)[-1])
        exact = _fold(document.text[start:end])
        boundaries = list(_DIVIDEND_PAYER.finditer(preceding))
        if boundaries:
            declaration = boundaries[-1]
            if (
                (relation := _DIVIDEND_PAYER_RELATION.match(exact))
                and relation["ticker"] == declaration["ticker"]
                or len(preceding) - declaration.end() <= 260
                and not re.search(r"\b(?:dot khac|mot dot khac|cong ty khac)\b", preceding[declaration.end():])
                and (_RECORD_REQUEST.search(exact) or _PAYMENT.search(exact))
            ):
                return f"{document.title}\n{declaration.group(0)}"
    return document.title


def _matching_offering_targets(text: str, title: str) -> set[str]:
    """Read exact offer terms in a clause about the offer named in its headline."""
    if not (_RIGHTS_OFFER.search(text) or _RIGHTS_OFFER.search(title)):
        return set()
    matched = set()
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", text):
        if _DIVIDEND.search(clause):
            continue
        offered_shares = _RIGHTS_OFFERED_SHARES.search(clause)
        if offered_shares:
            matched.add("offering_quantity")
        if (
            (_RIGHTS_PRICE.search(clause) or (
                _RIGHTS_OFFER.search(clause) and re.search(r"\bvoi gia\b", clause)
            ))
            and _RIGHTS_PRICE_VALUE.search(clause)
        ):
            matched.add("offering_price")
        if _RIGHTS_RATIO.search(clause) and _RIGHTS_RATIO_VALUE.search(clause):
            matched.add("offering_ratio")
        if _DAY.search(clause):
            for target, pattern in (
                ("offering_record_date", _RIGHTS_RECORD),
                ("offering_transfer", _RIGHTS_TRANSFER),
                ("offering_subscription", _RIGHTS_SUBSCRIBE),
            ):
                if pattern.search(clause):
                    matched.add(target)
    return matched


def is_offering_term_continuation(quote: str) -> bool:
    """Recognize term-only sentences that can inherit a verified offering title."""
    return bool(re.match(
        r"^(?:ngay dang ky cuoi cung|thoi gian (?:chuyen nhuong quyen mua|dang ky (?:dat )?mua)|"
        r"(?:voi )?gia (?:chao ban|ban|phat hanh)|ty le thuc hien quyen|"
        r"danh sach (?:gom )?\d{1,5} nha dau tu|"
        r"record date|rights transfer|subscription (?:period|deadline)|(?:offer|issue) price)\b",
        _fold(quote),
    ))


def matches_dividend_fiscal_year(question: str, quote: str) -> bool:
    """Prefer the passage that names the dividend's fiscal basis explicitly."""
    return bool(dividend_fiscal_years(question) & dividend_fiscal_years(quote))


def _matching_dividend_revision_targets(text: str, title: str) -> set[str]:
    matched: set[str] = set()
    if _DIVIDEND_AMOUNT_VALUE.search(text):
        changed_terms = _DIVIDEND_REPLACED_TERMS.search(text)
        revision = not _DIVIDEND_HYPOTHETICAL_AMENDMENT.search(text) and (
            changed_terms or _DIVIDEND_DECIDED_AMENDMENT.search(text)
            or _FINAL_DIVIDEND_SOURCE.search(text) and _DIVIDEND_AMENDMENT.search(text)
        )
        if revision:
            matched.add("dividend_revision")
        if _DIVIDEND_ORIGINAL_PLAN.search(text) and (
            changed_terms or not _DIVIDEND_AMENDMENT.search(text)
        ):
            matched.add("dividend_original_plan")
    if _has_dividend_trading_date(text, title):
        matched.add("dividend_implementation_notice")
    return matched


def _has_dividend_trading_date(text: str, title: str) -> bool:
    if not any(
        _DIVIDEND.search(source) and _DIVIDEND_SHARE_ISSUE.search(source)
        for source in (text, title)
    ):
        return False
    trading = _DIVIDEND_TRADING_NOTICE.search(text)
    if not trading:
        return False
    clause = re.split(r"[;?!]| - ", text[trading.end():], maxsplit=1)[0]
    return bool(_DAY.search(clause[:95]) and not re.search(r"\b(?:chua|khong|unspecified)\b", clause))


def _matching_placement_targets(text: str, title: str) -> set[str]:
    placement = is_private_equity_offering(text)
    if not placement and not is_private_equity_offering(title):
        return set()
    matched = set()
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", text):
        if _DIVIDEND.search(clause) or _RIGHTS_OFFER.search(clause):
            continue
        # A new transaction quantity must be attached to a private placement,
        # not another issuance mentioned in the same article.
        own_offer = is_private_equity_offering(clause)
        if own_offer and _PLACEMENT_QUANTITY.search(clause):
            matched.add("placement_quantity")
        if (own_offer or is_offering_term_continuation(clause)) and _PLACEMENT_PRICE.search(clause):
            matched.add("placement_price")
        if (own_offer or re.match(r"^(?:danh sach|dot chao ban nay)\b", clause)) and (
            _PLACEMENT_INVESTORS.search(clause)
        ):
            matched.add("placement_investors")
    return matched


_CORPORATE_EVENT_TARGETS = frozenset({
    "ownership_actual", "ownership_conditional", "ownership_condition", "divestment_status",
    "divestment_ratio", "divestment_pending_approval", "profit_target_change",
    "appointment", "appointment_date", "merger_reason",
})


def _matching_corporate_targets(text: str, title: str, requested: str) -> set[str]:
    matched = set()
    if _PERCENT_VALUE.search(text) and _OWNERSHIP.search(text):
        if _CONDITIONAL_OWNERSHIP.search(text):
            matched.add("ownership_conditional")
        elif not _NOT_CONFIRMED.search(text):
            matched.add("ownership_actual")
    if _OWNERSHIP_PENDING_TRANSACTION.search(text):
        matched.add("ownership_condition")
    if _DIVESTMENT.search(text):
        if _DIVESTMENT_PROPOSAL.search(text) or (
            _DIVESTMENT_COMPLETE.search(text) and not _NOT_CONFIRMED.search(text)
        ):
            matched.add("divestment_status")
        if _APPROVAL_PENDING.search(text):
            matched.add("divestment_pending_approval")
        if _PERCENT_VALUE.search(text) and (
            _PLAN.search(text) or _DIVESTMENT_COMPLETE.search(text)
        ):
            matched.add("divestment_ratio")
    if (
        _AFTER_TAX.search(text) and _PLAN_TARGET_PAIR.search(text)
        and (_PLAN.search(text) or _PLAN.search(title))
        and not _RECORDED_RESULT.search(text)
        and not (re.search(r"\bcong ty me\b", text)
                 and not re.search(r"\bcong ty me\b", requested))
    ):
        matched.add("profit_target_change")
    appointment = _APPOINTMENT.search(text)
    if appointment and not _NOT_CONFIRMED.search(text):
        requested_role = _APPOINTMENT_ROLE.search(requested)
        destination = _APPOINTMENT_DESTINATION.search(appointment[0])
        mentioned_role = _APPOINTMENT_ROLE.search(appointment[0])
        assigned_role = destination["role"] if destination else (
            mentioned_role[0] if mentioned_role else None
        )
        if not requested_role or requested_role[0] == assigned_role:
            matched.add("appointment")
            if _EFFECTIVE_FROM.search(text) and _DAY.search(text):
                matched.add("appointment_date")
    if (_MERGER.search(text) or _MERGER.search(title)) and _MERGER_REASON.search(text):
        matched.add("merger_reason")
    return matched


def _matching_insider_trade_targets(text: str, title: str, requested: str) -> set[str]:
    matched = set()
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", text):
        planned = _TRADE_PLANNED_CONTEXT.search(clause)
        executed = _TRADE_EXECUTED_CONTEXT.search(clause)
        for quantity in _TRADE_QUANTITY.finditer(clause):
            prefix = clause[:quantity.start()].rsplit(", ", 1)[-1]
            plan = _TRADE_PLAN_PREFIX.search(prefix)
            if _TRADE_UNCERTAIN_PREFIX.search(prefix):
                continue
            side = _insider_trade_side(quantity["action"])
            unit = _insider_trade_instrument(quantity["unit"])
            if plan:
                if plan["stage"] != "dang ky" and re.search(r"\bdang ky\b", requested):
                    continue
                matched.add(_INSIDER_QUANTITY_TARGETS["registered", side, unit])
                if unit == "rights" and _TRADE_RIGHTS_EQUIVALENCE.search(
                    clause[quantity.end():quantity.end() + 160]
                ):
                    matched.add(_INSIDER_QUANTITY_TARGETS["registered", side, "shares"])
            elif executed or not (planned or _TRADE_PLANNED_CONTEXT.search(title)):
                matched.add(_INSIDER_QUANTITY_TARGETS["executed", side, unit])
        for zero in _TRADE_ZERO.finditer(clause):
            prefix = clause[:zero.start()].rsplit(", ", 1)[-1]
            if _TRADE_UNCERTAIN_PREFIX.search(prefix) or _TRADE_PLANNED_CONTEXT.search(prefix):
                continue
            matched.add(_INSIDER_QUANTITY_TARGETS[
                "executed", _insider_trade_side(zero["action"]), _insider_trade_instrument(zero["unit"]),
            ])
        if _SHARE_TRADE_END.search(clause) and _DAY.search(clause):
            if planned:
                matched.add("insider_planned_trade_end")
            elif not _NOT_CONFIRMED.search(clause):
                matched.add("insider_trade_end")
        if (
            _SHARE_TRADE_OWNERSHIP.search(clause) and _OWNERSHIP.search(clause)
            and _PERCENT_VALUE.search(clause)
        ):
            reported_after_execution = (
                clause.lstrip().startswith("sau giao dich,")
                and _TRADE_EXECUTED_CONTEXT.search(title)
                and not _TRADE_PLANNED_CONTEXT.search(title)
                and not _CONDITIONAL_OWNERSHIP.search(clause)
                and not re.search(r"\b(?:neu|gia su)\b", clause)
            )
            if planned and not reported_after_execution:
                matched.add("insider_planned_trade_ownership")
            elif not re.search(r"\b(?:chua|khong)\b", clause):
                matched.add("insider_trade_ownership")
    return matched


def matching_news_answer_targets(
    requirements: tuple[str, ...],
    quote: str,
    *,
    context: str = "",
    question: str = "",
) -> frozenset[str]:
    """Recognize support from an exact quote, allowing topic context from its headline."""
    if not requirements:
        return frozenset()
    question = normalize_dividend_question(question)
    text = _fold(quote)
    title = _fold(context)
    requested = _fold(question)
    matched: set[str] = set()
    if "handover_schedule_impact" in requirements:
        return frozenset({"handover_schedule_impact"}) if any(
            _HANDOVER_SCHEDULE.search(clause) and _HANDOVER_IMPACT.search(clause)
            and not clause.endswith("?")
            for clause in re.split(r"(?<=[.!?;])\s+|\n+", text)
        ) else frozenset()
    if "loan_amount" in requirements:
        source_year = _LOAN_EVENT_YEAR.search(text)
        requested_year = _LOAN_EVENT_YEAR.search(requested)
        if requested_year:
            relevant = re.search(rf"\b{requested_year[1]}\b", text)
        elif _LOAN_FIRST.search(requested):
            relevant = _LOAN_FIRST.search(text)
        else:
            relevant = not (source_year or _LOAN_BACKGROUND.search(text))
        if relevant and _LOAN_AMOUNT_SOURCE.search(text):
            return frozenset({"loan_amount"})
        return frozenset()
    if "land_leased_area" in requirements and _AREA_VALUE.search(text):
        if _LAND_LEASE.search(text):
            matched.add("land_leased_area")
        if "land_converted_area" in requirements and _LAND_CONVERSION.search(text):
            matched.add("land_converted_area")
        return frozenset(matched)
    if any(target.startswith("insider_") for target in requirements):
        return frozenset(_matching_insider_trade_targets(text, title, requested).intersection(requirements))
    if "brand_valuation" in requirements:
        if _BRAND_VALUE.search(text):
            matched.add("brand_valuation")
        if "brand_private_bank_rank" in requirements and _PRIVATE_BANK_RANK.search(text):
            matched.add("brand_private_bank_rank")
        return frozenset(matched)
    if {"swap_tenor", "swap_funding_currency"}.intersection(requirements):
        if not _FX_SWAP.search(text):
            return frozenset()
        return frozenset(
            target for target, pattern in (
                ("swap_tenor", _SWAP_TENOR), ("swap_funding_currency", _SWAP_FUNDING_CURRENCY),
            ) if target in requirements and pattern.search(text)
        )
    if any(target.startswith("project_") for target in requirements):
        project = saved_project_history(question)
        if not project:
            return frozenset()
        if "project_planned_investment" in requirements and _PROJECT_INVESTMENT_SOURCE.search(text):
            matched.add("project_planned_investment")
        if "project_service_schedule" in requirements and _PROJECT_SERVICE_SOURCE.search(text):
            matched.add("project_service_schedule")
        if "project_actual_revenue" in requirements and any(
            _PROJECT_REVENUE_SOURCE.search(clause) and not _NOT_CONFIRMED.search(clause)
            and any(re.search(r"(?<!\w)" + re.escape(_fold(alias)) + r"(?!\w)", clause)
                    for alias in project_aliases(project.project))
            for clause in re.split(r"(?<=[.!?;])\s+|\n+", text)
        ):
            matched.add("project_actual_revenue")
        return frozenset(matched)
    if _CORPORATE_EVENT_TARGETS.intersection(requirements):
        return frozenset(_matching_corporate_targets(text, title, requested).intersection(requirements))
    if any(target.startswith("placement_") for target in requirements):
        return frozenset(_matching_placement_targets(text, title).intersection(requirements))
    if any(target.startswith("offering_") for target in requirements):
        return frozenset(_matching_offering_targets(text, title).intersection(requirements))
    if "bond_vote_record_date" in requirements:
        if all(pattern.search(text) for pattern in (_RIGHTS_RECORD, _DAY, _VOTE)) and not (
            _DIVIDEND.search(text)
        ):
            return frozenset({"bond_vote_record_date"})
        return frozenset()
    has_dividend = _DIVIDEND.search(text) or _DIVIDEND.search(title)
    payer_requested = "dividend_payer" in requirements
    payer_context = _DIVIDEND_PAYER.search(title) if payer_requested else None
    named_payer = _DIVIDEND_PAYER.search(text) if payer_requested else None
    if named_payer:
        matched.add("dividend_payer")
    if (
        payer_context and (relation := _DIVIDEND_PAYER_RELATION.match(text))
        and relation["ticker"] == payer_context["ticker"]
    ):
        matched.add("dividend_payer_relation")
    fiscal_years = dividend_fiscal_years(question)
    quoted_years = dividend_fiscal_years(quote) or dividend_fiscal_years(context)
    revision = any(target in requirements for target in (
        "dividend_revision", "dividend_original_plan", "dividend_implementation_notice",
    ))
    cash_per_share = asks_cash_per_share(question)
    trading_requested = "dividend_trading_date" in requirements
    has_wrong_form = (
        not (revision or trading_requested) and (_CASH.search(requested) or cash_per_share)
        and not asks_dividend_form_choice(requested)
        and (
            _STOCK_DIVIDEND.search(text) and not _CASH.search(text)
            or _CASH.search(requested) and not _CASH.search(text) and not _CASH.search(title)
        )
    )
    comparison_supported = False
    if "dividend_quoted_amount" in requirements and has_dividend:
        requested_amounts = {re.sub(r"\D", "", value) for value in _CASH_AMOUNT.findall(requested)}
        comparison_supported = any(
            re.sub(r"\D", "", found["per_share"] or found["received"]) in requested_amounts
            for found in _CASH_PER_SHARE.finditer(text)
        )
        if comparison_supported and _DIVIDEND_FULL_YEAR_TOTAL.search(text):
            matched.add("dividend_quoted_amount")
    if has_dividend and (not payer_requested or payer_context or named_payer) and not has_wrong_form and (
        not fiscal_years or not quoted_years or bool(fiscal_years & quoted_years)
    ):
        if revision:
            matched.update(_matching_dividend_revision_targets(text, title) & set(requirements))
        if trading_requested and _has_dividend_trading_date(text, title):
            matched.add("dividend_trading_date")
        installment_requested = bool(_DIVIDEND_INSTALLMENT.search(requested))
        if (
            "dividend_amount" in requirements
            and _DIVIDEND.search(text)
            and (_CASH_PER_SHARE.search(text) if cash_per_share else _DIVIDEND_AMOUNT_VALUE.search(text))
            and (not installment_requested or _DIVIDEND_INSTALLMENT.search(text))
            and (not installment_requested or not _DIVIDEND_FULL_YEAR_TOTAL.search(text))
            and (
                not asks_final_dividend_amount(requested) or _FINAL_DIVIDEND_SOURCE.search(text)
            )
            and (
                not _APPROVAL.search(requested)
                or _APPROVED.search(text) and _APPROVED_AMOUNT.search(text)
            )
        ):
            matched.add("dividend_amount")
            if comparison_supported:
                matched.add("dividend_quoted_amount")
        # A day must occur in the same clause as the corresponding shareholder action.
        for clause in re.split(r"(?<=[.!?;])\s+|\n+", text):
            day = _DAY.search(clause)
            if "record_date" in requirements and day and (
                _RECORD.search(clause) or payer_context and _RECORD_REQUEST.search(clause)
            ):
                matched.add("record_date")
            payment_times = list(_DAY.finditer(clause))
            if not _ASK_DAY.search(requested):
                payment_times.extend(_MONTH.finditer(clause))
            if "payment_date" in requirements and any(
                (prefix := re.split(r"[,;]", clause[:match.start()])[-1])
                and _PAYMENT_DAY.search(prefix) and not _RECORD.search(prefix)
                for match in payment_times
            ):
                matched.add("payment_date")
            if (
                "actual_payment" in requirements
                and _ACTUAL_PAYMENT.search(clause)
                and not _NOT_CONFIRMED.search(clause)
            ):
                matched.add("actual_payment")
    if "next_project_step" in requirements and any(
        _NEXT_STEP_ACTION.match(text, link.end()) for link in _NEXT_STEP_LINK.finditer(text)
    ):
        matched.add("next_project_step")
    if _PROJECT.search(text) or _PROJECT.search(title) or _EQUIPMENT.search(text):
        dated = _DAY.search(text) or _MONTH.search(text)
        if "planned_milestone" in requirements and _PLAN.search(text) and dated:
            if _MILESTONE.search(text):
                matched.add("planned_milestone")
        for clause in re.split(r"[,;]", text):
            if not _OBSERVED.search(clause) or _NOT_CONFIRMED.search(clause):
                continue
            if "observed_milestone" in requirements and dated:
                if not _WHOLE.search(requested) or _WHOLE.search(clause):
                    matched.add("observed_milestone")
        if (
            "operating_milestone" in requirements
            and _EQUIPMENT.search(text)
            and _OBSERVED.search(text)
            and not _NEGATED_OPERATION.search(text)
            and (not _ASK_WHEN.search(requested) or dated)
        ):
            matched.add("operating_milestone")
    return frozenset(matched)
