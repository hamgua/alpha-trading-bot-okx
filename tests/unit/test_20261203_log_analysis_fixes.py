"""2026-12-03 日志分析 (12-01/12-02) 修复回归测试。

覆盖:
① 持仓对账后持久化清空 (幽灵仓位回归, 12-01 18:33 重启恢复已平空单)
② 真实 PnL 归因 (成交账单 + 模糊匹配重建止损单, 12-02 00:28 "未知保护单")
⑤ postOnly 限价开仓 (滑点/手续费, 12-01 05:03 滑点 +0.144%)
⑥ 犹豫带放宽默认关闭 (AI 置信度标定, 268/268 周期全 HOLD)
"""

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from alpha_trading_bot.config.thresholds import ADAPTIVE_BUY_RELIEF_ENABLED
from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.config.models import (
    Config,
    ExchangeConfig,
    TradingConfig,
)


def _make_config(live: bool = True) -> Config:
    return Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(
            test_mode=not live,
            real_trading_confirmed=True,
            runtime_environment="prod" if live else "dev",
            # 测试加速: postOnly 成交确认窗口 1s (生产默认 5s)
            entry_fill_wait_seconds=1,
        ),
    )


def _make_bot(tmp_path: Path, live: bool = True) -> TradingBot:
    config = _make_config(live=live)
    bot = TradingBot(config)
    bot.position_manager = PositionManager(config, data_dir=tmp_path)
    bot._exchange = MagicMock()
    bot._exchange.get_balance = AsyncMock(return_value=1000.0)
    bot._exchange.create_order = AsyncMock(return_value="ORD_1")
    bot._exchange.calculate_max_contracts = AsyncMock(return_value=0.03)
    bot._exchange.normalize_order_size = MagicMock(side_effect=lambda a: a)
    bot._exchange.create_stop_loss = AsyncMock(return_value="SL_ID")
    bot._exchange.create_take_profit = AsyncMock(return_value="TP_ID")
    bot._exchange.calculate_notional_usdt = MagicMock(
        side_effect=lambda amount, price: amount * price
    )
    bot._stop_loss_manager = None
    bot._decision_journal = None
    return bot


# ==================== ① 幽灵仓位: 对账后持久化清空 ====================


def test_update_from_exchange_empty_clears_persistence(tmp_path: Path) -> None:
    """12-01 18:33 实例: 16:14 对账发现仓位已在交易所平掉, 但持久化文件
    残留旧持仓 → 重启后 _restore_from_persistence 恢复幽灵仓位并重复归因。
    修复: update_from_exchange({}) 必须同步清空持久化。
    """
    config = _make_config(live=False)
    pm = PositionManager(config, data_dir=tmp_path)
    pm.update_position(0.01, 60576.2, "BTC/USDT:USDT", side="short")
    pm.set_stop_order("SL1", 60878.9)
    assert pm.has_position()

    # 交易所侧已平仓 (对账路径)
    pm.update_from_exchange({})
    assert not pm.has_position()

    # 模拟重启: 新 PositionManager 读同一 data_dir 不得恢复幽灵仓位
    pm2 = PositionManager(config, data_dir=tmp_path)
    assert not pm2.has_position(), "幽灵仓位: 持久化未在对账后清空"


# ==================== ② 真实 PnL 归因 ====================


@pytest.mark.asyncio
async def test_record_realized_pnl_from_bills(tmp_path: Path) -> None:
    """12-01/12-02 实例: 对账平仓路径无 record_trade(close), 台账只能拿
    启发式推断值 (12-01 16:14 误估 -0.04% vs 实际 ~-0.86%)。
    修复: 从 /trade/bills 汇总 realizedPnl+fee 落库真实 PnL。
    """
    bot = _make_bot(tmp_path)
    pm = bot.position_manager
    pm.update_position(0.01, 61017.8, "BTC/USDT:USDT", side="long")

    now_ms = int(time.time() * 1000)
    bot._exchange.get_trade_bills = AsyncMock(
        return_value=[
            # 开仓单 (buy, 应被过滤)
            {
                "side": "buy",
                "ts": str(now_ms - 10_000),
                "fillPx": "61017.8",
                "realizedPnl": "0",
                "fee": "-0.003",
            },
            # 平仓单 (sell, 应计入)
            {
                "side": "sell",
                "ts": str(now_ms + 1_000),
                "fillPx": "60779.1",
                "fillSz": "0.01",
                "realizedPnl": "-0.030",
                "fee": "-0.005",
            },
        ]
    )

    spy = MagicMock()
    pm._persistence.record_trade = spy

    await bot._record_realized_pnl_from_bills()

    spy.assert_called_once()
    kwargs = spy.call_args.kwargs
    assert kwargs["trade_type"] == "close"
    assert kwargs["side"] == "long"
    assert kwargs["price"] == pytest.approx(60779.1)
    # realized + fee = -0.030 + -0.005
    assert kwargs["pnl"] == pytest.approx(-0.035)
    assert kwargs["reason"].startswith("reconcile_bills")


