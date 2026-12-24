"""AQ-014 W3 风控包 · R7 门禁边界 + R8 adaptive 熔断。

判定基准引用归档材料, 不重复推导:
- 期望表: /Users/hamgua/.orca/bots/alphaquant/memory/aq014-w6a-expected-table.md
  · R7 行: '0.64 拒/0.65 过 (≥语义); 放宽双条件缺一不可; adaptive 绝对下限 0.50'
  · 通用门禁基线: '开仓 0.65; R/R 放宽 (结构方向一致 + ATR 口径 R/R≥2.0) →
    0.55 (下限 0.50)'
  · 待人工确认的模式不对称 a-d: 按现状登记为 [N] 观察项, 不判缺陷
- AQ-010 P0-2 (交易工程结论原文, msg_1a9bb2790def): '自适应模式熔断是死链路,
  且无持久回撤总闸 … record_trade_result 全仓库无生产调用方 … assess_risk
  读取 position_data["daily_pnl_percent"] 但无人写入 → 日亏熔断在生产中
  永不触发、风险日志回撤恒 0.00%'

R7 为正例/反例断言 (应通过); R8 为 [E] 类缺陷暴露 → strict xfail 登记,
仅登记不阻断, 不修生产代码。全部跑在 tests/harness 装置上, 不触网、不读 .env。
"""

import logging
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import pytest

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScenarioRunner, build_harness_config
from tests.harness.scenario_injector import FailureInjector, FailureRule
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _market(phases: List[tuple], **kwargs) -> SyntheticMarket:
    kwargs.setdefault("bar_pct", 0.003)
    return SyntheticMarket(
        phases=phases, base_price=60000.0, base_time=BASE_TIME, **kwargs
    )


def _far_tp_config(**trading_overrides: Any):
    config = build_harness_config(**trading_overrides)
    config.stop_loss = replace(config.stop_loss, take_profit_rr_multiple=100.0)
    return config


def _inject_structure(direction: str, long_rr: float, short_rr: float = 0.0):
    """注入市场结构方向与 ATR 口径 R/R (放宽双条件的可控 fixture)。"""
    injector = FailureInjector()

    async def action(_original: Any, _args: Dict, _kwargs: Dict) -> Any:
        data = await _original()
        data["market_structure_direction"] = direction
        data["long_risk_reward_ratio"] = long_rr
        data["short_risk_reward_ratio"] = short_rr
        return data

    injector.add(
        FailureRule(
            "get_market_data",
            lambda _c, _ci, _a, _k: True,
            action,
            "inject_structure",
        )
    )
    return injector


