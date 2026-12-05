"""Link private Telegram identities and read Cash from the same Astro Fi database."""

import asyncio
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.contexts.identity.application.credential_vault import (
    CredentialCipher,
    SqlAlchemyCredentialVault,
)
from app.contexts.identity.application.telegram_link import begin_link, linked_account
from app.contexts.portfolio.application.telegram_cash import CashSummary, read_cash_summary
from app.core.config import Settings
from app.db.session import _session_factory
from app.integrations.telegram.presentation import safe_public_source_url


def portfolio_link_available(settings: Settings) -> bool:
    return (
        settings.account_auth_enabled
        and settings.credential_storage_mode.lower() == "database"
        and bool(settings.credential_encryption_key)
    )


def create_portfolio_link(settings: Settings, bot_id: str, chat_id: int) -> tuple[str, str]:
    with _session_factory(settings.database_url)() as db:
        return begin_link(db, bot_id, chat_id)


def read_linked_cash(settings: Settings, bot_id: str, chat_id: int) -> CashSummary | None:
    """Run in a worker thread so the vault's synchronous DB work cannot stall polling."""
    factory = _session_factory(settings.database_url)
    with factory() as db:
        link = linked_account(db, bot_id, chat_id)
        if link is None:
            return None
        if not settings.ssi_live_enabled:
            return CashSummary(status="provider_unavailable")
        vault = SqlAlchemyCredentialVault(db, CredentialCipher(settings.credential_encryption_key))
        summary = asyncio.run(
            asyncio.wait_for(
                read_cash_summary(vault, link[0], api_base_url=settings.ssi_api_base_url),
                timeout=settings.telegram_query_timeout_seconds,
            )
        )
    # Fresh transaction sees unlink/relink or a disabled user during the SSI read.
    with factory() as db:
        return summary if linked_account(db, bot_id, chat_id) == link else None


def portfolio_agent_message(result: dict) -> str:
    private = result.get("portfolio") or {}
    answer = str(result.get("answer") or "Chưa có kết quả.")
    stamp = private.get("as_of")
    if isinstance(stamp, str):
        stamp = datetime.fromisoformat(stamp)
    if private.get("source") in {"live", "saved"} and isinstance(stamp, datetime):
        label = "SSI Trading" if private["source"] == "live" else "Đang dùng bản lưu SSI"
        answer += f"\n\n{label} · {stamp.astimezone(ZoneInfo('Asia/Ho_Chi_Minh')):%H:%M %d/%m/%Y}"
    local_news = private.get("news") or {}
    items = []
    for row in local_news.get("items", []):
        if url := safe_public_source_url(row.get("url")):
            tickers = ", ".join(row["tickers"])
            quote = row.get("evidence")
            items.append("\n".join(filter(None, (f"{tickers} · {row['title']}", quote, url))))
    if local_news.get("status") == "empty":
        items.append("Chưa có bài phù hợp với các mã trong khoảng tra cứu.")
    elif local_news.get("status") == "unavailable":
        items.append("Chưa đọc được kho tin trong lượt này.")
    if items:
        answer += "\n\nTin liên quan đến danh mục\n\n" + "\n\n".join(items)
    links = {}
    for section in result.get("sections", []):
        for claim in section.get("claims", []):
            for evidence in claim.get("evidence", []):
                if url := safe_public_source_url(
                    evidence.get("canonical_url") or evidence.get("url")
                ):
                    links[url] = None
    if links:
        answer += "\n\nNguồn công khai\n" + "\n".join(list(links)[:6])
    if model := private.get("model"):
        answer += f"\n\nLập kế hoạch bằng {model}."
    return answer


def _shown(amount: Decimal | None) -> str:
    if amount is None:
        return "Chưa có dữ liệu"
    formatted = format(amount, ",.2f").rstrip("0").rstrip(".")
    return formatted.translate(str.maketrans(",.", ".,"))


def cash_message(summary: CashSummary) -> str:
    if summary.status != "ok":
        return {
            "ssi_auth_required": "Phiên SSI cần xác thực lại. Mở Kết nối SSI trên web rồi thử /portfolio.",
            "cash_unavailable": "SSI chưa trả tiểu khoản Cash cho tài khoản đã liên kết.",
            "cash_ambiguous": "Có nhiều tiểu khoản Cash. Mở Danh mục trên web để chọn tiểu khoản.",
            "provider_unavailable": "Chưa đọc được Danh mục Cash từ SSI. Bạn có thể thử lại sau.",
        }[summary.status]
    positions = summary.position_count if summary.position_count is not None else "Chưa có dữ liệu"
    return (
        "Danh mục Cash · SSI\n\n"
        f"Tiền mặt: {_shown(summary.cash)}\n"
        f"Tài sản ròng SSI báo: {_shown(summary.total_equity)}\n"
        f"Số mã đang nắm giữ: {positions}\n\n"
        "Giá trị giữ theo đơn vị SSI trả về."
    )
