"""Tests for automatic retries, User-Agent, and correlation-id behavior."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from polymarket_us import (
    AsyncPolymarketUS,
    BadRequestError,
    InternalServerError,
    PolymarketUS,
    RateLimitError,
    _retry,
)

TEST_SECRET_KEY = "nWGxne/9WmC6hEr0kuwsxERJxWl7MmkZcDusAxyuf2A="


def _response(status_code: int, payload: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status_code,
        json=payload if payload is not None else {"message": "error"},
        request=httpx.Request("GET", "http://test"),
    )


class TestBackoff:
    """Backoff delay computation."""

    @pytest.mark.parametrize("delay", [30.0, 60.0, 3600.0])
    def test_retry_delay_stays_bounded(self, delay: float) -> None:
        assert _retry.backoff_delay(0, retry_after=delay) == 8.0

    @pytest.mark.parametrize("delay", [-1.0, float("inf"), float("-inf"), float("nan")])
    def test_invalid_retry_after_uses_local_backoff(self, delay: float) -> None:
        assert 0.25 <= _retry.backoff_delay(0, retry_after=delay) <= 0.5

    def test_generated_backoff_stays_capped(self) -> None:
        assert 4.0 <= _retry.backoff_delay(10) <= 8.0

    def test_honors_small_retry_after(self) -> None:
        assert _retry.backoff_delay(5, retry_after=1.5) == 1.5


class TestSyncRetries:
    """Retry behavior for the synchronous client."""

    @patch("time.sleep")
    @patch.object(httpx.Client, "request")
    def test_waits_for_server_retry_after(
        self, mock_request: MagicMock, mock_sleep: MagicMock
    ) -> None:
        limited = _response(429)
        limited.headers["Retry-After"] = "8"
        mock_request.side_effect = [limited, _response(200, {"events": []})]
        with PolymarketUS() as client:
            assert client.events.list() == {"events": []}
        mock_sleep.assert_called_once_with(8.0)

    @patch("time.sleep")
    @patch.object(httpx.Client, "request")
    def test_retries_get_on_500_then_succeeds(
        self, mock_request: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_request.side_effect = [_response(500), _response(200, {"events": []})]
        client = PolymarketUS()

        result = client.events.list()

        assert result == {"events": []}
        assert mock_request.call_count == 2
        assert mock_sleep.call_count == 1

    @patch("time.sleep")
    @patch.object(httpx.Client, "request")
    def test_get_exhausts_retries(self, mock_request: MagicMock, mock_sleep: MagicMock) -> None:
        mock_request.return_value = _response(503)
        client = PolymarketUS(max_retries=2)

        with pytest.raises(InternalServerError):
            client.events.list()

        assert mock_request.call_count == 3  # initial + 2 retries
        assert mock_sleep.call_count == 2

    @patch("time.sleep")
    @patch.object(httpx.Client, "request")
    def test_retries_get_on_connect_error_then_succeeds(
        self, mock_request: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_request.side_effect = [
            httpx.ConnectError("boom"),
            _response(200, {"events": []}),
        ]
        client = PolymarketUS()

        result = client.events.list()

        assert result == {"events": []}
        assert mock_request.call_count == 2
        assert mock_sleep.call_count == 1

    @patch("time.sleep")
    @patch.object(httpx.Client, "request")
    def test_post_is_never_retried(self, mock_request: MagicMock, mock_sleep: MagicMock) -> None:
        mock_request.return_value = _response(500)
        client = PolymarketUS(key_id="test-key", secret_key=TEST_SECRET_KEY)

        with pytest.raises(InternalServerError):
            client.orders.create({"marketSlug": "m", "intent": "ORDER_INTENT_BUY_LONG"})

        assert mock_request.call_count == 1
        assert mock_sleep.call_count == 0

    @patch.object(httpx.Client, "request")
    def test_4xx_is_not_retried(self, mock_request: MagicMock) -> None:
        mock_request.return_value = _response(400)
        client = PolymarketUS()

        with pytest.raises(BadRequestError):
            client.events.list()

        assert mock_request.call_count == 1

    @patch.object(httpx.Client, "request")
    def test_error_carries_request_id(self, mock_request: MagicMock) -> None:
        mock_request.return_value = _response(400)
        client = PolymarketUS(max_retries=0)

        with pytest.raises(BadRequestError) as exc_info:
            client.events.list()

        assert exc_info.value.request_id is not None

    @patch.object(httpx.Client, "request")
    def test_sends_user_agent_and_correlation_headers(self, mock_request: MagicMock) -> None:
        mock_request.return_value = _response(200, {"events": []})
        client = PolymarketUS()

        client.events.list()

        headers = mock_request.call_args.kwargs["headers"]
        assert headers["User-Agent"].startswith("polymarket-us-python/")
        assert headers["poly-correlation-id"]


class TestAsyncRetries:
    """Retry behavior for the asynchronous client."""

    @patch("asyncio.sleep", new_callable=AsyncMock)
    @patch.object(httpx.AsyncClient, "request", new_callable=AsyncMock)
    async def test_async_waits_for_server_retry_after(
        self, mock_request: AsyncMock, mock_sleep: AsyncMock
    ) -> None:
        limited = _response(429)
        limited.headers["Retry-After"] = "8"
        mock_request.side_effect = [limited, _response(200, {"events": []})]
        async with AsyncPolymarketUS() as client:
            assert await client.events.list() == {"events": []}
        mock_sleep.assert_awaited_once_with(8.0)

    @patch("asyncio.sleep", new_callable=AsyncMock)
    @patch.object(httpx.AsyncClient, "request", new_callable=AsyncMock)
    async def test_async_retries_get_on_500_then_succeeds(
        self, mock_request: AsyncMock, mock_sleep: AsyncMock
    ) -> None:
        mock_request.side_effect = [_response(500), _response(200, {"events": []})]
        client = AsyncPolymarketUS()

        result = await client.events.list()

        assert result == {"events": []}
        assert mock_request.call_count == 2
        assert mock_sleep.await_count == 1
        await client.close()


@pytest.mark.parametrize("header", ["30", "3600", "100000000000000000000", "9" * 400])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_oversized_retry_after_preserves_status_error(
    header: str, asynchronous: bool
) -> None:
    body = {"message": "rate limited", "details": [{"reason": "quota exhausted"}]}
    response = _response(429, body)
    response.headers["Retry-After"] = header
    with (
        patch("time.sleep") as sync_sleep,
        patch("asyncio.sleep", new_callable=AsyncMock) as async_sleep,
    ):
        with pytest.raises(RateLimitError) as exc_info:
            if asynchronous:
                with patch.object(httpx.AsyncClient, "request", new_callable=AsyncMock) as request:
                    request.return_value = response
                    async with AsyncPolymarketUS(timeout=0.001) as client:
                        await client.events.list()
            else:
                with patch.object(httpx.Client, "request") as request:
                    request.return_value = response
                    with PolymarketUS(timeout=0.001) as client:
                        client.events.list()
        assert request.call_count == 1
        sync_sleep.assert_not_called()
        async_sleep.assert_not_awaited()
    error = exc_info.value
    assert error.status_code == 429
    assert error.body == body
    assert error.response is response
    assert error.response.headers["Retry-After"] == header
    assert error.response.text == response.text


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_oversized_retry_after_does_not_reach_real_timer(asynchronous: bool) -> None:
    # Do not mock sleep: sync would overflow, async would outlive this test's bound.
    response = _response(429)
    response.headers["Retry-After"] = "100000000000000000000"
    with pytest.raises(RateLimitError):
        if asynchronous:
            with patch.object(httpx.AsyncClient, "request", new_callable=AsyncMock) as request:
                request.return_value = response
                async with AsyncPolymarketUS(timeout=0.001) as client:
                    await asyncio.wait_for(client.events.list(), timeout=1)
        else:
            with patch.object(httpx.Client, "request") as request:
                request.return_value = response
                with PolymarketUS(timeout=0.001) as client:
                    client.events.list()
    assert request.call_count == 1