# ======================================================================
# R7 门禁边界: 0.64 拒 / 0.65 过 (≥语义) + 反例审计输出 (gap 行)
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "confidence,should_open",
    [(0.64, False), (0.65, True)],
)
async def test_r7_open_gate_boundary(confidence: float, should_open: bool) -> None:
    """R7 [R]: 开仓门禁 0.65 贴线语义 —— 0.64 拒 (带 gap 审计), 0.65 过。"""
    market = _market([("up", 126), ("up", 2)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": confidence}],
        config=_far_tp_config(),
        # 结构方向显式置 none + R/R=0 → 排除放宽路径, 门禁恒为基线 0.65
        injector=_inject_structure("none", 0.0),
    )
    result = await runner.run(1)

    assert result.cycle_errors() == []
    if should_open:
        assert result.cycles[0].action == "open_long", (
            "0.65 ≥ 门禁 0.65 (≥语义) 必须放行"
        )
    else:
        assert result.cycles[0].action == "blocked_low_confidence", (
            "0.64 < 门禁 0.65 必须拒开"
        )
        assert result.exchange.writes_for("create_order") == []
        # 反例审计输出: [机会审计] gap 行可观测 (期望表 R7 反例要求)
        assert result.logs_with("[机会审计] gap="), (
            "拒开必须有 [机会审计] gap 行 (可观测审计输出)"
        )


# ======================================================================
# R7 R/R 放宽双条件: 结构方向一致 + ATR 口径 R/R≥2.0 缺一不可
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "direction,long_rr,confidence,should_open",
    [
        # 双条件满足 → 放宽至 0.55, 贴线放行 (≥语义)
        ("long", 2.5, 0.55, True),
        # 双条件满足但低于放宽门禁 → 仍拒
        ("long", 2.5, 0.54, False),
        # 缺条件1: R/R 达标但结构方向不一致 → 不放宽
        ("short", 2.5, 0.55, False),
        # 缺条件2: 结构方向一致但 R/R < 2.0 → 不放宽
        ("long", 1.5, 0.55, False),
    ],
)
async def test_r7_relief_requires_both_conditions(
    direction: str, long_rr: float, confidence: float, should_open: bool
) -> None:
    """R7 [R]: 放宽 = 结构方向一致 + ATR 口径 R/R≥2.0, 双条件缺一不可。"""
    market = _market([("up", 126), ("up", 2)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": confidence}],
        config=_far_tp_config(),
        injector=_inject_structure(direction, long_rr),
    )
    result = await runner.run(1)

    assert result.cycle_errors() == []
    if should_open:
        assert result.cycles[0].action == "open_long", (
            "双条件满足 → 门禁放宽 0.65→0.55, 0.55 贴线放行"
        )
        assert result.logs_with("开仓门禁放宽"), (
            "放宽路径必须有 [机会审计] 放宽日志 (可观测审计输出)"
        )
    else:
        assert result.cycles[0].action == "blocked_low_confidence", (
            "双条件缺一不可: 不满足时门禁保持 0.65, 0.54/0.55 必须拒开"
        )
        assert result.exchange.writes_for("create_order") == []


# ======================================================================
# R7 adaptive 绝对下限 0.50 (规则收紧/放松均不得越界)
# ======================================================================


def test_r7_adaptive_absolute_floor_050(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R7 [R]: adaptive 门禁 clamp [0.50, 0.90] —— 0.45→0.50, 0.95→0.90。"""
    monkeypatch.chdir(tmp_path)  # 隔离组件相对路径 (data_json 等)
    from alpha_trading_bot.config.thresholds import (
        MIN_TRADE_CONFIDENCE_FLOOR,
        RULE_FUSION_THRESHOLD_MAX,
    )
    from alpha_trading_bot.core.adaptive_bot import AdaptiveTradingBot

    assert MIN_TRADE_CONFIDENCE_FLOOR == 0.50, "期望表: adaptive 绝对下限 0.50"
    assert RULE_FUSION_THRESHOLD_MAX == 0.90

    bot = AdaptiveTradingBot(build_harness_config())

    md_low: Dict[str, Any] = {}
    bot._apply_rule_threshold_to_market_data(
        md_low, {"adjustments": {"fusion_threshold": 0.45}}
    )
    assert md_low["min_trade_confidence"] == 0.50, (
        "规则放松到 0.45 必须截断到绝对下限 0.50 (抛硬币以下不可交易)"
    )

    md_mid: Dict[str, Any] = {}
    bot._apply_rule_threshold_to_market_data(
        md_mid, {"adjustments": {"fusion_threshold": 0.60}}
    )
    assert md_mid["min_trade_confidence"] == 0.60, "区间内原样保留"

    md_high: Dict[str, Any] = {}
    bot._apply_rule_threshold_to_market_data(
        md_high, {"adjustments": {"fusion_threshold": 0.95}}
    )
    assert md_high["min_trade_confidence"] == RULE_FUSION_THRESHOLD_MAX, (
        "规则提到 0.95 必须截断到上限 0.90 (无法交易不可启用)"
    )


# ======================================================================
# R7 期望表"待人工确认的模式不对称 a-d" → [N] 观察项 (按现状登记, 不判缺陷)
# ======================================================================


@pytest.mark.asyncio
async def test_r7_obs_a_standard_main_channel_has_no_atr_open_gate() -> None:
    """[N] 观察项 a (期望表原文): 'standard 主通道无 ATR 开仓门禁
    (adaptive >0.55% 禁开)' —— 按现状登记, 不判缺陷。"""
    market = _market([("up", 126), ("up", 2)], bar_pct=0.02)
    # 前置: ATR 口径确实超过 adaptive 禁开线 0.55%
    ex = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    md = await ex.get_market_data()
    atr = float((md.get("technical") or {}).get("atr_percent", 0.0))
    assert atr > 0.0055, f"前置条件失败: ATR={atr:.4%} 应 > 0.55%"

    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=_far_tp_config(),
        exchange=ex,
    )
    result = await runner.run(1)
    assert result.cycles[0].action == "open_long", (
        "现状登记: standard 主通道高 ATR 仍开仓 (无 ATR 门禁, 不对称 a)"
    )


def test_r7_obs_b_standard_has_no_absolute_confidence_floor() -> None:
    """[N] 观察项 b (期望表原文): 'standard 无 0.50 绝对下限 (adaptive 有)'
    —— 源码级现状登记, 不判缺陷。"""
    bot_src = (REPO_ROOT / "alpha_trading_bot/core/bot.py").read_text(
        encoding="utf-8"
    )
    adaptive_src = (REPO_ROOT / "alpha_trading_bot/core/adaptive_bot.py").read_text(
        encoding="utf-8"
    )
    assert "MIN_TRADE_CONFIDENCE_FLOOR" in adaptive_src, (
        "adaptive 侧存在 0.50 绝对下限 clamp (现状)"
    )
    assert "MIN_TRADE_CONFIDENCE_FLOOR" not in bot_src, (
        "现状登记: standard 侧无 0.50 绝对下限引用 (不对称 b, 待人工确认)"
    )


@pytest.mark.asyncio
async def test_r7_obs_c_standard_short_side_has_24h_gate() -> None:
    """[N] 观察项 c (期望表原文): 'adaptive 市场结构 SHORT/bearish SHORT
    分支缺 24h 逆势门禁 (其余短分支与 standard 有 1.5% 门禁)' —— 本项锁定
    standard 侧门禁存在; adaptive 结构 SHORT 分支缺失按现状登记, 不判缺陷。"""
    market = _market([("up", 126), ("up", 4)])  # 24h 涨幅远超 1.5%
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "SHORT", "confidence": 0.9}],
        config=_far_tp_config(),
    )
    result = await runner.run(1)
    assert result.cycles[0].action == "blocked_short_daily_change", (
        "standard 侧 SHORT + 24h 涨幅 > 1.5% 必须被逆势门禁拦截 (现状)"
    )
    assert result.logs_with("禁止逆势开空")


