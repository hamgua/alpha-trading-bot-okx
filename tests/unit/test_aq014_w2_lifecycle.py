"""AQ-014 W2 资金安全阻断包 · 运行生命周期场景 (L1 / L3)。

判定基准引用归档材料, 不重复推导:
- 场景矩阵: AQ-014 第一阶段矩阵设计 (msg_f1d367297efd) L1/L3 行
  · L1 带仓重启 [R/N]: 启动对账恢复仓位+保护单核验; STARTUP_SYNC_ONLY
    首周期只同步 (standard; adaptive 无此机制——分叉记录)。
  · L3 SIGTERM/断电式退出 [E+AQ-010#5]: bot_last_exit 记录 (已知缺陷:
    仅 atexit, SIGTERM 不写) + 重启后状态一致。
- AQ-010 发现5 (技术负责人报告 msg_2c5025553e35 原文): '无 SIGTERM 处理：
  main.py:180-215 注释称"退出时 (atexit/SIGTERM) 写 data/bot_last_exit.json"，
  实际只注册 atexit；docker stop 走 SIGTERM→10 秒→SIGKILL，Python 不会执行
  atexit，下次启动把正常停止误判为"被 kill/无记录"。'

L3 的 [E] 部分 strict xfail 登记 (不发绿灯、不修生产代码); "重启后状态
一致" 部分为 [N] 应通过。全部跑在 tests/harness 装置上, 不触网、不读 .env。
"""

from pathlib import Path
from typing import Any, List

import pytest

from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.core.stop_loss_manager import StopLossManager

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScenarioRunner, ScriptedAIClient, build_harness_config
from tests.harness.synthetic_market import SyntheticMarket
from datetime import datetime

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _market(phases: List[tuple], **kwargs) -> SyntheticMarket:
    kwargs.setdefault("bar_pct", 0.003)
    return SyntheticMarket(
        phases=phases, base_price=60000.0, base_time=BASE_TIME, **kwargs
    )


def _far_tp_config(**trading_overrides: Any):
    from dataclasses import replace

    config = build_harness_config(**trading_overrides)
    config.stop_loss = replace(config.stop_loss, take_profit_rr_multiple=100.0)
    return config


def _assemble_bot(
    config, exchange: FakeExchange, state_dir: Path, ai: Any = None
) -> TradingBot:
    bot = TradingBot(config)
    bot.position_manager = PositionManager(config, data_dir=state_dir)
    bot._exchange = exchange
    bot._ai_client = ai or ScriptedAIClient()
    bot._stop_loss_manager = StopLossManager(exchange, config, bot.position_manager)
    bot._initialized = True
    return bot


def _open_stop_ids(exchange: FakeExchange) -> List[str]:
    return [o.id for o in exchange.orders_of_kind("stop_loss") if o.state == "open"]


# ======================================================================
# L1 带仓重启: 启动对账恢复仓位+保护单核验 + STARTUP_SYNC_ONLY 首周期只同步
# ======================================================================


@pytest.mark.asyncio
async def test_l1_restart_with_position_restores_and_verifies_protection(
    tmp_path: Path,
) -> None:
    """L1 [R/N]: 带仓重启 → 状态恢复仓位 + 启动对账核验保护单 (不重建)。"""
    state_dir = tmp_path / "state"
    config = _far_tp_config()

    # 第一次运行: 开仓 (仓位+保护单落盘到 state_dir 与交易所)
    market = _market([("up", 130)])
    runner1 = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=config,
        state_dir=state_dir,
    )
    result1 = await runner1.run(1)
    ex = result1.exchange
    assert result1.cycles[0].action == "open_long"
    sl_ids = _open_stop_ids(ex)
    assert sl_ids, "开仓后应有存活止损单"
    writes_before = len(ex.writes_for("create_stop_loss"))

    # 模拟重启: 新 bot 读同一状态目录 + 同一交易所 (仓位仍在交易所侧)
    bot2 = _assemble_bot(config, ex, state_dir)
    assert bot2.position_manager.has_position(), (
        "带仓重启: PositionManager 应从持久化状态恢复仓位"
    )

    # 启动对账: 核验保护单 (同步交易所存活止损, 不重建不撤单)
    await bot2._check_stop_order_recovery()
    assert bot2.position_manager.has_position()
    assert bot2.position_manager.stop_order_id == sl_ids[0], (
        "启动对账应同步交易所存活止损单, 而非重建"
    )
    assert len(ex.writes_for("create_stop_loss")) == writes_before, (
        "带仓重启对账不得重建保护单"
    )


