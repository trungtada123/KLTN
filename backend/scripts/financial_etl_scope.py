"""Company selection shared by the CafeF collector and the recurring flow."""

import json
import re
from pathlib import Path

PILOT_TICKERS = ("PMS", "FPT", "PTX")
COLLECTION_PROFILES = {
    "demo": ("PMS",),
    "pilot": PILOT_TICKERS,
    "pilot_extended": (*PILOT_TICKERS, "HPG", "VCB", "SSI", "BID", "ACB"),
}


def load_issuers(path: Path, tickers: list[str]) -> dict[str, dict]:
    records = json.loads(path.read_text(encoding="utf-8-sig"))["issuers"]
    issuers = {}
    seen = set()
    for record in records:
        ticker = record["ticker"].upper()
        if not re.fullmatch(r"[A-Z0-9]{2,12}", ticker) or not record["company_name"].strip():
            raise ValueError("Issuer catalog has an invalid ticker or company name")
        if ticker in seen:
            raise ValueError(f"Duplicate issuer in catalog: {ticker}")
        seen.add(ticker)
        if not tickers or ticker in tickers:
            issuers[ticker] = record
    if not issuers or set(tickers) - issuers.keys():
        raise ValueError("The requested scope is empty or missing from the issuer catalog")
    return issuers
