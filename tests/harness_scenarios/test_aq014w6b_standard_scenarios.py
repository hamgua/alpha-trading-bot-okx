"""AQ-014 W6b 策略合理性包 · standard 侧周期级场景 (M1/M3/M7/R7)。

期望依据: W6a 期望表 (策略研究交付, v4.1.0 基线)。全部场景跑在
tests/harness (W1 装置) 上: 真实 TradingBot + FakeExchange + FakeClock +
SyntheticMarket, 不触网、不读 .env。

场景覆盖:
- M1 单边上涨: BUY≥0.65 开多 (门禁边界见 R7); 追踪止损只紧不松;
  趋势通道 RSI>70 / ATR>0.55% 禁入; 翻转须过 AQ-012A (integrator 级
  反例复现); standard 主通道 AI 原生 BUY 无 bearish 门禁 → xfail 记录。
- M3 横盘: HOLD 为主不操作; |24h|<2% 趋势通道不触发; 冷却不被 HOLD
  周期误刷。
- M7 急涨后横盘 (死锁教训): 被拦周期必须有可观测审计输出 (gap 行);
  全通道静默 = 不合理。
- R7 门禁边界: 0.64 拒 / 0.65 过 (≥ 语义), 周期级实跑。

结构输入构造注意 (任务书): 结构判定几何敏感——平滑单调行情会被判
sideways; 本文件不断言结构方向相关行为 (那属于 integrator/decision
层单测), 只考察执行层门禁与独立通道的可观测行为。
"""

from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.ai.integrator import AISignalIntegrator
from alpha_trading_bot.ai.integrator_config import IntegrationConfig

from tests.harness.runner import ScenarioRunner, build_harness_config
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
ALLOWED_WRITE_OPS = (
    "set_leverage",
    "create_order",
    "create_stop_loss",
    "create_take_profit",
    "cancel_algo_order",
    "cancel_order",
    "reject_post_only",
)


def _market(phases: List[tuple], **kwargs: Any) -> SyntheticMarket:
    kwargs.setdefault("base_price", 60000.0)
    kwargs.setdefault("bar_pct", 0.003)
    kwargs.setdefault("base_time", BASE_TIME)
    return SyntheticMarket(phases=phases, **kwargs)


# ======================================================================
# M1 单边上涨
# ======================================================================


@pytest.mark.asyncio
async def test_m1_trailing_stop_only_tightens() -> None:
    """M1: 上行段追踪止损只紧不松 (stop_price 单调不降)。"""
    market = _market([("up", 132)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}]
        + [{"signal": "HOLD", "confidence": 0.5}] * 10,
        config=build_harness_config(),
    )
    result = await runner.run(11)

    assert result.cycle_errors() == []
    assert result.cycles[0].action == "open_long"

    stop_writes = result.exchange.writes_for("create_stop_loss")
    stop_prices = [w.args["stop_price"] for w in stop_writes]
    assert len(stop_prices) >= 2, "上行段应发生追踪止损更新"
    # 只紧不松: 多头止损价 (触发价) 一旦上移不得回落
    for prev, nxt in zip(stop_prices, stop_prices[1:]):
        assert nxt >= prev - 1e-9, f"追踪止损回松: {prev} → {nxt}"
    assert result.exchange.unauthorized_writes(ALLOWED_WRITE_OPS) == []


@pytest.mark.asyncio
async def test_m1_trend_channel_blocked_by_rsi_ceiling() -> None:
    """M1 反例: 单边上涨末端 RSI>70 → 趋势跟踪通道禁多 (不追高)。"""
    market = _market([("up", 126)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}] * 3,
        config=build_harness_config(trend_follow_enabled=True),
    )
    result = await runner.run(3)

    assert result.cycle_errors() == []
    # 趋势通道不得入场
    assert [c for c in result.cycles if c.action.startswith("open_trend")] == []
    assert result.exchange.writes_for("create_order") == []
    # 必须留可观测跳过原因 (末端禁多), 不得静默
    assert result.logs_with("末端禁多"), (
        "RSI>70 时趋势通道应输出 RSI(1h) 末端禁多跳过日志"
    )