@pytest.mark.asyncio
async def test_l1_startup_sync_only_first_cycle_no_trade() -> None:
    """L1 [N]: STARTUP_SYNC_ONLY=true → 首周期只同步不交易, 次周期才交易。

    分叉记录 (矩阵 L1): 该机制为 standard 独有, adaptive 无 (不在本单范围)。
    """
    market = _market([("up", 126), ("up", 4)])
    config = _far_tp_config(startup_sync_only=True)
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}] * 2,
        config=config,
    )
    result = await runner.run(2)

    assert result.cycle_errors() == []
    # 首周期只同步: 无开仓动作、零写 (含保护单/订单)
    assert result.cycles[0].action not in ("open_long", "open_short"), (
        "STARTUP_SYNC_ONLY 首周期不得交易"
    )
    assert result.cycles[0].writes_count == 0, "首周期只同步, 不应产生任何写"
    # 次周期恢复正常交易
    assert result.cycles[1].action == "open_long", "次周期应恢复交易"


# ======================================================================
# L3 SIGTERM/断电式退出 [E+AQ-010#5 → strict xfail] + 重启后状态一致 [N]
# ======================================================================


@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-010 发现5 (技术负责人报告 msg_2c5025553e35 原文): '无 SIGTERM "
        "处理：main.py:180-215 注释称\"退出时 (atexit/SIGTERM) 写 "
        "data/bot_last_exit.json\"，实际只注册 atexit；docker stop 走 "
        "SIGTERM→10 秒→SIGKILL，Python 不会执行 atexit，下次启动把正常停止"
        "误判为\"被 kill/无记录\"'。现状: main.py 仅 atexit.register → 断言"
        "失败。缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
def test_l3_sigterm_must_write_exit_record() -> None:
    """L3 [E]: SIGTERM 退出必须写 bot_last_exit 记录 (不得仅靠 atexit)。"""
    main_src = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
    # 退出记录块存在 (atexit) —— 这是基线事实
    assert "bot_last_exit" in main_src
    # 缺陷反例 (AQ-010 发现5): 注释称 atexit/SIGTERM 都写, 实际只注册 atexit。
    # 期望: 存在 SIGTERM (或其他终止信号) 处理器注册, 使 docker stop 等
    # 非 atexit 路径也能落退出记录。现状: 仅 atexit.register → 断言失败。
    assert (
        "signal.signal" in main_src or "add_signal_handler" in main_src
    ), (
        "AQ-010 发现5: main.py 仅注册 atexit, SIGTERM (docker stop 主路径) "
        "不写 bot_last_exit → 退出记录缺失/误判 (缺陷暴露, 不发绿灯)"
    )


@pytest.mark.asyncio
async def test_l3_state_consistent_after_restart(tmp_path: Path) -> None:
    """L3 [N]: 退出后状态文件一致 —— 新实例可完整恢复仓位+保护单 ID。"""
    state_dir = tmp_path / "state"
    config = _far_tp_config()
    market = _market([("up", 130)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=config,
        state_dir=state_dir,
    )
    result = await runner.run(1)
    ex = result.exchange
    sl_ids = _open_stop_ids(ex)
    assert sl_ids

    # 模拟"重启后"读盘: 状态文件应完整且可被新 PositionManager 恢复
    state_file = result.state_file()
    assert state_file.get("position"), "状态文件应含持仓记录"
    pm2 = PositionManager(config, data_dir=state_dir)
    assert pm2.has_position(), "重启后应恢复仓位"
    assert pm2.stop_order_id == sl_ids[0], "重启后应恢复保护单 ID (状态一致)"
    assert pm2.position is not None
    assert pm2.position.side == "long"
    assert pm2.position.amount > 0