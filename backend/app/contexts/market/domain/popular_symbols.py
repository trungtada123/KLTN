"""Stable display universe for the live market dashboard.

This is intentionally an application allow-list of liquid Vietnamese equities,
not a provider ranking and not a place for derivatives or covered warrants.
"""

POPULAR_SYMBOLS: tuple[str, ...] = (
    "VCB", "VIC", "VHM", "FPT", "HPG", "VNM", "MSN", "MWG", "SSI", "VRE",
    "CTG", "BID", "TCB", "MBB", "ACB", "VPB", "STB", "HDB", "VCI", "VND",
    "HCM", "GMD", "GAS", "PLX", "SAB", "POW", "REE", "KDH", "NLG", "PDR",
    "DXG", "DGC", "DPM", "DCM", "BMP", "PNJ", "FRT", "DGW", "VHC", "KBC",
    "BCM", "NVL", "TCH", "HAG", "HSG", "NKG", "VIX", "SHB", "EIB", "OCB",
)

# SSI's securitiesByBoard response may only expose the ticker.  These stable
# display labels are reference metadata (not prices/fundamentals) and keep the
# dashboard useful when the provider omits a company name.
POPULAR_COMPANY_NAMES: dict[str, str] = {
    "VCB": "Ngân hàng TMCP Ngoại thương Việt Nam",
    "VIC": "Tập đoàn Vingroup - CTCP",
    "VHM": "CTCP Vinhomes",
    "FPT": "CTCP FPT",
    "HPG": "CTCP Tập đoàn Hòa Phát",
    "VNM": "CTCP Sữa Việt Nam",
    "MSN": "CTCP Tập đoàn Masan",
    "MWG": "CTCP Đầu tư Thế Giới Di Động",
    "SSI": "CTCP Chứng khoán SSI",
    "VRE": "CTCP Vincom Retail",
    "CTG": "Ngân hàng TMCP Công thương Việt Nam",
    "BID": "Ngân hàng TMCP Đầu tư và Phát triển Việt Nam",
    "TCB": "Ngân hàng TMCP Kỹ thương Việt Nam",
    "MBB": "Ngân hàng TMCP Quân Đội",
    "ACB": "Ngân hàng TMCP Á Châu",
    "VPB": "Ngân hàng TMCP Việt Nam Thịnh Vượng",
    "STB": "Ngân hàng TMCP Sài Gòn Thương Tín",
    "HDB": "Ngân hàng TMCP Phát triển Thành phố Hồ Chí Minh",
    "VCI": "CTCP Chứng khoán Vietcap",
    "VND": "CTCP Chứng khoán VNDIRECT",
    "HCM": "CTCP Chứng khoán Thành phố Hồ Chí Minh",
    "GMD": "CTCP Gemadept",
    "GAS": "Tổng công ty Khí Việt Nam - CTCP",
    "PLX": "Tập đoàn Xăng dầu Việt Nam",
    "SAB": "Tổng công ty Bia - Rượu - Nước giải khát Sài Gòn",
    "POW": "Tổng công ty Điện lực Dầu khí Việt Nam",
    "REE": "CTCP Cơ điện lạnh",
    "PNJ": "CTCP Vàng bạc Đá quý Phú Nhuận",
    "FRT": "CTCP Bán lẻ Kỹ thuật số FPT",
    "KBC": "Tổng công ty Phát triển Đô thị Kinh Bắc",
    "BCM": "Tổng công ty Đầu tư và Phát triển Công nghiệp",
    "SHB": "Ngân hàng TMCP Sài Gòn - Hà Nội",
    "EIB": "Ngân hàng TMCP Xuất nhập khẩu Việt Nam",
    "OCB": "Ngân hàng TMCP Phương Đông",
    "KDH": "CTCP Đầu tư và Kinh doanh Nhà Khang Điền",
    "NLG": "CTCP Đầu tư Nam Long",
    "PDR": "CTCP Phát triển Bất động sản Phát Đạt",
    "DXG": "CTCP Tập đoàn Đất Xanh",
    "DGC": "CTCP Tập đoàn Hóa chất Đức Giang",
    "DPM": "Tổng công ty Phân bón và Hóa chất Dầu khí",
    "DCM": "CTCP Phân bón Dầu khí Cà Mau",
    "BMP": "CTCP Nhựa Bình Minh",
    "DGW": "CTCP Thế giới số",
    "VHC": "CTCP Vĩnh Hoàn",
    "NVL": "CTCP Tập đoàn Đầu tư Địa ốc No Va",
    "TCH": "CTCP Đầu tư Dịch vụ Tài chính Hoàng Huy",
    "HAG": "CTCP Hoàng Anh Gia Lai",
    "HSG": "CTCP Tập đoàn Hoa Sen",
    "NKG": "CTCP Thép Nam Kim",
    "VIX": "CTCP Chứng khoán VIX",
}

POPULAR_SECTORS: dict[str, str] = {
    **{s: "Ngân hàng" for s in (
        "VCB", "CTG", "BID", "TCB", "MBB", "ACB", "VPB", "STB", "HDB", "SHB", "EIB", "OCB"
    )},
    **{s: "Chứng khoán" for s in ("SSI", "VCI", "VND", "HCM", "VIX")},
    **{s: "Bất động sản" for s in (
        "VIC", "VHM", "VRE", "KDH", "NLG", "PDR", "DXG", "NVL", "TCH", "KBC", "BCM"
    )},
    **{s: "Thực phẩm và đồ uống" for s in ("VNM", "MSN", "SAB")},
    **{s: "Công nghệ" for s in ("FPT", "DGW")},
    **{s: "Vật liệu xây dựng" for s in ("HPG", "HSG", "NKG", "BMP")},
    **{s: "Bán lẻ" for s in ("MWG", "PNJ", "FRT")},
    **{s: "Dầu khí và năng lượng" for s in ("GAS", "PLX", "POW")},
    **{s: "Hóa chất và phân bón" for s in ("DGC", "DPM", "DCM")},
    **{s: "Công nghiệp" for s in ("GMD", "REE", "VHC", "HAG")},
}