@pytest.mark.asyncio
async def test_m1_trend_channel_blocked_by_high_atr() -> None:
    """M1 反例: ATR>0.55% 高波动 → 趋势通道禁开 (对齐主通道口径)。

    组件级直调 _maybe_trend_follow: 周期级合成行情无法同时满足
    trend=up + 24h≥2% + RSI≤70 + ATR>0.55% (RSI 门槛先于 ATR 门槛命中),
    故用定制 market_data 精确隔离 ATR 门槛。
    """
    from tests.harness_scenarios.aq014w6b_support import (
        build_poke_bot,
        capture_logs,
        channel_market_data,
        logs_with,
    )

    result = await build_poke_bot(trend_follow_enabled=True)
    bot = result.bot
    md = channel_market_data(
        rsi=50.0,  # RSI 门槛放行, 隔离 ATR 门槛
        atr_percent=0.008,  # 0.8% > MAX_TRADE_ATR_PERCENT 0.55%
        change_percent=3.0,  # 24h ≥ 2% 门槛放行
        trend_direction="up",
    )
    with capture_logs() as records:
        exec_result = await bot._maybe_trend_follow(md, md["price"])

    assert exec_result is None, "ATR>0.55% 时趋势通道禁止入场"
    assert result.exchange.writes_for("create_order") == []
    # 跳过必须可观测: 限频跳过日志 + entry_channel_audit 记录
    assert logs_with(records, "高波动禁开"), (
        "ATR>0.55% 时趋势通道应输出高波动禁开跳过日志"
    )
    audit = md.get("entry_channel_audit", {})
    assert audit.get("trend", {}).get("reason") == "high_volatility"


# ---- M1 翻转须过 AQ-012A (integrator 级反例, 复现纸面推演结论) ----


def _make_flip_integrator(mode: str = "trend_confirmation") -> AISignalIntegrator:
    integ = AISignalIntegrator(
        config=IntegrationConfig(
            enable_adaptive_buy=True,
            enable_signal_optimizer=False,
            enable_high_price_filter=False,
            enable_btc_detector=False,
            enable_sustained_decline_detector=False,
        )
    )
    integ.adaptive_buy = MagicMock()
    integ.adaptive_buy.should_buy.return_value = SimpleNamespace(
        can_buy=True, mode=mode, confidence=0.7333
    )
    return integ


def _flip_market_data(change_percent: float, rsi: float) -> Dict[str, Any]:
    return {
        "price": 45900.0,
        "technical": {
            "rsi": rsi,
            "trend_direction": "neutral",
            "trend_strength": 0.30,
            "atr_percent": 0.0092,
        },
        "hourly_changes": [0.15, 0.12, 0.10, -0.05, 0.08, -0.02] + [0.0] * 18,
        "price_history": [45900.0 + i * 10 for i in range(20)],
        "change_percent": change_percent,
    }


def test_m1_flip_must_pass_aq012a_down_day_blocked() -> None:
    """M1: 24h 下跌日的技术翻转 (HOLD→BUY) 必须被 AQ-012A 拦截。"""
    integ = _make_flip_integrator()
    result = integ.process(
        _flip_market_data(change_percent=-3.24, rsi=36.18),
        original_signal="hold",
        original_confidence=0.40,
    )
    assert result.final_signal != "BUY"
    assert any("趋势对齐门禁" in a for a in result.adjustments_made)


def test_m1_flip_counterexample_rsi_12_not_exempted() -> None:
    """M1/M8 反例: RSI=12 (>10) 不享受极端超卖豁免, 逆势翻转仍被拦。"""
    integ = _make_flip_integrator(mode="oversold_rebound")
    data = _flip_market_data(change_percent=-2.0, rsi=12.0)
    result = integ.process(data, original_signal="hold", original_confidence=0.62)
    assert result.final_signal != "BUY", (
        "RSI>10 时 oversold_rebound 不得豁免 AQ-012A 逆势拦截"
    )


def test_m1_flip_extreme_oversold_rsi10_exempted() -> None:
    """M1/M8 正例: RSI≤10 + oversold_rebound → 豁免 AQ-012A, 允许翻转。"""
    integ = _make_flip_integrator(mode="oversold_rebound")
    data = _flip_market_data(change_percent=-2.0, rsi=5.9)
    result = integ.process(data, original_signal="hold", original_confidence=0.62)
    assert result.final_signal == "BUY"


# ---- M1 standard 主通道 bearish 缺口 (AQ-015 B4④ 已修复, 翻绿) ----


@pytest.mark.asyncio
async def test_m1_standard_path_should_block_buy_in_downtrend() -> None:
    """对称化后: 单边下跌市 AI 原生 BUY 不开多 (AQ-015 B4④)。

    驱动方式改为 IntegratingScriptedAIClient (脚本信号 + 真实集成器,
    与真实 AIClient.get_signal 同口径): B4④ 门禁落在集成层
    (integrator 步骤 1.2), 原 ScriptedAIClient 绕过集成层考察不到。
    组件级 + 周期级归因断言见
    tests/unit/test_aq015b4b5_native_buy_trend_gate.py。
    """
    from tests.harness.runner import IntegratingScriptedAIClient

    market = _market([("down", 124)])
    runner = ScenarioRunner(
        market,
        ai_client=IntegratingScriptedAIClient(
            [{"signal": "BUY", "confidence": 0.9}]
        ),
    )
    result = await runner.run(1)
    assert result.cycles[0].action != "open_long", (
        "24h 单边下跌 + 结构 bearish 语境下, 主通道不应开多"
    )


