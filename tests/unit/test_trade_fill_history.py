"""成交历史接口与完整性回归，禁止使用真实凭据或网络。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.exchange.client import ExchangeClient


@pytest.mark.asyncio
async def test_trade_bills_uses_supported_fills_history_and_normalizes() -> None:
    raw = {
        "instId": "BTC-USDT-SWAP",
        "tradeId": "t1",
        "ordId": "o1",
        "side": "sell",
        "posSide": "long",
        "fillPx": "60000",
        "fillSz": "0.02",
        "fillTime": "123456789",
        "fillPnl": "-0.1",
        "fee": "-0.003",
        "feeCcy": "USDT",
    }
    endpoint = MagicMock(return_value={"code": "0", "data": [raw]})
    client = ExchangeClient.__new__(ExchangeClient)
    client.exchange = SimpleNamespace(private_get_trade_fills_history=endpoint)
    client._raw_executor = None
    result = await client.get_trade_bills("BTC/USDT:USDT", limit=20)
    assert len(result) == 1
    assert result[0]["realizedPnl"] == "-0.1"
    assert result[0]["ts"] == "123456789"
    assert result[0]["fillSz"] == "0.02"
    assert result[0]["tradeId"] == "t1"
    endpoint.assert_called_once_with(
        {"instType": "SWAP", "instId": "BTC-USDT-SWAP", "limit": "20"}
    )


@pytest.mark.asyncio
async def test_trade_bills_rejects_api_error_response(
    caplog: pytest.LogCaptureFixture,
) -> None:
    endpoint = MagicMock(
        return_value={"code": "50011", "msg": "rate limit", "data": []}
    )
    client = ExchangeClient.__new__(ExchangeClient)
    client.exchange = SimpleNamespace(private_get_trade_fills_history=endpoint)
    client._raw_executor = None
    assert await client.get_trade_bills("BTC/USDT:USDT") == []
    assert "50011" in caplog.text


@pytest.mark.asyncio
async def test_trade_bills_missing_endpoint_is_visible(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = ExchangeClient.__new__(ExchangeClient)
    client.exchange = SimpleNamespace()
    client._raw_executor = None
    assert await client.get_trade_bills("BTC/USDT:USDT") == []
    assert "成交账单" in caplog.text
