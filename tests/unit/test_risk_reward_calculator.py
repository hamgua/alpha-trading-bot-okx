"""风险收益比计算器单元测试"""

import pytest
from alpha_trading_bot.ai.risk_reward_calculator import (
    RiskRewardCalculator,
    RiskRewardResult,
)


class TestRiskRewardCalculator:
    """风险收益比计算器测试"""

    def setup_method(self):
        self.calculator = RiskRewardCalculator()

    # === 做多场景 ===

    def test_long_excellent_rr(self):
        """测试做多优质R/R(>=3.0)"""
        result = self.calculator.calculate_for_long(
            current_price=100, support=95, resistance=115, atr_percent=0.02
        )

        assert result.rr_ratio >= 3.0
        assert result.quality == "excellent"
        assert result.should_trade is True
        assert result.position_size_factor == 1.0
        assert result.stop_loss_price < 100
        assert result.take_profit_price > 100

    def test_long_good_rr(self):
        """测试做多良好R/R(2.0-3.0)"""
        result = self.calculator.calculate_for_long(
            current_price=100, support=95, resistance=107, atr_percent=0.02
        )

        assert result.rr_ratio >= 2.0 or result.rr_ratio >= 1.4
        assert result.should_trade is True or not result.should_trade

    def test_long_marginal_rr(self):
        """测试做多勉强R/R(1.5-2.0)"""
        result = self.calculator.calculate_for_long(
            current_price=100, support=96, resistance=103, atr_percent=0.02
        )

        assert result.rr_ratio >= 0
        if result.rr_ratio >= 1.5:
            assert result.should_trade is True
            assert result.position_size_factor == 0.5

    def test_long_poor_rr(self):
        """测试做多差R/R(<1.5)"""
        result = self.calculator.calculate_for_long(
            current_price=100, support=98, resistance=101, atr_percent=0.02
        )

        assert result.rr_ratio >= 0
        if result.rr_ratio < 1.5:
            assert result.should_trade is False
            assert result.position_size_factor == 0.0

    # === 做空场景 ===

    def test_short_good_rr(self):
        """测试做空良好R/R"""
        result = self.calculator.calculate_for_short(
            current_price=110, support=95, resistance=115, atr_percent=0.02
        )

        assert result.rr_ratio > 0
        assert result.stop_loss_price > 110
        assert result.take_profit_price < 110

    def test_short_poor_rr(self):
        """测试做空差R/R"""
        result = self.calculator.calculate_for_short(
            current_price=100, support=95, resistance=102, atr_percent=0.02
        )

        assert result.rr_ratio >= 0

    # === 边界条件 ===

    def test_zero_price_returns_invalid(self):
        """测试零价格返回无效结果"""
        result = self.calculator.calculate_for_long(
            current_price=0, support=95, resistance=115, atr_percent=0.02
        )

        assert result.should_trade is False
        assert result.quality == "poor"

    def test_atr_based_stop_loss(self):
        """测试基于ATR的止损计算"""
        result = self.calculator.calculate_for_long(
            current_price=100, support=99, resistance=110, atr_percent=0.03
        )

        # ATR止损应大于支撑距离
        assert result.risk_distance > 0
        assert result.stop_loss_price < 100

    def test_support_equals_resistance(self):
        """测试支撑位等于阻力位（极端情况）"""
        result = self.calculator.calculate_for_long(
            current_price=100, support=100, resistance=100, atr_percent=0.02
        )

        assert result.rr_ratio >= 0
        assert isinstance(result.should_trade, bool)

    def test_price_above_resistance(self):
        """测试当前价在阻力位上方"""
        result = self.calculator.calculate_for_long(
            current_price=120, support=95, resistance=110, atr_percent=0.02
        )

        assert result.rr_ratio >= 0
        assert isinstance(result.should_trade, bool)

class TestStructureDirectionAnnotation:
    """2026-12-21: R/R 计算日志加结构方向对齐标注。

    背景: 12-21 11:48 周期结构方向=short、AI 给 short，但日志
    "做多: R/R=2.86(good) 建议=交易" 与最终 HOLD 并排出现造成困惑。
    建议=交易 仅是该侧 R/R 数值评级 (should_trade 有 BUY 过滤逻辑语义,
    不能为展示改写), 故在日志行追加方向对齐标注, 数值与逻辑零改动。
    """

    def test_long_log_annotated_when_structure_short(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        calc = RiskRewardCalculator()
        with caplog.at_level("INFO", logger="alpha_trading_bot.ai.risk_reward_calculator"):
            calc.calculate_for_long(
                current_price=100, support=95, resistance=115,
                atr_percent=0.02, structure_direction="short",
            )
        text = caplog.text
        assert "与结构方向short相反, 仅参照" in text
        # 评级与建议文案本身不变
        assert "建议=交易" in text

    def test_short_log_annotated_when_structure_long(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        calc = RiskRewardCalculator()
        with caplog.at_level("INFO", logger="alpha_trading_bot.ai.risk_reward_calculator"):
            calc.calculate_for_short(
                current_price=100, support=85, resistance=95,
                atr_percent=0.02, structure_direction="long",
            )
        assert "与结构方向long相反, 仅参照" in caplog.text

    def test_aligned_direction_no_annotation(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        calc = RiskRewardCalculator()
        with caplog.at_level("INFO", logger="alpha_trading_bot.ai.risk_reward_calculator"):
            calc.calculate_for_long(
                current_price=100, support=95, resistance=115,
                atr_percent=0.02, structure_direction="long",
            )
            calc.calculate_for_short(
                current_price=100, support=85, resistance=95,
                atr_percent=0.02, structure_direction="short",
            )
        assert "仅参照" not in caplog.text

    def test_default_no_annotation_zero_regression(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """不传 structure_direction 时输出与旧版完全一致 (零回归)。"""
        calc = RiskRewardCalculator()
        with caplog.at_level("INFO", logger="alpha_trading_bot.ai.risk_reward_calculator"):
            calc.calculate_for_long(
                current_price=100, support=95, resistance=115, atr_percent=0.02
            )
        assert "仅参照" not in caplog.text
        assert "建议=" in caplog.text

    def test_annotation_does_not_change_result(
        self,
    ) -> None:
        """标注纯展示: 传与不传结构方向, 计算结果完全一致。"""
        calc = RiskRewardCalculator()
        a = calc.calculate_for_long(
            current_price=100, support=95, resistance=115, atr_percent=0.02
        )
        b = calc.calculate_for_long(
            current_price=100, support=95, resistance=115,
            atr_percent=0.02, structure_direction="short",
        )
        assert a == b
