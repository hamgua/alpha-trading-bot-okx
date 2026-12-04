"""P0/P1 修复回归测试：订单执行安全、孤儿单清理、周期超时软等待、
ML 任务调度、SignalCache 分桶与容量上限。"""

import asyncio
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from alpha_trading_bot.config.models import (
    Config,
    ExchangeConfig,
    StopLossConfig,
    TradingConfig,
)

UTC = timezone.utc


def _live_config() -> Config:
    return Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(
            test_mode=False,
            real_trading_confirmed=True,
            runtime_environment="prod",
            allow_short_selling=True,
            decision_journal_enabled=False,
        ),
        stop_loss=StopLossConfig(),
    )


class _FakeExchange:
    """记录调用顺序的假交易所。"""

    symbol = "BTC/USDT:USDT"

    def __init__(self) -> None:
        self.calls: List[Tuple[str, Any]] = []
        self.create_order_result: Any = "ORD-1"
        self.create_stop_result: Any = "STOP-NEW"
        self.algo_orders: List[Dict[str, Any]] = []
        self.cancel_result: Tuple[bool, str] = (True, "")
        self.position_result: Optional[Dict[str, Any]] = None

    async def create_order(self, **kwargs: Any) -> Any:
        self.calls.append(("create_order", kwargs.get("side")))
        return self.create_order_result

    async def cancel_algo_order(self, algo_id: str, symbol: str) -> Tuple[bool, str]:
        self.calls.append(("cancel_algo", algo_id))
        return self.cancel_result

    async def create_stop_loss(self, **kwargs: Any) -> Any:
        self.calls.append(("create_stop", kwargs.get("stop_price")))
        return self.create_stop_result

    async def get_algo_orders(self, symbol: str) -> List[Dict[str, Any]]:
        return list(self.algo_orders)

    async def get_position(self) -> Optional[Dict[str, Any]]:
        return self.position_result


def _make_bot(tmp_path, monkeypatch) -> Any:
    """构造 TradingBot（状态目录指向 tmp_path, 不碰真实状态文件）。"""
    from alpha_trading_bot.core.bot import TradingBot

    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path))
    bot = TradingBot(_live_config())
    return bot


def _open_long_with_protection(bot: Any) -> None:
    bot.position_manager.update_position(
        0.01, 100.0, "BTC/USDT:USDT", side="long", origin="ai"
    )
    bot.position_manager.set_stop_order("STOP-1", 99.0)
    bot.position_manager.set_take_profit_order("TP-1", 105.0)


# ---------------------------------------------------------------------------
# P0: 平仓顺序 —— 先撤保护单, 再下平仓单
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close_position_cancels_protection_before_market_close(
    tmp_path, monkeypatch
) -> None:
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    bot._exchange = ex
    _open_long_with_protection(bot)

    await bot._close_position(100.0)

    kinds = [c[0] for c in ex.calls]
    assert kinds == ["cancel_algo", "cancel_algo", "create_order"], (
        "P0 修复要求: 止损/止盈撤单必须先于平仓市价单"
    )
    assert not bot.position_manager.has_position()


@pytest.mark.asyncio
async def test_close_position_treats_already_gone_as_cancelled(
    tmp_path, monkeypatch
) -> None:
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    ex.cancel_result = (False, "already_gone")
    bot._exchange = ex
    _open_long_with_protection(bot)

    await bot._close_position(100.0)

    kinds = [c[0] for c in ex.calls]
    assert kinds == ["cancel_algo", "cancel_algo", "create_order"]
    assert not bot.position_manager.has_position()


