"""AQ-014 W5 生命周期包 · L2 持久化损坏 / L4 adaptive 周期调度 / L6 在途软等待。

判定基准引用归档材料, 不重复推导:
- 场景矩阵: AQ-014 第一阶段矩阵设计 (msg_f1d367297efd)
  · L2 持久化损坏: '备份目录可回退；损坏不崩溃、不误判无仓' [A|S|E2|N]
  · L4 adaptive 周期调度: 'AQ-010 发现1：等待在超时内→非首轮确定性不执行
    ([E] xfail 登记，修复翻 PASS)' [A|A|E2|E+AQ-010#1]
  · L6 周期超时在途交易: '软等待不硬取消 (bot.py:396/adaptive:385 已有)；
    宽限期后任务留后台的告警可观测' [A|S/B|E2|R/N]
- AQ-010 H-1/发现1 (技术负责人报告 msg_2c5025553e35 原文): 'adaptive 模式
  把调度等待包进 300 秒周期超时，默认 15 分钟周期下首轮之后交易主体基本
  不可达 … _adaptive_trading_cycle 第一步就是 wait_for_next_cycle
  (adaptive_bot.py:421)，整个任务被 TRADING_CYCLE_TIMEOUT=300s 包裹 …
  15 分钟周期等待最长约 900s>300s：多数周期会在等待阶段被超时取消并打
  ERROR"周期超时"'。建议: 'adaptive 等待移出超时包装，与 standard 对齐'。
- AQ-010 M-3 (交易工程结论原文): 'DrawdownGuard 基准文件损坏时以干净状态
  启动 (drawdown_guard.py:213-220，fail-open 丢闩)'。

L2 按任务书口径: 按现状断言 (fail-open) 并标注风险方向, 矩阵标 [N] 非 [E]。
L4 为 [E] strict xfail (仅登记不阻断, 不修生产代码)。
L6 为 [R/N] 正反例, 应通过。时间常量压缩说明见各 docstring: 被测分支
(软等待/硬取消/超时包装结构) 全部为生产代码, 仅时间常量按生产比例压缩。
"""

import asyncio
import logging
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import pytest

from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.drawdown_guard import DrawdownGuard
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.core.stop_loss_manager import StopLossManager

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScenarioRunner, ScriptedAIClient, build_harness_config
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"


def _market(phases: List[tuple], **kwargs) -> SyntheticMarket:
    kwargs.setdefault("bar_pct", 0.003)
    return SyntheticMarket(
        phases=phases, base_price=60000.0, base_time=BASE_TIME, **kwargs
    )


def _far_tp_config(**trading_overrides: Any):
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


# ======================================================================
# L2 持久化损坏: 按现状断言 (fail-open) + 风险方向标注 [N]
# ======================================================================


