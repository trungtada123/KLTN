"""CafeF disclosure references shared by the scanner and its operators."""

import re
from urllib.parse import urlsplit, urlunsplit


def cafef_disclosure_reference(value: object, ticker: str) -> tuple[str, str] | None:
    """Return the canonical detail URL and ID only for the requested issuer."""
    if not isinstance(value, str) or len(value) > 2048 or any(
        char.isspace() or ord(char) < 32 for char in value
    ):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.casefold() not in {"cafef.vn", "www.cafef.vn"}:
        return None
    path = parts.path.casefold()
    match = re.fullmatch(rf"/du-lieu/{re.escape(ticker.casefold())}-(\d+)/[a-z0-9-]+\.chn", path)
    if not match:
        return None
    return urlunsplit(("https", "cafef.vn", path, "", "")), match[1]
