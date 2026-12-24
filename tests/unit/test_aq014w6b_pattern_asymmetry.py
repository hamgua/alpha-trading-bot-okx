"""AQ-014 W6b 期望表"待人工确认的模式不对称" 4 项 —— AQ-015 修复批次。

AQ-015 修复状态 (2026-07): a/b/c/d 四项均已修复并翻绿为正式断言
(对应提交带 AQ-015 项号)。

a. [已修复 AQ-015 B4⑫-a] standard 主通道 ATR 开仓门禁 —— 集成层
   步骤 1.3 对齐 adaptive MAX_TRADE_ATR_PERCENT 禁开口径。
b. [已修复 AQ-015 ⑫-b] standard 开仓门禁 0.50 绝对下限 ——
   bot._effective_open_confidence_gate 返回前钳制到
   MIN_TRADE_CONFIDENCE_FLOOR (min_confidence_open=0 关闭语义保留)。
c. [已修复 AQ-015 B5⑫] adaptive 结构 SHORT / bearish SHORT 补
   _short_entry_trend_block (24h 逆势门禁)。
d. [已修复 AQ-015 B4⑫-d] 结构 24h 一致性门槛与 AQ-012A 严格度对齐
   (取更严格一侧: STRUCTURE_CONSISTENCY_MAX_CHANGE_PCT 默认 0.0)。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.ai.market_structure import MarketStructureAnalyzer
from alpha_trading_bot.config.models import TradingConfig
from alpha_trading_bot.config.thresholds import (
    ADAPTIVE_FLIP_MAX_DAILY_DECLINE,
    STRUCTURE_CONSISTENCY_MAX_CHANGE_PCT,
)
from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.decision_engine import DecisionEngine

from tests.harness.runner import ScenarioRunner
from tests.harness.synthetic_market import SyntheticMarket
from datetime import datetime


# ======================================================================
# a. standard 主通道 ATR 开仓门禁 (AQ-015 B4⑫-a 已修复, 翻绿)
# ======================================================================


@pytest.mark.asyncio
async def test_asymmetry_a_standard_should_honor_atr_open_gate() -> None:
    """对称化后: ATR>0.55% 时 standard 主通道 BUY 禁开 (与 adaptive 对齐)。

    AQ-015 B4⑫-a: 门禁落在集成层 (integrator 步骤 1.3, AIClient 共享
    路径, 阈值同源 MAX_TRADE_ATR_PERCENT)。原 xfail 登记的不对称现状
    已修复; 驱动方式改为 IntegratingScriptedAIClient (脚本信号 + 真实
    集成器, 与真实 AIClient.get_signal 同口径), 否则周期级考察不到
    集成层门禁。
    """
    from tests.harness.runner import IntegratingScriptedAIClient

    market = SyntheticMarket(
        phases=[("up", 124)],
        base_price=60000.0,
        bar_pct=0.007,  # ATR ≈ 0.8% > 0.55%
        base_time=datetime(2026, 1, 1),
    )
    runner = ScenarioRunner(
        market,
        ai_client=IntegratingScriptedAIClient(
            [{"signal": "BUY", "confidence": 0.9}]
        ),
    )
    result = await runner.run(1)
    assert result.cycles[0].action != "open_long", (
        "对称化后: ATR>0.55% 主通道禁开 (AQ-015 B4⑫-a)"
    )
    assert result.logs_with("ATR 开仓门禁"), (
        "应命中集成层 ATR 开仓门禁 (归因日志)"
    )


# ======================================================================
# b. standard 开仓门禁 0.50 绝对下限 (AQ-015 ⑫-b 已修复, 翻绿)
# ======================================================================


def test_asymmetry_b_standard_gate_has_no_absolute_floor() -> None:
    """对称化后: standard 开仓门禁不得低于 adaptive 侧绝对下限 0.50。

    AQ-015 ⑫-b: bot._effective_open_confidence_gate 返回前钳制到
    MIN_TRADE_CONFIDENCE_FLOOR=0.50 (与 decision_engine._confidence_gate
    同源); min_confidence_open=0 的关闭语义保留 (0 不钳制)。
    """
    from alpha_trading_bot.config.thresholds import MIN_TRADE_CONFIDENCE_FLOOR

    config = MagicMock()
    trading = TradingConfig()
    object.__setattr__(trading, "min_confidence_open", 0.30)  # 模拟 env 下调
    config.trading = trading
    bot = TradingBot.__new__(TradingBot)  # 仅测纯函数, 不装配
    bot.config = config
    gate = bot._effective_open_confidence_gate(0.0)
    assert gate >= 0.50, (
        f"standard 门禁 {gate} 应钳制到绝对下限 "
        f"MIN_TRADE_CONFIDENCE_FLOOR={MIN_TRADE_CONFIDENCE_FLOOR} (AQ-015 ⑫-b)"
    )
    # 强化断言: env 下调 0.30 被精确钳制到下限 (而非仅仅不低于)
    assert gate == pytest.approx(MIN_TRADE_CONFIDENCE_FLOOR)
    # 关闭语义保留: min_confidence_open=0 时原样返回 0, 不钳制
    object.__setattr__(trading, "min_confidence_open", 0.0)
    assert bot._effective_open_confidence_gate(0.0) == 0.0
    assert bot._effective_open_confidence_gate(9.0) == 0.0


# ======================================================================
# c. 结构 SHORT / bearish SHORT 缺 24h 逆势门禁
# ======================================================================


@dataclass
class _SelectedStub:
    signal: str = "HOLD"
    confidence: float = 0.50
    strategy_type: str = "mean_reversion"
    reasons: List[str] = field(default_factory=list)


def test_asymmetry_c_structural_short_lacks_24h_gate() -> None:
    """对称化后: 24h 大涨日 (+4% > 逆势门禁 1.5%) 结构 SHORT 被拦截。

    AQ-015 B5⑫: 结构 SHORT / bearish SHORT 覆盖分支补挂
    _short_entry_trend_block (与其余做空分支对齐)。
    """
    config = MagicMock()
    config.trading.allow_short_selling = True
    # AQ-015 B5⑫: MagicMock 配置缺省属性非数值会使门禁 fail-open;
    # 显式置为 TradingConfig 默认值 1.5 (与生产一致)。
    config.trading.short_entry_max_daily_change = 1.5
    config.ai.fusion_threshold = 0.5
    engine = DecisionEngine(config)
    md: Dict[str, Any] = {
        "technical": {
            "atr_percent": 0.002,
            "rsi": 55.0,
            "trend_direction": "up",
            "trend_strength": 0.30,
        },
        "has_position": False,
        "market_structure": "bearish",
        "market_structure_direction": "short",
        "short_risk_reward_ratio": 4.0,
        "risk_reward_ratio": 1.0,
        "min_trade_confidence": 0.5,
        "ai_final_confidence": 0.60,
        "final_confidence": 0.60,
        "change_percent": 4.0,  # 24h +4% → 逆势做空门禁 (1.5%) 语境
    }
    decision = engine.make_decision("HOLD", _SelectedStub(), md)
    assert decision.get("action") != "sell", (
        "对称化后: 24h +4% 大涨日结构 SHORT 应被逆势门禁拦截 "
        "(AQ-015 B5⑫)"
    )


# ======================================================================
# d. 结构一致性门槛与 AQ-012A 严格度对齐 (AQ-015 B4⑫-d 已修复, 翻绿)
# ======================================================================


@pytest.mark.asyncio
async def test_asymmetry_d_consistency_thresholds_aligned() -> None:
    """对称化后: 市场结构 24h 一致性门槛与 AQ-012A 翻转门禁采用同一
    严格度 (更严格一侧, 与 AQ-012A 一致, 任务书指定)。

    AQ-015 B4⑫-d: 原内联 ±3.0% 改为 STRUCTURE_CONSISTENCY_MAX_CHANGE_
    PCT (默认 0.0, env 可覆盖), 与 ADAPTIVE_FLIP_MAX_DAILY_DECLINE
    默认值同源对齐。
    """
    aq012a_threshold = abs(ADAPTIVE_FLIP_MAX_DAILY_DECLINE)  # 默认 0.0
    assert abs(STRUCTURE_CONSISTENCY_MAX_CHANGE_PCT) == pytest.approx(
        aq012a_threshold
    ), (
        f"结构一致性 ±{STRUCTURE_CONSISTENCY_MAX_CHANGE_PCT}% vs AQ-012A "
        f"{aq012a_threshold}% —— 严格度应一致 (AQ-015 B4⑫-d)"
    )
    # 行为对齐验证: 24h 负涨跌日 long 建议降级 none (原 ±3.0% 口径下
    # -2% 不降级, 对齐后任何负值降级, 与 AQ-012A 拦截口径一致)
    analyzer = MarketStructureAnalyzer()
    direction, factor, note = analyzer._generate_trading_advice(
        structure="bullish",
        rr_ratio=4.0,
        is_breakout=False,
        is_breakdown=False,
        atr_percent=0.5,
        htf_structure="unknown",
        change_percent=-2.0,
    )
    assert direction == "none" and factor == 0.0 and note, (
        "24h -2% 下跌日 bullish 结构 long 建议应降级 none (对齐 AQ-012A)"
    )


def test_asymmetry_d_documented_in_source() -> None:
    """现状锚定 (AQ-015 B4⑫-d 后): 结构分析器使用与 AQ-012A 对齐的
    STRUCTURE_CONSISTENCY_MAX_CHANGE_PCT 门槛 (防止将来误改后本记录
    失真)。"""
    import inspect

    from alpha_trading_bot.ai import market_structure as ms_module

    source = inspect.getsource(
        ms_module.MarketStructureAnalyzer._generate_trading_advice
    )
    assert "STRUCTURE_CONSISTENCY_MAX_CHANGE_PCT" in source