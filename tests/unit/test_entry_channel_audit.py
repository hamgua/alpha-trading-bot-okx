"""独立规则通道阻断原因应进入周期审计，保持原决策结果。"""

from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.config.models import Config
from alpha_trading_bot.core.bot import TradingBot


@pytest.mark.asyncio
async def test_oversold_drawdown_skip_is_audited_without_order() -> None:
    bot = TradingBot(Config())
    bot.config.trading.oversold_buy_enabled = True
    bot.config.trading.oversold_buy_rsi_max = 25
    bot._drawdown_guard.check(100)
    bot._drawdown_status = bot._drawdown_guard.check(69)
    bot._open_position = MagicMock()
    market = {"technical": {"rsi": 20}, "low": 60000, "recent_drop_percent": 0}
    assert await bot._maybe_oversold_bottom_buy(market, 60000) is None
    assert market["entry_channel_audit"]["oversold"]["reason"] == "drawdown_halted"
    bot._open_position.assert_not_called()


@pytest.mark.asyncio
async def test_trend_volatility_skip_is_audited_without_order() -> None:
    bot = TradingBot(Config())
    bot.config.trading.trend_follow_enabled = True
    bot.config.trading.trend_follow_max_atr_percent = 0.0055
    bot._open_position = MagicMock()
    market = {
        "technical": {"rsi": 50, "trend_direction": "up", "atr_percent": 0.01},
        "change_percent": 3,
    }
    assert await bot._maybe_trend_follow(market, 60000) is None
    assert market["entry_channel_audit"]["trend"]["reason"] == "high_volatility"
    bot._open_position.assert_not_called()