@pytest.mark.asyncio
async def test_attribution_fuzzy_match_rebuilt_stop(
    tmp_path: Path,
) -> None:
    """12-02 00:28 实例: 棘轮重建止损单 (新 ID) 触发平仓, 但归因只追
    原始 ID → "未知保护单"。修复: 追踪 ID 无 filled 时模糊匹配,
    成交价与本地止损价 ±0.5% 内命中。

    2026-12-07: 旧实现用 get_algo_order_history(algo_id="") 全量扫描,
    但 OKX 该接口要求 algoId/state 必填其一且 state 无法枚举 filled 单
    (12-05~12-07 日志永远 50015)。兜底改用成交账单 (/trade/bills) 的
    平仓方向 fillPx 模糊匹配 (精确到真实成交价)。
    """
    bot = _make_bot(tmp_path)
    pm = bot.position_manager
    pm.update_position(0.01, 61017.8, "BTC/USDT:USDT", side="long")
    pm.set_stop_order("SL_OLD", 60712.7)
    pm._last_take_profit_price = 76251.87  # 私有属性, 测试直设 (无公开 setter)

    # 追踪的旧 ID 仍是 effective (交易所状态同步问题)
    bot._exchange.get_algo_order_history = AsyncMock(
        return_value=[{"info": {"state": "effective"}}]
    )
    # 重建止损单触发的平仓成交 (sell, 成交价 ≈ 本地止损价)
    now_ms = int(time.time() * 1000)
    bot._exchange.get_trade_bills = AsyncMock(
        return_value=[
            {
                "side": "sell",
                "ts": str(now_ms + 1_000),
                "fillPx": "60713.0",
                "realizedPnl": "-0.003",
                "fee": "-0.001",
            },
        ]
    )

    result = await bot._query_protection_fill_attribution("SL_OLD", None)

    assert result is not None
    attribution, fill_px = result
    assert "止损单" in attribution and "模糊匹配" in attribution
    assert fill_px == pytest.approx(60713.0)


# ==================== ⑤ postOnly 限价开仓 ====================


@pytest.mark.asyncio
async def test_open_position_uses_post_only_limit(tmp_path: Path) -> None:
    """实盘开仓默认 postOnly 限价单: 多=价×(1+spread), 成交后继续
    止损/止盈流程。12-01 05:03 实例: 市价开空滑点 +0.144%。
    """
    bot = _make_bot(tmp_path, live=True)
    bot._exchange.test_mode = False
    bot._exchange.get_order_status = AsyncMock(
        return_value=SimpleNamespace(filled_amount=0.01, status="closed")
    )
    bot._exchange.cancel_order = AsyncMock(return_value=(True, "ok"))

    result = await bot._open_position(60000.0)

    assert result is True
    call = bot._exchange.create_order.call_args
    assert call.kwargs["order_type"] == "limit"
    assert call.kwargs["post_only"] is True
    # 多单限价 = 60000 × (1 + 0.0005) = 60030
    assert call.kwargs["price"] == pytest.approx(60030.0)
    # 成交确认后仍创建止损/止盈
    bot._exchange.create_stop_loss.assert_awaited()


@pytest.mark.asyncio
async def test_open_position_post_only_unfilled_cancels_and_skips(
    tmp_path: Path,
) -> None:
    """postOnly 限价单 3s 未成交 → 撤单并跳过本轮 (不留 stale 订单)。"""
    bot = _make_bot(tmp_path, live=True)
    bot._exchange.test_mode = False
    bot._exchange.get_order_status = AsyncMock(
        return_value=SimpleNamespace(filled_amount=0.0, status="open")
    )
    bot._exchange.cancel_order = AsyncMock(return_value=(True, "ok"))

    result = await bot._open_position(60000.0)

    assert result is False
    bot._exchange.cancel_order.assert_awaited()
    bot._exchange.create_stop_loss.assert_not_awaited()


