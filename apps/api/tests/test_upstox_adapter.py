"""Tests for the Upstox adapter — all HTTP calls mocked, no live credentials.

See docs/development-guide.md "Testing Strategy": broker adapters must be
testable against recorded/mocked responses, not live broker accounts.
"""

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from app.integrations.broker.base import (
    BrokerAPIError,
    BrokerAuthError,
    BrokerRateLimitError,
    BrokerTokenExpiredError,
)
from app.integrations.broker.upstox import UpstoxAdapter


def _mock_response(status_code: int, json_body: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_body
    resp.text = str(json_body)
    return resp


class TestGetLoginUrl:
    def test_contains_redirect_uri_and_state(self, monkeypatch):
        monkeypatch.setenv("UPSTOX_API_KEY", "test-client-id")
        adapter = UpstoxAdapter()
        url = adapter.get_login_url("http://localhost:3000/broker-callback", "test-state-token")
        assert "client_id=test-client-id" in url
        assert "redirect_uri=http://localhost:3000/broker-callback" in url
        assert "state=test-state-token" in url


class TestExchangeCode:
    def test_success(self):
        adapter = UpstoxAdapter()
        with patch.object(
            adapter,
            "_http_post_token",
            return_value=_mock_response(
                200, {"access_token": "acc-123", "extended_token": "ext-456"}
            ),
        ):
            tokens = adapter.exchange_code("auth-code", "http://localhost:3000/broker-callback")

        assert tokens.access_token == "acc-123"
        assert tokens.refresh_token == "ext-456"
        assert tokens.expires_at is not None

    def test_failure_raises_broker_auth_error(self):
        adapter = UpstoxAdapter()
        with patch.object(
            adapter, "_http_post_token", return_value=_mock_response(400, {"error": "bad code"})
        ):
            with pytest.raises(BrokerAuthError):
                adapter.exchange_code("bad-code", "http://localhost:3000/broker-callback")

    def test_missing_access_token_raises(self):
        adapter = UpstoxAdapter()
        with patch.object(adapter, "_http_post_token", return_value=_mock_response(200, {})):
            with pytest.raises(BrokerAuthError):
                adapter.exchange_code("auth-code", "http://localhost:3000/broker-callback")


class TestFetchHoldings:
    def test_success(self):
        adapter = UpstoxAdapter()
        body = {
            "data": [
                {
                    "trading_symbol": "RELIANCE",
                    "isin": "INE002A01018",
                    "exchange": "NSE",
                    "quantity": 10,
                    "average_price": 2500.5,
                }
            ]
        }
        with patch.object(adapter, "_http_get_holdings", return_value=_mock_response(200, body)):
            holdings = adapter.fetch_holdings("acc-123")

        assert len(holdings) == 1
        assert holdings[0].symbol == "RELIANCE"
        assert holdings[0].isin == "INE002A01018"
        assert holdings[0].quantity == 10.0
        assert holdings[0].avg_cost_price == 2500.5

    def test_expired_token_raises_distinct_error(self):
        adapter = UpstoxAdapter()
        with patch.object(adapter, "_http_get_holdings", return_value=_mock_response(401, {})):
            with pytest.raises(BrokerTokenExpiredError):
                adapter.fetch_holdings("expired-token")

    def test_rate_limit_raises_distinct_error(self):
        adapter = UpstoxAdapter()
        with patch.object(adapter, "_http_get_holdings", return_value=_mock_response(429, {})):
            with pytest.raises(BrokerRateLimitError):
                adapter.fetch_holdings("acc-123")

    def test_other_failure_raises_generic_api_error(self):
        adapter = UpstoxAdapter()
        with patch.object(adapter, "_http_get_holdings", return_value=_mock_response(500, {})):
            with pytest.raises(BrokerAPIError):
                adapter.fetch_holdings("acc-123")

    def test_empty_holdings_list(self):
        adapter = UpstoxAdapter()
        with patch.object(
            adapter, "_http_get_holdings", return_value=_mock_response(200, {"data": []})
        ):
            holdings = adapter.fetch_holdings("acc-123")
        assert holdings == []


class TestFetchHistoricalPrices:
    """`fetch_historical_prices` feeds the volatility figure (ADR-024).

    It was entirely uncovered before 2026-08-13 — the whole method, including
    every error mapping. It is the one adapter path that runs per *instrument*
    per sync rather than once, so its failure modes are the ones most likely to
    be hit in production, and a wrong value here becomes a health metric shown
    on a public profile.
    """

    FROM_DATE = date(2026, 1, 1)
    TO_DATE = date(2026, 1, 3)

    def _fetch(self, adapter, response):
        with patch.object(adapter, "_http_get_historical_candles", return_value=response):
            return adapter.fetch_historical_prices(
                "acc-123", "INE009A01021", "NSE", self.FROM_DATE, self.TO_DATE
            )

    def test_success_parses_date_and_close(self):
        """Protects the candle field mapping: index 0 is the date, index 4 the close.

        Upstox returns [timestamp, open, high, low, close, volume, oi]. Reading
        the wrong index would silently produce a plausible-but-wrong series —
        volatility computed from opens instead of closes, with nothing failing.
        """
        body = {
            "data": {
                "candles": [
                    ["2026-01-03T00:00:00+05:30", 100.0, 110.0, 99.0, 105.5, 1000, 0],
                    ["2026-01-02T00:00:00+05:30", 98.0, 104.0, 97.0, 102.25, 900, 0],
                ]
            }
        }
        adapter = UpstoxAdapter()
        points = self._fetch(adapter, _mock_response(200, body))

        assert [p.trade_date for p in points] == [date(2026, 1, 3), date(2026, 1, 2)]
        assert [p.close for p in points] == [105.5, 102.25]

    def test_expired_token_raises_distinct_error(self):
        """401 must map to BrokerTokenExpiredError, not the generic API error.

        sync_service branches on this type to mark the connection as needing a
        reconnect rather than retrying — the distinction ADR-034 relies on.
        """
        adapter = UpstoxAdapter()
        with pytest.raises(BrokerTokenExpiredError):
            self._fetch(adapter, _mock_response(401, {"error": "unauthorized"}))

    def test_rate_limit_raises_distinct_error(self):
        """429 must map to BrokerRateLimitError so the retry policy backs off.

        Rate limits are per *application*, so this is the failure the windowed
        fan-out (ADR-046) exists to avoid and the one most likely under load.
        """
        adapter = UpstoxAdapter()
        with pytest.raises(BrokerRateLimitError):
            self._fetch(adapter, _mock_response(429, {"error": "too many requests"}))

    def test_server_error_raises_generic_api_error(self):
        """Any other non-200 is a BrokerAPIError — retryable, not a token problem."""
        adapter = UpstoxAdapter()
        with pytest.raises(BrokerAPIError):
            self._fetch(adapter, _mock_response(503, {"error": "service unavailable"}))

    def test_one_malformed_candle_does_not_discard_the_rest(self):
        """Protects the `continue` in the parse loop.

        A single bad row must not cost the whole series. Without this branch a
        malformed candle raises and the instrument silently loses its price
        history, which downstream reads as "no volatility available" rather than
        as an error.
        """
        body = {
            "data": {
                "candles": [
                    ["2026-01-03T00:00:00+05:30", 100.0, 110.0, 99.0, 105.5, 1000, 0],
                    ["not-a-date", 1, 2, 3, 4, 5, 6],  # unparseable date
                    ["2026-01-02T00:00:00+05:30", 98.0, 104.0, 97.0, "n/a", 900, 0],  # bad close
                    ["2026-01-01T00:00:00+05:30"],  # truncated row
                    ["2026-01-01T00:00:00+05:30", 90.0, 95.0, 89.0, 93.0, 800, 0],
                ]
            }
        }
        adapter = UpstoxAdapter()
        points = self._fetch(adapter, _mock_response(200, body))

        assert [p.trade_date for p in points] == [date(2026, 1, 3), date(2026, 1, 1)]
        assert [p.close for p in points] == [105.5, 93.0]

    def test_missing_candles_key_returns_empty_not_error(self):
        """Protects the `.get("data", {}).get("candles", [])` defensive default.

        An instrument with no history in the requested window is a normal state,
        not a failure — a KeyError here would fail an entire sync over one
        newly-listed holding.
        """
        adapter = UpstoxAdapter()
        assert self._fetch(adapter, _mock_response(200, {})) == []
        assert self._fetch(adapter, _mock_response(200, {"data": {}})) == []
