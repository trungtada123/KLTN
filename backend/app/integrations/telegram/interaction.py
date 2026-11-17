"""Small guided input steps for native Telegram commands that submit without arguments."""

from __future__ import annotations

import re

from .commands import CommandResult, parse_command
from .state import SQLiteTelegramState

_SYMBOL = r"(?:[A-Za-z]{2,5}|[A-Za-z](?:\s+[A-Za-z]){1,4})"
_ONE_SYMBOL = re.compile(_SYMBOL)
_WITH_PERIOD = re.compile(_SYMBOL + r"(?:\s+(?:[1-9][0-9]*[dwmy]|all))?", re.IGNORECASE)
_COMPARE = re.compile(r"[A-Za-z]{2,5}(?:[\s,]+[A-Za-z]{2,5}){1,4}")


def begin_guided(
    state: SQLiteTelegramState, chat_id: int | str, command: str, *, now: float | None = None,
) -> CommandResult:
    """Set the next step and return a prompt without querying a provider."""
    result = parse_command(command)
    if result.kind != "prompt" or result.pending_command is None:
        raise ValueError("This command does not have a guided missing-argument step")
    state.set_pending_command(chat_id, result.pending_command, now=now)
    return result


def cancel_guided(state: SQLiteTelegramState, chat_id: int | str) -> bool:
    return state.clear_pending_command(chat_id)


def resolve_guided(
    state: SQLiteTelegramState, chat_id: int | str, text: str, *, now: float | None = None,
) -> str | None:
    """Expand a ticker reply once. A normal question instead leaves guided mode."""
    return resolve_interaction(state, chat_id, text, now=now)[0]


def resolve_interaction(
    state: SQLiteTelegramState, chat_id: int | str, text: str, *, now: float | None = None,
) -> tuple[str | None, str | None]:
    """Consume a one-shot menu input or a selected report for a free question."""
    pending = state.take_pending_command(chat_id, now=now)
    if pending is None:
        return None, None
    argument = text.strip()
    if argument.startswith("/"):
        return None, None
    if pending.startswith("report:"):
        return None, pending.removeprefix("report:")
    if pending == "/reports":
        return (f"{pending} {argument}", None) if len(argument) <= 120 else (None, None)
    pattern = _COMPARE if pending == "/compare" else (
        _WITH_PERIOD if pending in {"/chart", "/history"} else _ONE_SYMBOL
    )
    if pattern.fullmatch(argument) is None:
        return None, None
    expanded = f"{pending} {argument}"
    return expanded, None
