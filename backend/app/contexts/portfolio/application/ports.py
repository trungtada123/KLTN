from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol


class TradingProvider(Protocol):
    """Account-scoped, read-only boundary; implementations may be SSI or fixture."""

    provider_name: str

    async def balance(self, account: str | None = None) -> dict[str, Any]: ...

    async def positions(self, account: str | None = None) -> dict[str, Any]: ...

    async def orders(
        self,
        account: str | None = None,
        *,
        from_date: datetime | None = None,
        to_date: datetime | None = None,
    ) -> dict[str, Any]: ...
