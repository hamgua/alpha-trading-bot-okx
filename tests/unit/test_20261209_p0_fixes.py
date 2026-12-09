"""2026-12-09 日志归因 P0-1 ~ P0-3 修复回归测试。

覆盖:
P0-1: AccountService.get_equity 读取账户总权益 (eq/cashBal+upl) 而非 availEq,
      避免开仓占用保证金导致回撤总闸误触发 30% 停机。
P0-2: StopLossManager 在已锁定 initial_stop 时禁止低浮盈区 (+0.31%/+0.19R)
      通过 entry-based 棘轮过早贴平保本, 统一由 trailing (1R 保本/2R 追踪) 驱动。
P0-3: calculate_all_indicators 输出真实 price_position (不再恒回退 0.5),
      且 HighPriceBuyOptimizer 在 level="low" 时不触发 0.5>=0.35 误惩罚。
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from alpha_trading_bot.ai.high_price_buy_optimizer import (
    HighPriceBuyConfig,
    HighPriceBuyOptimizer,
)
from alpha_trading_bot.config.models import (
    Config,
    ExchangeConfig,
    StopLossConfig,
    TradingConfig,
)
from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.core.stop_loss_manager import StopLossManager
from alpha_trading_bot.exchange.account_service import AccountService
from alpha_trading_bot.utils.technical import calculate_all_indicators

# ==================== P0-1: 回撤总闸总权益口径 ====================


@pytest.mark.asyncio
async def test_account_service_get_equity_prefers_eq_over_avail_eq() -> None:
    """12-07 11:02 实例: 开 0.04 张占用 1.85 USDT 保证金后 availEq=5.06,
    但账户总权益 eq=6.96。get_equity 必须返回 eq=6.96, get_balance 仍返回 availEq=5.06。
    """

    class _Exchange:
        def private_get_account_balance(self, params):
            return {
                "code": "0",
                "data": [
                    {
                        "totalEq": "6.965",
                        "details": [
                            {
                                "ccy": "USDT",
                                "eq": "6.9650",
                                "availEq": "5.0586",
                                "availBal": "5.0586",
                                "cashBal": "6.9085",
                                "upl": "0.0565",
                            }
                        ],
                    }
                ],
            }

    service = AccountService(_Exchange(), "BTC/USDT:USDT")
    assert await service.get_balance() == pytest.approx(5.0586)
    assert await service.get_equity() == pytest.approx(6.9650)


@pytest.mark.asyncio
async def test_account_service_get_equity_fallbacks_to_cash_plus_upl() -> None:
    """当 eq 缺失或为 0 时, 回退 cashBal + upl。"""

    class _Exchange:
        def private_get_account_balance(self, params):
            return {
                "code": "0",
                "data": [
                    {
                        "details": [
                            {
                                "ccy": "USDT",
                                "availEq": "5.06",
                                "cashBal": "6.90",
                                "upl": "0.06",
                            }
                        ]
                    }
                ],
            }

    service = AccountService(_Exchange(), "BTC/USDT:USDT")
    assert await service.get_equity() == pytest.approx(6.96)


@pytest.mark.asyncio
async def test_check_drawdown_uses_get_equity_not_avail_balance(
    tmp_path: Path,
) -> None:
    """模拟 12-07 11:02 场景: HWM=7.25, 开仓后 availEq=5.06 (看似回撤30.2%),
    总权益 eq=6.96 (实际回撤 4.0%) → 回撤总闸不得误触发停机。
    """
    config = Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(test_mode=True),
    )
    bot = TradingBot(config)
    bot._drawdown_guard = type(bot._drawdown_guard)(threshold=0.30, data_dir=tmp_path)
    bot._drawdown_guard.check(7.25)

    bot._exchange = MagicMock()
    bot._exchange.get_balance = AsyncMock(return_value=5.06)
    bot._exchange.get_equity = AsyncMock(return_value=6.96)

    await bot._check_drawdown()

    assert bot._drawdown_status is not None
    assert bot._drawdown_status.halted is False
    assert bot._drawdown_status.drawdown == pytest.approx((7.25 - 6.96) / 7.25)


# ==================== P0-2: 禁止低浮盈区过早保本棘轮 ====================


@pytest.mark.asyncio
async def test_long_small_profit_keeps_initial_atr_stop_no_early_ratchet(
    tmp_path: Path,
) -> None:
    """12-07 10:57→11:02 实例:
    入场 47282.4, 初始 ATR 止损 46509.02 (-1.63%, R=773.38)。
    5 分钟后价格 47427.2 (+0.31%, 仅 +0.19R < 1.0R) 时,
    不得将止损拉到 47272.94 (-0.02%), 应保留初始止损 46509.02。
    """
    config = Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(
            test_mode=True,
            real_trading_confirmed=True,
            runtime_environment="dev",
            trailing_stop_enabled=True,
            trailing_breakeven_at_r=1.0,
            trailing_activate_at_r=2.0,
        ),
        stop_loss=StopLossConfig(
            stop_loss_entry_based=True,
            stop_loss_percent=0.005,
            stop_loss_profit_percent=0.0002,
            stop_loss_tolerance_percent=0.001,
            price_vs_entry_tolerance_percent=0.001,
        ),
    )
    pm = PositionManager(config, data_dir=tmp_path)
    pm.update_position(0.04, 47282.4, "BTC/USDT:USDT", side="long")
    pm.set_stop_order("SL_INIT", 46509.02)
    pm.set_initial_stop(46509.02)

    exchange = MagicMock()
    exchange.get_algo_orders = AsyncMock(return_value=[])
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.cancel_algo_order = AsyncMock(return_value=(True, ""))
    exchange.create_stop_loss = AsyncMock(return_value="SL_NEW")

    slm = StopLossManager(exchange, config, pm)
    await slm.update_stop_loss(47427.2, atr_percent=0.015)

    exchange.create_stop_loss.assert_not_awaited()
    assert pm.last_stop_price == pytest.approx(46509.02)


@pytest.mark.asyncio
async def test_long_reaching_1r_moves_stop_to_breakeven(tmp_path: Path) -> None:
    """当多单浮盈达到 1R 时, trailing 接管并将止损移至保本位 (entry*1.001)。"""
    config = Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(
            test_mode=True,
            real_trading_confirmed=True,
            runtime_environment="dev",
            trailing_stop_enabled=True,
            trailing_breakeven_at_r=1.0,
            trailing_activate_at_r=2.0,
        ),
        stop_loss=StopLossConfig(stop_loss_tolerance_percent=0.001),
    )
    pm = PositionManager(config, data_dir=tmp_path)
    pm.update_position(0.04, 47282.4, "BTC/USDT:USDT", side="long")
    pm.set_stop_order("SL_INIT", 46509.02)
    pm.set_initial_stop(46509.02)

    exchange = MagicMock()
    exchange.get_algo_orders = AsyncMock(return_value=[])
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.cancel_algo_order = AsyncMock(return_value=(True, ""))
    exchange.create_stop_loss = AsyncMock(return_value="SL_BE")

    slm = StopLossManager(exchange, config, pm)
    # 1R = 47282.4 + (47282.4 - 46509.02) = 48055.78
    await slm.update_stop_loss(48060.0, atr_percent=0.015)

    exchange.create_stop_loss.assert_awaited_once()
    assert exchange.create_stop_loss.call_args.kwargs["stop_price"] == pytest.approx(
        47282.4 * 1.001
    )


# ==================== P0-3: price_position 计算与低位误惩罚修复 ====================


def test_calculate_all_indicators_computes_price_position() -> None:
    """calculate_all_indicators 应真实计算 price_position (0~1), 不再缺失导致恒 0.5。"""
    lows = [46000.0 + i * 10 for i in range(30)]
    highs = [47000.0 + i * 10 for i in range(30)]
    # 最近24根最低=46060, 最高=47290; 当前收盘=46306 → 约 0.20
    closes = [46500.0] * 29 + [46306.0]
    res = calculate_all_indicators(closes, highs, lows, closes)

    assert "price_position" in res
    expected = (46306.0 - 46060.0) / (47290.0 - 46060.0)
    assert res["price_position"] == pytest.approx(expected, abs=1e-4)


def test_high_price_buy_optimizer_low_level_no_false_penalty() -> None:
    """12-07 18:28 实例复现:
    level="low", RSI=60.3, price_position=0.5 (或真实低位 0.15) 时,
    不应触发 '价格位置过高(0.5%>0.35%)' 与 'RSI过高(60.3>50)' 的双重误惩罚。
    """
    opt = HighPriceBuyOptimizer(HighPriceBuyConfig())
    market_data = {
        "price": 47872.9,
        "technical": {
            "price_position": 0.5,
            "rsi": 60.3,
            "trend_strength": 0.25,
            "trend_direction": "up",
        },
    }
    res = opt.optimize_high_price_buy(
        market_data=market_data,
        original_confidence=0.80,
        original_can_buy=True,
        buy_mode="low",
        original_signal="BUY",
    )
    assert res.should_buy is True
    assert res.penalty_applied is False
    assert res.adjusted_confidence == pytest.approx(0.80)
