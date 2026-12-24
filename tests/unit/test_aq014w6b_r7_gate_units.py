"""AQ-014 W6b 策略合理性包 · R7 门禁边界 (组件级参数化)。

期望依据: W6a 期望表 R7:
- 0.64 拒 / 0.65 过 (≥ 语义) —— 周期级实跑见
  tests/harness_scenarios/test_aq014w6b_standard_scenarios.py;
  本文件覆盖门禁函数本体的参数化边界。
- 放宽双条件 (结构方向一致 + ATR 口径 R/R ≥ 2.0) 缺一不可 → 0.55
  (下限 0.50)。
- adaptive 绝对下限 0.50 —— 见 test_aq014w6b_adaptive_m4_m5.py
  TestAdaptiveConfidenceFloor (DecisionEngine._confidence_gate)。

通用门禁基线常量核对 (W6a 通用门禁基线 vs 代码现状):
开仓 0.65 / 放宽 0.55 (下限 0.50, R/R≥2.0) / 平仓 0.70 /
浮亏态平仓放宽 -0.10 (下限 0.40)。
"""

import pytest

from alpha_trading_bot.config.models import Config, TradingConfig
from alpha_trading_bot.core.bot import TradingBot


def _bot_with(**trading_overrides) -> TradingBot:
    """仅构造 TradingBot (不 initialize, 不触网); 状态目录由 conftest 隔离。"""
    config = Config()
    for key, value in trading_overrides.items():
        setattr(config.trading, key, value)
    return TradingBot(config)


# ======================================================================
# 开仓门禁函数: R/R 感知动态放宽
# ======================================================================


class TestEffectiveOpenGate:
    def test_defaults_match_w6a_baseline(self) -> None:
        cfg = TradingConfig()
        assert cfg.min_confidence_open == 0.65
        assert cfg.gate_relief_rr_min == 2.0
        assert cfg.gate_relief_amount == pytest.approx(0.10)
        assert cfg.gate_relief_floor == 0.50
        assert cfg.min_confidence_close == 0.70
        assert cfg.close_relief_amount == pytest.approx(0.10)
        assert cfg.close_relief_floor == 0.40

    @pytest.mark.parametrize(
        "aligned_rr,expected",
        [
            (0.0, 0.65),  # 无条件 (结构不一致 → 上游传 0) → 基准门禁
            (1.99, 0.65),  # R/R 差 0.01 → 不放宽 (双条件之一缺失)
            (2.0, 0.55),  # R/R 贴线 → 放宽 (≥ 语义)
            (5.0, 0.55),  # 高 R/R → 放宽
        ],
    )
    def test_relief_double_condition(self, aligned_rr: float, expected: float) -> None:
        """放宽双条件: 结构方向一致 (上游仅方向一致时传非零 R/R) +
        ATR 口径 R/R ≥ gate_relief_rr_min。缺一 → 维持 0.65。

        结构一致性条件在 bot._trading_cycle 内联判定
        (market_structure_direction == "long" 才取 long_risk_reward_ratio,
        否则传 0), 本表以 aligned_rr=0 模拟"结构不一致"分支的入参。
        """
        bot = _bot_with()
        assert bot._effective_open_confidence_gate(aligned_rr) == pytest.approx(
            expected
        )

    def test_relief_floor_clamps_at_050(self) -> None:
        """放宽幅度超过下限时钳制在 0.50 (adaptive 绝对下限同源)。"""
        bot = _bot_with(gate_relief_amount=0.20)  # 0.65-0.20=0.45 < 0.50
        assert bot._effective_open_confidence_gate(3.0) == pytest.approx(0.50)

    def test_gate_disabled_returns_zero(self) -> None:
        bot = _bot_with(min_confidence_open=0.0)
        assert bot._effective_open_confidence_gate(0.0) == 0.0
        assert bot._effective_open_confidence_gate(9.0) == 0.0


# ======================================================================
# 平仓门禁: 0.70 + 浮亏态放宽 (仅常量与函数语义; 周期级由 golden/场景包覆盖)
# ======================================================================


class TestCloseGateConstants:
    def test_close_relief_semantics(self) -> None:
        """浮亏态平仓门禁 = max(0.40, 0.70 - 0.10) = 0.60。"""
        cfg = TradingConfig()
        relaxed = max(
            cfg.close_relief_floor, cfg.min_confidence_close - cfg.close_relief_amount
        )
        assert relaxed == pytest.approx(0.60)
        # 下限保护: 极端配置下不得击穿 0.40
        cfg2 = TradingConfig(
            min_confidence_close=0.45, close_relief_amount=0.20
        )
        relaxed2 = max(
            cfg2.close_relief_floor,
            cfg2.min_confidence_close - cfg2.close_relief_amount,
        )
        assert relaxed2 == pytest.approx(0.40)