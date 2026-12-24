"""AQ-014 W6b 期望表"待人工确认的模式不对称" 4 项 —— 仅记录不修。

按任务书要求: 写成带 aq014 标记的 xfail (非 strict, 不发绿灯、不得改成
通过), 并配套说明文档 aq014w6b_pattern_asymmetry.md。每项断言的是
"对称化后的理想行为"; 当前生产行为不满足 → xfail 成立即记录成功。

a. standard 主通道无 ATR 开仓门禁 (decision_engine 有, standard bot
   _execute_signal 主路径没有)。
b. standard 无 0.50 绝对下限 (MIN_TRADE_CONFIDENCE_FLOOR 只约束
   decision_engine; standard 开仓门禁可被配置到 0.50 以下)。
c. adaptive 结构 SHORT / bearish SHORT 缺 24h 逆势门禁
   (_short_entry_trend_block 只覆盖 missed-opportunity 与常规 SHORT
   路径, 结构覆盖路径不查 24h)。
d. 结构一致性 ±3.0% 与 AQ-012A (0.0%) 严格度不同 (两套逆势口径)。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.ai.market_structure import MarketStructureAnalyzer
from alpha_trading_bot.config.models import TradingConfig
from alpha_trading_bot.config.thresholds import ADAPTIVE_FLIP_MAX_DAILY_DECLINE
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
# b. standard 无 0.50 绝对下限
# ======================================================================


@pytest.mark.xfail(
    reason=(
        "AQ-014 W6b 模式不对称 (b): standard 无 0.50 绝对下限 —— "
        "MIN_TRADE_CONFIDENCE_FLOOR 只约束 decision_engine (adaptive 侧), "
        "standard 开仓门禁可被配置到 0.50 以下。按现状记录, 待人工确认。"
    )
)
def test_asymmetry_b_standard_gate_has_no_absolute_floor() -> None:
    """理想: standard 开仓门禁不得低于 adaptive 侧绝对下限 0.50。"""
    config = MagicMock()
    trading = TradingConfig()
    object.__setattr__(trading, "min_confidence_open", 0.30)  # 模拟 env 下调
    config.trading = trading
    bot = TradingBot.__new__(TradingBot)  # 仅测纯函数, 不装配
    bot.config = config
    gate = bot._effective_open_confidence_gate(0.0)
    assert gate >= 0.50, (
        f"standard 门禁 {gate} 无 0.50 绝对下限 (adaptive 侧有 "
        "MIN_TRADE_CONFIDENCE_FLOOR), 不对称 (b) 现状"
    )


# ======================================================================
# c. 结构 SHORT / bearish SHORT 缺 24h 逆势门禁
# ======================================================================


@dataclass
class _SelectedStub:
    signal: str = "HOLD"
    confidence: float = 0.50
    strategy_type: str = "mean_reversion"
    reasons: List[str] = field(default_factory=list)


@pytest.mark.xfail(
    reason=(
        "AQ-014 W6b 模式不对称 (c): 结构 SHORT / bearish SHORT 覆盖路径 "
        "不查 _short_entry_trend_block (24h 逆势门禁), 24h 大涨日仍可开空。"
        "按现状记录, 待人工确认。"
    )
)
def test_asymmetry_c_structural_short_lacks_24h_gate() -> None:
    """理想: 24h 大涨日 (+4% > 逆势门禁 1.5%) 结构 SHORT 也应被拦截。"""
    config = MagicMock()
    config.trading.allow_short_selling = True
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
        "理想行为: 24h +4% 大涨日结构 SHORT 应被逆势门禁拦截; "
        "当前实际放行 = 不对称 (c) 现状"
    )


# ======================================================================
# d. 结构一致性 ±3.0% 与 AQ-012A 严格度不同
# ======================================================================


@pytest.mark.xfail(
    reason=(
        "AQ-014 W6b 模式不对称 (d): 结构一致性 ±3.0% 与 AQ-012A 0.0% "
        "两套逆势口径严格度不同。按现状记录, 待人工确认。"
    )
)
def test_asymmetry_d_consistency_thresholds_aligned() -> None:
    """理想: 市场结构 24h 一致性门槛 (±3.0%) 与 AQ-012A 翻转门禁
    (默认 0.0%) 采用同一严格度。当前两套口径不同 → 记录。"""
    analyzer_config_thresholds = {
        # MarketStructureAnalyzer.analyze 内联门槛 (market_structure.py
        # L591-592): long 需 change > -3.0, short 需 change < +3.0
        "structure_consistency_pct": 3.0,
    }
    aq012a_threshold = abs(ADAPTIVE_FLIP_MAX_DAILY_DECLINE)  # 默认 0.0
    assert analyzer_config_thresholds["structure_consistency_pct"] == pytest.approx(
        aq012a_threshold
    ), (
        f"结构一致性 ±{analyzer_config_thresholds['structure_consistency_pct']}% "
        f"vs AQ-012A {aq012a_threshold}% —— 严格度不同, 不对称 (d) 现状"
    )


def test_asymmetry_d_documented_in_source() -> None:
    """现状锚定: 结构分析器确实使用 ±3.0% 内联门槛 (防止将来误改后
    本记录失真)。"""
    import inspect

    from alpha_trading_bot.ai import market_structure as ms_module

    source = inspect.getsource(
        ms_module.MarketStructureAnalyzer._generate_trading_advice
    )
    assert "change_percent <= -3.0" in source
    assert "change_percent >= 3.0" in source