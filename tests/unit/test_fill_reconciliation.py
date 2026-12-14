"""平仓成交聚合回归测试。"""

from datetime import datetime
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock

import pytest

from alpha_trading_bot.config.models import Config
from alpha_trading_bot.core.bot import TradingBot


@pytest.mark.asyncio
async def test_reconciliation_weights_deduplicates_and_includes_entry_fee() -> None:
    bot = TradingBot(Config())
    bot.position_manager.update_position(0.04, 60000, "BTC/USDT:USDT", side="long")
    bot.position_manager._entry_time = datetime.fromtimestamp(1000).isoformat()

    def fill(
        trade_id: str,
        side: str,
        size: str,
        price: str,
        pnl: str,
        fee: str,
        **extra: Any,
    ) -> Dict[str, Any]:
        return dict(
            tradeId=trade_id,
            side=side,
            fillSz=size,
            fillPx=price,
            realizedPnl=pnl,
            fee=fee,
            feeCcy="USDT",
            ts="1001000",
            instId="BTC-USDT-SWAP",
            posSide="long",
            **extra,
        )

    close_a = fill("a", "sell", "0.01", "59000", "-0.1", "-0.001")
    close_b = fill("b", "sell", "0.03", "58000", "-0.6", "-0.003")
    entry = fill("e", "buy", "0.04", "60000", "0", "-0.004")
    wrong_symbol = {**close_a, "tradeId": "x", "instId": "ETH-USDT-SWAP"}
    wrong_position = {**close_a, "tradeId": "y", "posSide": "short"}
    malformed = {**close_a, "tradeId": "bad", "fee": "nan"}
    bot._exchange = MagicMock()
    bot._exchange.get_trade_bills = AsyncMock(
        return_value=[
            close_a,
            close_a,
            close_b,
            entry,
            wrong_symbol,
            wrong_position,
            malformed,
        ]
    )
    spy = MagicMock()
    bot.position_manager._persistence.record_trade = spy
    await bot._record_realized_pnl_from_bills()
    values = spy.call_args.kwargs
    assert values["price"] == pytest.approx(58250)
    assert values["pnl"] == pytest.approx(-0.708)
    assert "entry_fee_complete=True" in values["reason"]


@pytest.mark.asyncio
async def test_short_close_retains_pnl_sign_and_marks_missing_entry_fee() -> None:
    bot = TradingBot(Config())
    bot.position_manager.update_position(0.02, 60000, "BTC/USDT:USDT", side="short")
    bot.position_manager._entry_time = datetime.fromtimestamp(1000).isoformat()
    bot._exchange = MagicMock()
    bot._exchange.get_trade_bills = AsyncMock(
        return_value=[
            {
                "tradeId": "s",
                "side": "buy",
                "posSide": "short",
                "fillSz": "0.02",
                "fillPx": "59000",
                "realizedPnl": "0.2",
                "fee": "-0.001",
                "feeCcy": "USDT",
                "ts": "1001000",
            }
        ]
    )
    spy = MagicMock()
    bot.position_manager._persistence.record_trade = spy
    await bot._record_realized_pnl_from_bills()
    values = spy.call_args.kwargs
    assert values["side"] == "short"
    assert values["pnl"] == pytest.approx(0.199)
    assert "entry_fee_complete=False" in values["reason"]


@pytest.mark.parametrize("size", ["0.01", "", "nan"])
@pytest.mark.asyncio
async def test_reconciliation_does_not_confirm_incomplete_close(size: str) -> None:
    bot = TradingBot(Config())
    bot.position_manager.update_position(0.04, 60000, "BTC/USDT:USDT", side="long")
    bot.position_manager._entry_time = datetime.fromtimestamp(1000).isoformat()
    bot._exchange = MagicMock()
    bot._exchange.get_trade_bills = AsyncMock(
        return_value=[
            {
                "tradeId": "a",
                "side": "sell",
                "fillSz": size,
                "fillPx": "59000",
                "realizedPnl": "-0.1",
                "fee": "-0.001",
                "ts": "1001000",
            }
        ]
    )
    spy = MagicMock()
    bot.position_manager._persistence.record_trade = spy
    await bot._record_realized_pnl_from_bills()
    spy.assert_not_called()
