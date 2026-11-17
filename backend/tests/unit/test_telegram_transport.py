import logging

import httpx
import pytest
from app.integrations.telegram.transport import (
    TelegramApiError,
    TelegramConflict,
    TelegramDeliveryUnknown,
    TelegramForbidden,
    TelegramRateLimited,
    TelegramTransport,
    TelegramUnauthorized,
)

_TOKEN = "123456:mock-token-do-not-log"


@pytest.mark.asyncio
async def test_document_upload_keeps_binary_content_and_ambiguous_delivery_is_not_retried():
    calls = []

    def handle(request):
        calls.append(request)
        assert request.headers["content-type"].startswith("multipart/form-data;")
        assert b"%PDF-original" in request.content
        assert b"Trang 3" in request.content
        raise httpx.ReadTimeout("timeout", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        transport = TelegramTransport(_TOKEN, client=client)
        with pytest.raises(TelegramDeliveryUnknown) as exc:
            await transport.call(
                "sendDocument", {"chat_id": 42, "caption": "Trang 3"},
                files={"document": ("report.pdf", b"%PDF-original", "application/pdf")}
            )
    assert len(calls) == 1
    assert _TOKEN not in str(exc.value)


@pytest.mark.asyncio
async def test_call_uses_mock_transport_and_returns_result() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = TelegramTransport(_TOKEN, client=client)
        result = await transport.send_message(17, "mock only")

    assert result == {"message_id": 42}
    assert requests[0].url.path.endswith(f"/bot{_TOKEN}/sendMessage")
    assert requests[0].read() == b'{"chat_id":17,"text":"mock only"}'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "error_type"),
    [
        (401, 401, TelegramUnauthorized),
        (403, 403, TelegramForbidden),
        (409, 409, TelegramConflict),
        (400, 400, TelegramApiError),
    ],
)
async def test_api_errors_are_typed_and_never_include_token(
    status: int, code: int, error_type: type[Exception]
) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={"ok": False, "error_code": code, "description": f"bad {_TOKEN}"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = TelegramTransport(_TOKEN, client=client)
        with pytest.raises(error_type) as captured:
            await transport.call("getMe", {})

    assert _TOKEN not in str(captured.value)
    assert _TOKEN not in repr(captured.value)
    assert _TOKEN not in captured.value.args[0]


@pytest.mark.asyncio
async def test_429_retries_only_after_server_delay_within_configured_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0
    sleeps: list[float] = []

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                429,
                json={
                    "ok": False,
                    "error_code": 429,
                    "parameters": {"retry_after": 2},
                },
            )
        return httpx.Response(200, json={"ok": True, "result": ["update"]})

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("app.integrations.telegram.transport.asyncio.sleep", record_sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = TelegramTransport(
            _TOKEN,
            client=client,
            max_429_retries=2,
            max_retry_after_seconds=3,
        )
        assert await transport.call("getUpdates", {}) == ["update"]

    assert attempts == 2
    assert sleeps == [2]


@pytest.mark.asyncio
async def test_429_beyond_bound_is_returned_without_retry_or_long_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0
    sleeps: list[float] = []

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            429,
            json={"ok": False, "error_code": 429, "parameters": {"retry_after": 120}},
        )

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("app.integrations.telegram.transport.asyncio.sleep", record_sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = TelegramTransport(
            _TOKEN,
            client=client,
            max_429_retries=5,
            max_retry_after_seconds=2,
        )
        with pytest.raises(TelegramRateLimited) as captured:
            await transport.send_message(17, "do not duplicate")

    assert captured.value.retry_after == 120
    assert attempts == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_ambiguous_send_timeout_is_typed_once_and_token_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    attempts = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout(f"network issue at {_TOKEN}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = TelegramTransport(_TOKEN, client=client, max_429_retries=5)
        with caplog.at_level(logging.WARNING):
            with pytest.raises(TelegramDeliveryUnknown) as captured:
                await transport.send_message(17, "may already have arrived")

    assert attempts == 1
    assert _TOKEN not in str(captured.value)
    assert captured.value.__context__ is None
    assert _TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_log_records_redact_token_before_handlers_see_them(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("test.telegram.redaction")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200))
    ) as client:
        TelegramTransport(_TOKEN, client=client)
        with caplog.at_level(logging.WARNING):
            logger.warning("debug URL was %s", f"https://api.telegram.org/bot{_TOKEN}/getMe")

    assert _TOKEN not in caplog.text
    assert "[REDACTED_TELEGRAM_TOKEN]" in caplog.text
