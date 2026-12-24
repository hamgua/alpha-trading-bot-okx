"""AQ-015 B2 ③ 开仓互斥 [N] 覆盖 (AQ-009#4 单一开仓权 · 进程内口径)。

总控裁决口径: 进程内异步锁 + 启动对账兜底。
- bot.py 开仓路径 (主通道 + 超卖抄底/高潮做空/趋势跟踪独立通道) 全部经
  _open_position 收口: 进程内 asyncio.Lock, 同一时刻仅一笔开仓在途;
  锁内二次确认本地无仓 (并发第二笔拒绝)。
- 重启后首轮开仓前先做持仓对账 (_confirm_exchange_flat): 确认交易所
  无仓才允许开 (STARTUP_SYNC_ONLY 语义之上的兜底); 交易所有仓 →
  同步本地并拒绝开仓。

新增用例 (任务书 ③):
- N-1: 并发两次开仓尝试仅产生一笔 create_order (FakeExchange 写日志断言)。
- N-2: 启动有仓时对账先于开仓 (拒绝开仓 + 本地同步, 零开仓单);
  对照: 交易所无仓时对账放行, 开仓正常。

全部跑在 tests/harness 装置上: 真实 TradingBot + FakeExchange +
FakeClock, 不触网、不读 .env。
"""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any, List

import pytest

from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.core.stop_loss_manager import StopLossManager

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScriptedAIClient, build_harness_config
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"


def _market(phases: List[tuple]) -> SyntheticMarket:
    return SyntheticMarket(
        phases=phases, base_price=60000.0, bar_pct=0.003, base_time=BASE_TIME
    )


def _assemble_bot(config: Any, exchange: FakeExchange, state_dir: Path) -> TradingBot:
    """按 runner 同款装配真实 TradingBot (跳过 initialize 的真实交易所装配)。"""
    bot = TradingBot(config)
    bot.position_manager = PositionManager(config, data_dir=state_dir)
    bot._exchange = exchange
    bot._ai_client = ScriptedAIClient()
    bot._stop_loss_manager = StopLossManager(
        exchange, config, bot.position_manager
    )
    bot._initialized = True
    return bot


# ======================================================================
# N-1 并发两次开仓尝试仅产生一笔 create_order
# ======================================================================


@pytest.mark.asyncio
async def test_n1_concurrent_open_attempts_single_create_order(
    tmp_path: Path,
) -> None:
    """N-1: 并发两次开仓 → 锁互斥, 仅一笔开仓在途, 恰一笔 create_order。"""
    market = _market([("up", 130)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    bot = _assemble_bot(build_harness_config(), exchange, tmp_path / "state")

    # 包装 create_order: 记录实现层并发度并在create_order内部让出控制权
    # (若互斥失效, 第二笔开仓会并发进入 → max_active > 1 / 两笔开仓单)
    original_create_order = exchange.create_order
    state = {"active": 0, "max_active": 0}

    async def tracking_create_order(*args: Any, **kwargs: Any) -> Any:
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        try:
            await asyncio.sleep(0)  # 让出控制权: 无互斥时第二笔将并发进入
            return await original_create_order(*args, **kwargs)
        finally:
            state["active"] -= 1

    exchange.create_order = tracking_create_order  # type: ignore[method-assign]

    results = await asyncio.gather(
        bot._open_position(60000.0),
        bot._open_position(60000.0),
    )

    # 恰一笔开仓成功, 第二笔被互斥拒绝
    assert sorted(bool(r) for r in results) == [False, True], (
        "并发两次开仓尝试应恰一笔成功 (AQ-015 ③ 开仓互斥)"
    )
    # FakeExchange 写日志断言: 恰一笔开仓单
    assert len(exchange.writes_for("create_order")) == 1, (
        "并发开仓仅允许一笔 create_order (实际 "
        f"{len(exchange.writes_for('create_order'))} 笔)"
    )
    # 实现层并发度: 同一时刻至多一笔开仓在途
    assert state["max_active"] == 1, "同一时刻仅一笔开仓在途 (开仓互斥)"
    # 本地恰一笔持仓
    assert bot.position_manager.has_position()


# ======================================================================
# N-2 启动有仓时对账先于开仓 (重启兜底)
# ======================================================================


@pytest.mark.asyncio
async def test_n2_startup_reconcile_before_first_open_with_position(
    tmp_path: Path,
) -> None:
    """N-2: 重启后交易所仍有仓 → 启动对账先于开仓, 拒绝开仓并同步本地。"""
    config = build_harness_config()
    market = _market([("up", 130)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    # 第一段: 正常开仓 (仓位+保护单落在交易所侧)
    bot1 = _assemble_bot(config, exchange, tmp_path / "state_1")
    assert await bot1._open_position(60000.0) is True
    assert exchange.position_snapshot["side"] == "long"
    writes_after_open = len(exchange.writes_for("create_order"))
    assert writes_after_open == 1

    # 第二段: 模拟重启 —— 新 bot + 空状态目录 (本地无仓), 同一交易所
    # (仓位仍在交易所侧)。首轮开仓前必须先对账: 发现交易所有仓 →
    # 同步本地并拒绝开仓, 不得产生第二笔开仓单。
    bot2 = _assemble_bot(config, exchange, tmp_path / "state_2")
    assert not bot2.position_manager.has_position(), "重启后本地状态为空"

    opened = await bot2._open_position(60000.0)

    assert opened is False, "启动对账发现交易所有仓 → 必须拒绝开仓"
    assert bot2.position_manager.has_position(), (
        "启动对账应把交易所持仓同步到本地 (对账先于开仓)"
    )
    assert len(exchange.writes_for("create_order")) == writes_after_open, (
        "对账拒绝后不得产生第二笔开仓单"
    )

    # 对照: 交易所无仓的新实例 → 对账确认无仓 → 放行开仓
    market_flat = _market([("up", 130)])
    exchange_flat = FakeExchange(market_flat, symbol=SYMBOL, balance=1000.0)
    bot3 = _assemble_bot(config, exchange_flat, tmp_path / "state_3")
    assert await bot3._open_position(60000.0) is True, (
        "交易所确认无仓 → 启动对账放行, 开仓正常"
    )
    assert len(exchange_flat.writes_for("create_order")) == 1