@pytest.mark.asyncio
async def test_close_position_retries_failed_cancel_after_close(
    tmp_path, monkeypatch
) -> None:
    """平仓前撤单失败 → 平仓成功后补撤一次。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    bot._exchange = ex

    cancel_attempts = {"n": 0}

    async def flaky_cancel(algo_id: str, symbol: str) -> Tuple[bool, str]:
        ex.calls.append(("cancel_algo", algo_id))
        cancel_attempts["n"] += 1
        if cancel_attempts["n"] <= 1:
            return False, "error"
        return True, ""

    ex.cancel_algo_order = flaky_cancel  # type: ignore[method-assign]
    _open_long_with_protection(bot)

    await bot._close_position(100.0)

    cancel_ids = [c[1] for c in ex.calls if c[0] == "cancel_algo"]
    assert "STOP-1" in cancel_ids
    assert cancel_ids.count("STOP-1") == 2, "撤单失败的止损单应在平仓后补撤"


@pytest.mark.asyncio
async def test_failed_close_restores_stop_protection(
    tmp_path, monkeypatch
) -> None:
    """平仓单创建失败 → 保留本地持仓并重建止损保护。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    ex.create_order_result = ""
    bot._exchange = ex
    _open_long_with_protection(bot)

    await bot._close_position(100.0)

    kinds = [c[0] for c in ex.calls]
    assert kinds == ["cancel_algo", "cancel_algo", "create_order", "create_stop"]
    assert bot.position_manager.has_position(), "平仓失败时必须保留本地持仓"


# ---------------------------------------------------------------------------
# P0: 孤儿算法单清理
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_orphan_algo_orders_cancelled_when_flat(
    tmp_path, monkeypatch
) -> None:
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    ex.algo_orders = [
        {"info": {"algoId": "A1"}},
        {"info": {"algoId": "A2"}},
        {"info": {}},  # 无 algoId → 跳过
    ]
    bot._exchange = ex

    await bot._check_stop_order_recovery()

    cancelled = [c[1] for c in ex.calls if c[0] == "cancel_algo"]
    assert cancelled == ["A1", "A2"]


def test_cleanup_orphan_algo_orders_unit(tmp_path) -> None:
    """PositionRecoveryManager.cleanup_orphan_algo_orders 单元测试。"""
    import asyncio as _asyncio

    from alpha_trading_bot.core.position_recovery import PositionRecoveryManager

    ex = _FakeExchange()
    ex.algo_orders = [{"info": {"algoId": "X1"}}]
    pm = SimpleNamespace()
    manager = PositionRecoveryManager(ex, pm)
    cancelled = _asyncio.run(manager.cleanup_orphan_algo_orders())
    assert cancelled == 1


# ---------------------------------------------------------------------------
# P1: 周期超时软等待（在途交易不硬取消）
# ---------------------------------------------------------------------------


class _NoopScheduler:
    async def wait_for_next_cycle(self, first_run: bool = False) -> None:
        return None


@pytest.mark.asyncio
async def test_cycle_timeout_soft_waits_for_inflight_trade(
    tmp_path, monkeypatch
) -> None:
    bot = _make_bot(tmp_path, monkeypatch)
    bot.scheduler = _NoopScheduler()
    bot.TRADING_CYCLE_TIMEOUT = 0.05
    bot.TRADE_EXECUTION_GRACE_SECONDS = 2.0

    finished = {"value": False}

    async def slow_cycle() -> None:
        bot._trade_execution_in_progress = True
        try:
            await asyncio.sleep(0.3)
        finally:
            bot._trade_execution_in_progress = False
        finished["value"] = True

    bot._execute_trading_cycle = slow_cycle  # type: ignore[method-assign]

    await bot._trading_cycle(first_run=True)

    assert finished["value"], "在途交易期间超时必须软等待, 不得硬取消"


@pytest.mark.asyncio
async def test_cycle_timeout_hard_cancels_when_idle(
    tmp_path, monkeypatch
) -> None:
    bot = _make_bot(tmp_path, monkeypatch)
    bot.scheduler = _NoopScheduler()
    bot.TRADING_CYCLE_TIMEOUT = 0.05
    bot.TRADE_EXECUTION_GRACE_SECONDS = 2.0

    cancelled = {"value": False}

    async def idle_cycle() -> None:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled["value"] = True
            raise

    bot._execute_trading_cycle = idle_cycle  # type: ignore[method-assign]

    await bot._trading_cycle(first_run=True)

    assert cancelled["value"], "无在途交易时超时应硬取消"


