"""2026-12-21 亏损归因修复: trend_confirmation 翻转的无趋势环境门槛。

事故回放 (logs/alpha-trading-bot-okx.log 2026-12-21 15:03):
- AI 原始 hold 52%, hold_reason 明确: 趋势强度仅0.08属震荡、MACD空头、
  多空R/R均不达标, 等待回踩确认
- [自适应买入] mode=trend_confirmation 仅凭 "连续3上涨, 2/3条件通过"
  (trend_direction=neutral, trend_up 检查失败) 翻转出 can_buy=True 73.33%
- 经 R/R 折扣+封顶后 65.0% 压线过 0.65 门禁 → 开多 45878.4
- 1 小时后市场 -2%, 16:17 止损离场 -0.55%

修复: trend_confirmation 模式新增趋势强度门槛 (默认 ≥0.12)。无趋势
环境 (strength < 门槛) 下 "连续N根15m上涨" 属噪声级信号, 禁止该模式
通过/翻转, 把裁决权交回 AI 与其余模式。
"""

from alpha_trading_bot.ai.adaptive_buy_condition import (
    AdaptiveBuyCondition,
    BuyConditions,
)
from alpha_trading_bot.config.thresholds import (
    TREND_CONFIRM_FLIP_MIN_TREND_STRENGTH,
)


def _incident_market_data(trend_strength: float = 0.08) -> dict:
    """复现 12-21 15:03 周期: 3连阳 + neutral + 趋势强度 0.08。"""
    return {
        "price": 45888.9,
        "technical": {
            "rsi": 36.18,
            "trend_direction": "neutral",
            "trend_strength": trend_strength,
            "atr_percent": 0.0092,
            "bb_position": 0.3,
        },
        # 连续 3 根 15m 上涨 (confirmation_consecutive_up=3)
        "hourly_changes": [0.15, 0.12, 0.10, -0.05, 0.08, -0.02] + [0.0] * 18,
    }


class TestTrendConfirmationEnvironmentGate:
    def test_default_threshold_is_012(self) -> None:
        assert TREND_CONFIRM_FLIP_MIN_TREND_STRENGTH == 0.12

    def test_incident_case_blocked_by_low_trend_strength(self) -> None:
        """事故回放: strength=0.08 < 0.12 → trend_confirmation 不得通过。"""
        cond = AdaptiveBuyCondition()
        result = cond._check_trend_confirmation_mode(_incident_market_data(), 36.18)
        assert result["passed"] is False
        assert "趋势强度" in result["reason"]

    def test_boundary_strength_passes(self) -> None:
        """边界: strength 恰为 0.12 且 trend_direction=up → 通过 (≥ 语义)。"""
        data = _incident_market_data(trend_strength=0.12)
        data["technical"]["trend_direction"] = "up"
        cond = AdaptiveBuyCondition()
        result = cond._check_trend_confirmation_mode(data, 36.18)
        assert result["passed"] is True

    def test_custom_threshold(self) -> None:
        """配置可覆盖: 门槛降到 0.05 时事故数据通过。"""
        cond = AdaptiveBuyCondition(
            conditions=BuyConditions(confirmation_trend_strength_min=0.05)
        )
        result = cond._check_trend_confirmation_mode(_incident_market_data(), 36.18)
        assert result["passed"] is True

    def test_should_buy_not_flipped_in_incident_case(self) -> None:
        """端到端: 事故场景下 can_buy 不得为 True (除非其他模式真通过)。

        注: 其余模式 (regular/breakout/pullback 等) 在 trend_strength=0.08、
        rsi=36 的震荡下跌数据下均不满足各自门槛, can_buy 应为 False。
        """
        cond = AdaptiveBuyCondition()
        result = cond.should_buy(_incident_market_data())
        assert result.can_buy is False

    def test_healthy_trend_still_allowed(self) -> None:
        """健康趋势 (strength=0.25, up) 下模式照常工作 (零回归)。"""
        data = _incident_market_data(trend_strength=0.25)
        data["technical"]["trend_direction"] = "up"
        cond = AdaptiveBuyCondition()
        result = cond._check_trend_confirmation_mode(data, 45.0)
        assert result["passed"] is True