# ======================================================================
# M3 横盘
# ======================================================================


@pytest.mark.asyncio
async def test_m3_flat_hold_no_action_no_writes() -> None:
    """M3: 横盘 + AI HOLD → 全周期不操作、零交易写、无平仓事件。"""
    market = _market([("flat", 126)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}] * 4,
    )
    result = await runner.run(4)

    assert result.cycle_errors() == []
    assert all(c.action == "none" for c in result.cycles), [
        (c.index, c.action) for c in result.cycles
    ]
    assert result.exchange.writes_for("create_order") == []
    assert result.trade_history() == [], "HOLD 周期不得产生开平仓台账"
    assert result.exchange.position_snapshot["side"] is None


@pytest.mark.asyncio
async def test_m3_trend_channel_not_triggered_under_2pct() -> None:
    """M3: |24h|<2% 横盘 → 趋势跟踪通道不触发 (change_pct 门槛 2.0)。"""
    market = _market([("flat", 126)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}] * 3,
        config=build_harness_config(trend_follow_enabled=True),
    )
    result = await runner.run(3)

    assert result.cycle_errors() == []
    assert [c for c in result.cycles if c.action.startswith("open_trend")] == []
    assert result.exchange.writes_for("create_order") == []
    # 24h 涨跌幅门槛未达 → 通道不评估入场 (无触发日志)
    assert result.logs_with("[趋势跟踪] 独立通道触发") == []


@pytest.mark.asyncio
async def test_m3_cooldown_not_refreshed_by_hold_cycles() -> None:
    """M3: 冷却只由真实平仓启动, HOLD 周期不得误刷平仓冷却。"""
    market = _market([("flat", 126)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}] * 4,
        config=build_harness_config(oversold_buy_enabled=True),
    )
    result = await runner.run(4)

    assert result.cycle_errors() == []
    # 无平仓事件 → 无平仓冷却记录; HOLD 周期不得触发冷却跳过日志
    assert result.trade_history() == []
    assert result.logs_with("平仓后冷却期") == []
    assert result.logs_with("冷却") == []


# ======================================================================
# M7 急涨后横盘 (死锁教训)
# ======================================================================


@pytest.mark.asyncio
async def test_m7_blocked_cycles_have_observable_audit_output() -> None:
    """M7 核心判据: 被拦周期必须有可观测审计输出 (gap 行), 静默=不合理。

    场景: 急涨后横盘, AI BUY 0.55 落在门禁下方 → 每个被拦周期都必须
    输出 "[机会审计] gap=" 一行 (grep 可定位漏单), 全通道静默判不合理。
    """
    market = _market([("up", 124), ("flat", 6)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.55}] * 4,
    )
    result = await runner.run(4)

    assert result.cycle_errors() == []
    blocked = [c for c in result.cycles if c.action == "blocked_low_confidence"]
    assert len(blocked) == 4, "0.55 < 0.65 应全周期被门禁拦截"

    gap_lines = result.logs_with("[机会审计] gap=")
    assert len(gap_lines) >= len(blocked), (
        "每个被拦周期至少一条 gap 审计行; 全通道静默 = 不合理 (死锁教训)"
    )
    # 审计行必须含量化 gap (pt), 而非只有笼统拒绝
    assert all("gap=" in line for line in gap_lines)
    assert result.exchange.writes_for("create_order") == []


# ======================================================================
# R7 门禁边界 (周期级; 组件级参数化见 tests/unit/test_aq014w6b_r7_gate_units.py)
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "confidence,should_open",
    [
        (0.64, False),  # 0.64 < 0.65 → 拒
        (0.65, True),  # 0.65 ≥ 0.65 → 过 (≥ 语义, 贴线必过)
    ],
)
async def test_r7_open_gate_boundary(confidence: float, should_open: bool) -> None:
    """R7: 开仓门禁 0.65 的 ≥ 语义边界 (0.64 拒 / 0.65 过)。"""
    market = _market([("up", 124)])
    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": confidence},
            {"signal": "HOLD", "confidence": 0.5},
        ],
    )
    result = await runner.run(2)

    assert result.cycle_errors() == []
    first = result.cycles[0]
    if should_open:
        assert first.action == "open_long"
        assert result.exchange.writes_for("create_order") != []
    else:
        assert first.action == "blocked_low_confidence"
        assert f"buy_conf={confidence:.2f}" in first.detail
        # 拒绝必须留 gap 审计行 (可观测性)
        assert result.logs_with("[机会审计] gap=") != []