@pytest.mark.asyncio
async def test_open_close_wrappers_reset_inflight_flag(
    tmp_path, monkeypatch
) -> None:
    """开/平仓包装器结束后必须复位在途标记（含异常路径）。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    bot._exchange = ex

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    bot._open_position_impl = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await bot._open_position(100.0)
    assert bot._trade_execution_in_progress is False

    bot._close_position_impl = boom  # type: ignore[method-assign]
    ex.position_result = None
    with pytest.raises(RuntimeError):
        await bot._close_position(100.0)
    assert bot._trade_execution_in_progress is False


# ---------------------------------------------------------------------------
# P1: ML 后台任务调度
# ---------------------------------------------------------------------------


def _make_ml_task() -> Any:
    from alpha_trading_bot.core.ml_optimization_task import MLOptimizationTask

    return MLOptimizationTask(
        bot_ref=SimpleNamespace(_running=True),
        performance_tracker=None,
        backtest_learner=None,
        simple_learning=None,
        weight_optimizer=None,
    )


def test_ml_next_run_targets_exact_hours() -> None:
    task = _make_ml_task()
    # 3:00 → 下次 6:00 (3 小时)
    assert task._next_run_delay_seconds(datetime(2026, 1, 1, 3, 0, tzinfo=UTC)) == (
        3 * 3600
    )
    # 23:00 → 下次次日 0:00 (1 小时)
    assert task._next_run_delay_seconds(datetime(2026, 1, 1, 23, 0, tzinfo=UTC)) == (
        3600
    )
    # 恰好 6:00 → 下次 12:00 (不含当前时刻)
    assert task._next_run_delay_seconds(datetime(2026, 1, 1, 6, 0, tzinfo=UTC)) == (
        6 * 3600
    )
    # 6:00:01 → 下次 12:00:00
    assert task._next_run_delay_seconds(
        datetime(2026, 1, 1, 6, 0, 1, tzinfo=UTC)
    ) == 5 * 3600 + 3599


@pytest.mark.asyncio
async def test_ml_sleep_interruptible_by_stop_signal() -> None:
    task = _make_ml_task()
    task.WAKE_POLL_SECONDS = 0.01
    ref = task._bot_ref

    async def flip() -> None:
        await asyncio.sleep(0.03)
        ref._running = False

    result = await asyncio.wait_for(
        asyncio.gather(task._sleep_until_next_run(10.0), flip()), timeout=5
    )
    assert result[0] is False, "停止信号必须打断等待"


# ---------------------------------------------------------------------------
# P1: SignalCache 分桶与容量上限
# ---------------------------------------------------------------------------


def test_bucket_price() -> None:
    from alpha_trading_bot.ai.client import _bucket_price

    assert _bucket_price(60685.5) == 60700.0
    assert _bucket_price(60700.2) == 60700.0
    assert _bucket_price(60000.0) != _bucket_price(60700.0)
    assert _bucket_price(0) == 0.0
    assert _bucket_price(-1) == 0.0
    assert _bucket_price("abc") == 0.0
    assert _bucket_price(None) == 0.0
    assert _bucket_price(float("nan")) == 0.0


def test_signal_cache_hits_across_nearby_prices() -> None:
    from alpha_trading_bot.ai.client import SignalCache

    cache = SignalCache()

    def md(price: float) -> Dict[str, Any]:
        return {
            "price": price,
            "technical": {
                "rsi": 50,
                "trend_direction": "up",
                "trend_strength": 0.5,
                "price_position": 0.5,
                "macd_hist": 0.1,
            },
        }

    cache.set(md(60685.5), "BUY", 0.7)
    assert cache.get(md(60700.2)) == "BUY"
    assert cache.get(md(55000.0)) is None


def test_signal_cache_bounded() -> None:
    from alpha_trading_bot.ai.client import SignalCache

    cache = SignalCache()
    for i in range(400):
        cache.set(
            {
                "price": 60000.0,
                "technical": {"rsi": 10 + i * 0.1},
            },
            "BUY",
            0.6,
        )
    assert len(cache._cache) <= SignalCache.MAX_ENTRIES


# ---------------------------------------------------------------------------
# P0-2: SustainedDeclineDetector 冒烟（死赋值修复后无类型错误路径）
# ---------------------------------------------------------------------------


def test_sustained_decline_detector_smoke() -> None:
    from alpha_trading_bot.ai.sustained_decline_detector import (
        SustainedDeclineDetector,
    )

    detector = SustainedDeclineDetector()
    result = detector.detect(
        {
            "price": 98.0,
            "change_percent": -1.5,
            "hourly_changes": [-0.5, -0.4, -0.3],
        }
    )
    assert result is not None
