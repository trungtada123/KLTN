"""Native emoji for Telegram labels."""

ICONS = {
    "brand": "🧭",
    "ask": "💬",
    "news": "📰",
    "price": "💹",
    "chart": "📊",
    "compare": "⚖️",
    "watch": "🔔",
    "cancel": "✖️",
    "new": "✏️",
    "portfolio": "💼",
    "source": "📄",
    "calendar": "🗓️",
    "info": "ℹ️",
    "status_success": "✅",
    "status_partial": "🟡",
    "status_error": "⚠️",
}


def icon_label(kind: str, text: str) -> str:
    return f"{ICONS[kind]} {text}"