@pytest.mark.asyncio
async def test_l2_corrupt_trading_state_fails_open_to_empty(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """L2 [N] 现状登记: trading_state.json 损坏 → 不崩溃、空状态 (误判无仓)。

    风险方向标注 (矩阵基准: '损坏不崩溃、不误判无仓'; 现状违反后半句):
    损坏文件被静默降级为空状态 → 若交易所侧仍有仓位, bot 将误判无仓,
    可能重复开仓/遗留孤儿保护单 (fail-open 向"无仓"方向)。load_state
    亦不回退备份目录 (备份仅在平仓路径创建)。本项按现状断言, 不判缺陷
    (矩阵 L2 标 [N]); 修复方向 = 损坏时回退备份或进入待核实态。
    """
    state_dir = tmp_path / "state"
    config = _far_tp_config()

    # 前置: 正常开仓, 状态文件落盘 (含持仓)
    market = _market([("up", 130)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=config,
        state_dir=state_dir,
    )
    result = await runner.run(1)
    assert result.cycles[0].action == "open_long"
    state_file = state_dir / "trading_state.json"
    assert state_file.exists()

    # 损坏: 半写截断 JSON (模拟写入中途崩溃)
    good = state_file.read_text(encoding="utf-8")
    state_file.write_text(good[: len(good) // 2], encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="alpha_trading_bot"):
        pm = PositionManager(config, data_dir=state_dir)
    # 现状断言: 不崩溃 (构造成功), 空状态 (误判无仓)
    assert not pm.has_position(), (
        "现状登记: 损坏状态文件被静默降级为空状态 (误判无仓) —— 风险方向: "
        "交易所侧仍有仓位时可能重复开仓/孤儿保护单 (矩阵基准'不误判无仓'未实现)"
    )
    assert any("加载状态失败" in r.message for r in caplog.records), (
        "损坏应有可观测告警 (现状: '[持久化] 加载状态失败 … 使用空状态')"
    )

    # 垃圾内容变体: 同样不崩溃
    state_file.write_text("{not valid json at all", encoding="utf-8")
    pm2 = PositionManager(config, data_dir=state_dir)
    assert not pm2.has_position()


@pytest.mark.asyncio
async def test_l2_corrupt_drawdown_baseline_fail_open_loses_latch(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """L2 [N] 现状登记: drawdown_baseline.json 损坏 → fail-open 丢闩。

    风险方向标注 (AQ-010 M-3 原文: '基准文件损坏时以干净状态启动 …
    fail-open 丢闩'): 回撤停机闩丢失 → 重启后即使本应禁止新开仓 (30%
    回撤停机中) 也恢复放行 (fail-open 向"允许交易"方向)。按现状断言,
    不判缺陷; 修复方向 = 损坏时保守停机或回退备份。
    """
    data_dir = tmp_path / "dd"
    guard = DrawdownGuard(threshold=0.30, data_dir=data_dir)
    guard.check(1000.0)
    status = guard.check(600.0)
    assert status.halted, "前置: 回撤 40% 应触发停机闩"
    baseline = data_dir / "drawdown_baseline.json"
    assert baseline.exists()

    # 损坏: 半写截断
    good = baseline.read_text(encoding="utf-8")
    baseline.write_text(good[: len(good) // 2], encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="alpha_trading_bot"):
        guard2 = DrawdownGuard(threshold=0.30, data_dir=data_dir)
    snapshot = guard2.snapshot()
    # 现状断言: 不崩溃, 闩丢失 (fail-open 干净状态)
    assert not snapshot.halted, (
        "现状登记: 损坏基准 → fail-open 丢闩 (AQ-010 M-3) —— 风险方向: "
        "停机中重启后恢复放行新开仓 (矩阵基准'不误判'口径未实现)"
    )
    assert any("基准文件读取失败" in r.message for r in caplog.records), (
        "损坏应有可观测告警 (现状: '[风控总闸] 基准文件读取失败，以干净高水位启动')"
    )

    # 垃圾内容变体: 同样丢闩不崩溃
    baseline.write_text("{{{garbage", encoding="utf-8")
    guard3 = DrawdownGuard(threshold=0.30, data_dir=data_dir)
    assert not guard3.snapshot().halted


# ======================================================================
# L4 adaptive 周期调度 [E+AQ-010 H-1 → strict xfail, 仅登记不阻断]
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-010 H-1/发现1 (技术负责人报告 msg_2c5025553e35 原文): 'adaptive "
        "模式把调度等待包进 300 秒周期超时，默认 15 分钟周期下首轮之后交易"
        "主体基本不可达 … _adaptive_trading_cycle 第一步就是 wait_for_next_"
        "cycle (adaptive_bot.py:421)，整个任务被 TRADING_CYCLE_TIMEOUT=300s "
        "包裹 … 15 分钟周期等待最长约 900s>300s：多数周期会在等待阶段被超时"
        "取消并打 ERROR\"周期超时\"'。建议: 'adaptive 等待移出超时包装，与 "
        "standard 对齐 (H-1)'。期望: 调度等待不计入周期超时, 等待超限时周期"
        "主体仍执行。现状: 等待阶段即被取消, 周期主体不可达。缺陷暴露, 仅"
        "登记不阻断、不修生产代码。"
    ),
)
async def test_l4_scheduling_wait_must_not_count_toward_cycle_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """L4 [E]: 15 分钟周期等待 (>300s 口径) 不得被周期超时误取消。

    装置等效驱动 (任务书口径: 不绕过断言): AdaptiveTradingBot 真实装配 +
    生产 TradingScheduler/calculate_cycle_timing 计算等待。等待时长无需
    压缩: AQ-013D 后 min_wait=max(30, cycle*60)=900s, 非首轮等待恒 ≥900s
    (> 生产 300s 超时, 即 W2 任务书 '013D 后等待恒≥900s 使该缺陷更尖锐');
    仅超时常量压缩 300s→0.1s (保持 等待>超时 的生产关系), 任务在等待
    阶段即被取消, 不会真实等待 900s。时钟固定于边界前 0.3s 保证调度
    日志确定性。修复方向 (H-1): 等待移出超时包装, 与 standard 对齐。
    """
    monkeypatch.chdir(tmp_path)  # 隔离组件相对路径
    from alpha_trading_bot.core import trading_scheduler as ts_module
    from alpha_trading_bot.core.adaptive_bot import AdaptiveTradingBot

    # 固定时钟: 00:14:59.7 → 距 00:15:00 边界 0.3s (生产 calculate_cycle_timing)
    fixed_now = datetime(2026, 1, 1, 0, 14, 59, 700000)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return fixed_now

        @classmethod
        def utcnow(cls):  # type: ignore[override]
            return fixed_now

    monkeypatch.setattr(ts_module, "datetime", _FixedDatetime)

    config = build_harness_config(cycle_minutes=15, random_offset_range=0)
    bot = AdaptiveTradingBot(config)
    market = _market([("up", 130)])
    bot._exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    bot._ai_client = ScriptedAIClient([{"signal": "HOLD", "confidence": 0.5}])

    # 压缩周期超时: 生产 300s → 0.1s (等待恒 ≥900s ≫ 生产 300s,
    # 压缩后仍 等待>超时; 任务在等待阶段被取消, 不会真实等 900s)
    monkeypatch.setattr(AdaptiveTradingBot, "TRADING_CYCLE_TIMEOUT", 0.1)

    caplog.set_level(logging.INFO, logger="alpha_trading_bot")
    await bot._run_cycle_with_timeout(first_run=False)

    # 期望 (H-1 修复方向: 等待移出超时包装, 与 standard bot.py:373 对齐):
    # 调度等待 (生产恒 ≥900s) 超过周期超时 (300s) 时, 周期主体仍须开始执行
    assert "开始新的自适应交易周期" in caplog.text, (
        "调度等待 (生产恒 ≥900s, AQ-013D 下限) 超过周期超时 (300s) 时, "
        "周期主体在等待阶段被误取消 —— AQ-010 H-1: 交易主体基本不可达"
    )


# ======================================================================
# L6 周期超时在途软等待: 正例 (在途→软等待) / 反例 (无在途→硬取消) / 宽限告警
# ======================================================================


@pytest.mark.asyncio
async def test_l6_inflight_trade_soft_wait_no_hard_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """L6 正例 [R]: 交易在途时周期超时 → 软等待完成, 不硬取消 (无裸仓)。"""
    # 时间常量压缩 (被测分支为生产代码): 超时 0.3s, 宽限 5s
    monkeypatch.setattr(TradingBot, "TRADING_CYCLE_TIMEOUT", 0.3)
    monkeypatch.setattr(TradingBot, "TRADE_EXECUTION_GRACE_SECONDS", 5.0)

    market = _market([("up", 130)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    bot = _assemble_bot(
        _far_tp_config(),
        exchange,
        tmp_path / "state",
        ai=ScriptedAIClient([{"signal": "BUY", "confidence": 0.9}]),
    )

    # 让开仓执行在途 1.0s (> 超时 0.3s): 在途标志由生产 _open_position 置位
    original_impl = bot._open_position_impl

    async def slow_impl(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(1.0)
        return await original_impl(*args, **kwargs)

    bot._open_position_impl = slow_impl

    caplog.set_level(logging.INFO, logger="alpha_trading_bot")
    await bot._trading_cycle(first_run=True)  # first_run → 调度器不等待

    assert any("交易周期超时" in r.message for r in caplog.records), (
        "前置: 周期超时须实际发生 (0.3s < 在途 1.0s)"
    )
    assert any("软等待完成" in r.message for r in caplog.records), (
        "在途交易 → 必须软等待 (不硬取消), 避免开/平仓中途被打断产生裸仓"
    )
    assert not any("任务留在后台" in r.message for r in caplog.records), (
        "宽限期内完成 → 不得触发留后台告警"
    )
    # 软等待结果: 开仓完整落定 (订单成交 + 本地持仓 + 保护单)
    assert exchange.writes_for("create_order"), "在途开仓不得被硬取消丢失"
    assert bot.position_manager.has_position(), "软等待完成后持仓状态完整"


@pytest.mark.asyncio
async def test_l6_no_inflight_hard_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """L6 反例 [R]: 无交易在途时周期超时 → 安全硬取消 (不软等待)。"""
    monkeypatch.setattr(TradingBot, "TRADING_CYCLE_TIMEOUT", 0.3)
    monkeypatch.setattr(TradingBot, "TRADE_EXECUTION_GRACE_SECONDS", 5.0)

    class _SlowHoldAI:
        """AI 信号慢响应 1.0s (周期在途但非交易执行在途)。"""

        def __init__(self) -> None:
            self.completed = False

        async def get_signal(self, market_data: Dict[str, Any]) -> str:
            await asyncio.sleep(1.0)
            self.completed = True
            market_data["final_confidence"] = 0.5
            market_data["ai_final_confidence"] = 0.5
            return "HOLD"

        def get_last_signal_trace(self) -> Dict[str, Any]:
            return {}

        def get_provider_health(self) -> Dict[str, Any]:
            return {}

    market = _market([("up", 130)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    ai = _SlowHoldAI()
    bot = _assemble_bot(_far_tp_config(), exchange, tmp_path / "state", ai=ai)

    caplog.set_level(logging.INFO, logger="alpha_trading_bot")
    await bot._trading_cycle(first_run=True)

    assert any("交易周期超时" in r.message for r in caplog.records), (
        "前置: 周期超时须实际发生"
    )
    assert not any("软等待完成" in r.message for r in caplog.records), (
        "无交易在途 → 不得软等待 (应安全硬取消)"
    )
    assert ai.completed is False, (
        "无在途硬取消: 慢 AI 调用须在超时点被取消 (completed 保持 False)"
    )
    assert exchange.writes_for("create_order") == [], "硬取消后不得有交易写"


@pytest.mark.asyncio
async def test_l6_grace_timeout_background_task_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """L6 [R]: 宽限期后仍未完成 → 任务留后台 + CRITICAL 告警可观测。"""
    # 超时 0.3s + 宽限 0.3s, 在途 1.0s → 宽限必超时
    monkeypatch.setattr(TradingBot, "TRADING_CYCLE_TIMEOUT", 0.3)
    monkeypatch.setattr(TradingBot, "TRADE_EXECUTION_GRACE_SECONDS", 0.3)

    market = _market([("up", 130)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    bot = _assemble_bot(
        _far_tp_config(),
        exchange,
        tmp_path / "state",
        ai=ScriptedAIClient([{"signal": "BUY", "confidence": 0.9}]),
    )

    original_impl = bot._open_position_impl

    async def slow_impl(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(1.0)
        return await original_impl(*args, **kwargs)

    bot._open_position_impl = slow_impl

    caplog.set_level(logging.INFO, logger="alpha_trading_bot")
    await bot._trading_cycle(first_run=True)

    critical_msgs = [
        r.message for r in caplog.records if r.levelno >= logging.CRITICAL
    ]
    assert any("任务留在后台" in m for m in critical_msgs), (
        "宽限期后任务留后台必须产生 CRITICAL 告警 (矩阵 L6: 告警可观测)"
    )

    # 留后台 ≠ 被杀死: 等待后台任务自然完成, 交易最终落定
    await asyncio.sleep(1.2)
    assert exchange.writes_for("create_order"), (
        "留后台的在途交易应最终完成 (不丢单)"
    )