@pytest.mark.asyncio
async def test_open_position_post_only_rejected_skips(tmp_path: Path) -> None:
    """postOnly 限价单被拒 (价格已穿越点差) → 取消本轮开仓。"""
    bot = _make_bot(tmp_path, live=True)
    bot._exchange.test_mode = False
    bot._exchange.create_order = AsyncMock(return_value="")

    result = await bot._open_position(60000.0)

    assert result is False
    bot._exchange.create_stop_loss.assert_not_awaited()


# ==================== ⑥ 犹豫带放宽默认关闭 ====================


def test_relief_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADAPTIVE_BUY_RELIEF_ENABLED 默认 false (需人工确认后开启),
    翻转守卫行为不变。
    """
    monkeypatch.delenv("ADAPTIVE_BUY_RELIEF_ENABLED", raising=False)
    import importlib

    import alpha_trading_bot.config.thresholds as thresholds

    importlib.reload(thresholds)
    try:
        assert thresholds.ADAPTIVE_BUY_RELIEF_ENABLED is False
    finally:
        monkeypatch.setenv("ADAPTIVE_BUY_RELIEF_ENABLED", "false")
        importlib.reload(thresholds)


def test_relief_thresholds_sane() -> None:
    """放宽参数: 技术买入置信度下限 0.75, AI HOLD 犹豫带上限 0.65。"""
    from alpha_trading_bot.config import thresholds

    assert 0.70 <= thresholds.ADAPTIVE_BUY_RELIEF_MIN_BUY_CONFIDENCE <= 0.90
    assert (
        thresholds.ADAPTIVE_BUY_HOLD_FLIP_MAX_HOLD_CONFIDENCE
        < thresholds.ADAPTIVE_BUY_RELIEF_MAX_HOLD_CONFIDENCE
        <= 0.70
    )


def test_module_level_flag_reflects_default() -> None:
    """integrator 引用的模块级标志默认为 False (防误开)。"""
    assert ADAPTIVE_BUY_RELIEF_ENABLED is False


# ==================== P0 级回归: postOnly 部分成交与止损更新重试 ====================


@pytest.mark.asyncio
async def test_open_position_post_only_partial_fill_adjusts_amount(
    tmp_path: Path,
) -> None:
    """P0-1 修复: postOnly 部分成交并撤剩余后, 仓位和保护单必须按实际成交量记录。"""
    bot = _make_bot(tmp_path, live=True)
    bot._exchange.test_mode = False
    # 模拟初始请求 0.03 张，但仅成交 0.01 张
    bot._exchange.get_order_status = AsyncMock(
        return_value=SimpleNamespace(
            filled_amount=0.01,
            average_price=60020.0,
            status="closed",
        )
    )
    bot._exchange.cancel_order = AsyncMock(return_value=(True, "ok"))

    result = await bot._open_position(60000.0)

    assert result is True
    assert bot.position_manager.position is not None
    assert bot.position_manager.position.amount == pytest.approx(0.01)
    assert bot.position_manager.entry_price == pytest.approx(60020.0)
    sl_call = bot._exchange.create_stop_loss.call_args
    assert sl_call.kwargs["amount"] == pytest.approx(0.01)
    tp_call = bot._exchange.create_take_profit.call_args
    assert tp_call.kwargs["amount"] == pytest.approx(0.01)


@pytest.mark.asyncio
async def test_stop_loss_manager_update_retries_and_falls_back(
    tmp_path: Path,
) -> None:
    """P0-2 修复: 止损更新重试耗尽时，尝试用安全距离兜底挂单，避免变裸仓。"""
    from alpha_trading_bot.core.stop_loss_manager import StopLossManager

    config = _make_config(live=True)
    pm = PositionManager(config, data_dir=tmp_path)
    pm.update_position(0.02, 60000.0, "BTC/USDT:USDT", side="long")
    pm.set_stop_order("SL-OLD", 59500.0)

    exchange = MagicMock()
    exchange.get_algo_orders = AsyncMock(return_value=[])
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.cancel_algo_order = AsyncMock(return_value=(True, "ok"))

    # 前 3 次请求（0, 1, 2）模拟因触发价异常失败，第 4 次（兜底挂单）成功
    attempts = 0

    async def _mock_create_sl(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise RuntimeError("SL trigger price must be less than the last price")
        return "SL-FALLBACK"

    exchange.create_stop_loss = AsyncMock(side_effect=_mock_create_sl)

    sl_mgr = StopLossManager(exchange, config, pm)
    await sl_mgr.update_stop_loss(61000.0)

    assert pm.stop_order_id == "SL-FALLBACK"
    assert attempts == 4