def test_r7_obs_d_structure_24h_threshold_stricter_than_nothing_looser_than_aq012a() -> None:
    """[N] 观察项 d (期望表原文): '结构方向 24h 一致性阈值 (±3.0%) 与
    AQ-012A (任何负值) 严格度不同' —— 源码级现状登记, 不判缺陷。"""
    src = (REPO_ROOT / "alpha_trading_bot/ai/market_structure.py").read_text(
        encoding="utf-8"
    )
    assert "change_percent <= -3.0" in src and "change_percent >= 3.0" in src, (
        "现状: 结构方向 24h 一致性门槛为 ±3.0% (market_structure.py)"
    )
    # AQ-012A (提交 1cb2927) 对 HOLD→BUY 翻转的口径是 24h<0 即禁 ——
    # 两者严格度不同 (±3.0 vs 任何负值), 按期望表登记待人工确认。


# ======================================================================
# R8 adaptive 熔断 [E+AQ-010 P0-2 → strict xfail, 仅登记不阻断]
# ======================================================================


def _production_record_trade_result_callers() -> List[str]:
    """扫描生产源码中 record_trade_result 的调用方 (排除定义与委托壳)。"""
    exempt = {
        "alpha_trading_bot/ai/adaptive/risk_manager.py",  # 定义处
        "alpha_trading_bot/core/managers/risk_manager.py",  # 委托壳 (P0-2 原文)
    }
    callers = []
    for path in sorted((REPO_ROOT / "alpha_trading_bot").rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in exempt:
            continue
        if "record_trade_result(" in path.read_text(encoding="utf-8"):
            callers.append(rel)
    return callers


@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-010 P0-2 (交易工程结论原文): 'CircuitBreakerBoundary.record_loss "
        "仅被 RiskControlManager.record_trade_result 调用, 而 record_trade_"
        "result 全仓库无生产调用方 (仅委托壳与测试); trigger_breaker/"
        "update_high_water_mark 同样无调用'。期望: 生产路径喂入亏损后熔断"
        "链路可达。缺陷暴露, 仅登记不阻断、不修生产代码。"
    ),
)
def test_r8_record_trade_result_has_no_production_caller() -> None:
    """R8 [E]: 日亏熔断输入链路在生产中不存在调用方 (AQ-010 P0-2)。"""
    callers = _production_record_trade_result_callers()
    assert callers, (
        "AQ-010 P0-2 (交易工程结论原文): 'record_trade_result 全仓库无生产"
        "调用方 (仅委托壳 managers/risk_manager.py:185 与测试)' → 日亏熔断"
        "输入链路死链路。期望: 平仓/补记后生产路径调用 record_trade_result "
        "喂入亏损。缺陷暴露, 仅登记不阻断、不修生产代码。"
    )


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-010 P0-2 (交易工程结论原文): 'assess_risk 读取 position_data"
        "[\"daily_pnl_percent\"] (risk_manager.py:384), 但 adaptive_bot 传入"
        "的持仓字典来自 OKX 持仓查询, 无该字段, 无人写入 → 日亏熔断在生产"
        "中永不触发、风险日志回撤恒 0.00%'。缺陷暴露, 仅登记不阻断、不修"
        "生产代码。"
    ),
)
async def test_r8_assess_risk_drawdown_never_reflects_losses() -> None:
    """R8 [E]: 即使亏损经 record_trade_result 喂入, assess_risk (OKX 口径
    position_data, 无 daily_pnl_percent) 回撤恒 0 —— 风险日志口径失效。"""
    from alpha_trading_bot.ai.adaptive.risk_manager import RiskControlManager

    rm = RiskControlManager()  # 默认 RiskConfig: 熔断阈值 3%
    rm.record_trade_result({"pnl_percent": -0.04, "outcome": "loss"})

    # adaptive_bot 生产口径: position_data 来自 OKX 持仓查询, 无 daily_pnl_percent
    state = rm.assess_risk(
        {"price": 60000.0, "technical": {"atr_percent": 0.02}},
        position_data={},
    )
    assert state.current_drawdown >= 0.03, (
        "AQ-010 P0-2 (原文): 'assess_risk 读取 position_data[\"daily_pnl_"
        "percent\"] 但无人写入 → 日亏熔断在生产中永不触发、风险日志回撤恒 "
        "0.00%'。现状: 喂入 4% 亏损后回撤仍为 0。期望: 日亏反映到风险评估。"
        "缺陷暴露, 仅登记不阻断、不修生产代码。"
    )