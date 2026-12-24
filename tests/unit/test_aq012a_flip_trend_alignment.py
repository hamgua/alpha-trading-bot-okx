"""AQ-012A: 技术翻转 (HOLD→BUY) 趋势对齐门禁。

事故回放 (2026-12-21 19:33, 运行期证据):
- 24h 跌幅 -3.24% 的下跌日, AI HOLD 58% 经 trend_confirmation 技术翻转
  (置信度 73.33%, adaptive_buy_condition 3 条件通过 2 个、失败项恰为
  trend_up) 翻转为 BUY
- 市场结构侧已识别 "long 建议与 24h 趋势冲突" 并降级方向为 none、
  仓位系数 0.00, 但翻转路径不参考结构方向, 以模式系数 1.00 全仓开多
- 最终 -0.59% 亏损离场; 技术翻转封顶 0.65 与开仓门禁 0.65 相等,
  贴线必过, 置信度封顶拦不住此类逆势翻转

修复: integrator 翻转段新增趋势对齐门禁 (方案 a: 直接禁止翻转):
- 24h 涨跌为负 (低于 -ADAPTIVE_FLIP_MAX_DAILY_DECLINE, 默认 0) → 禁止
- 市场结构方向 short 或因冲突降级为 none → 禁止
- 极端超卖 (RSI(1h)≤10) + oversold_rebound 抄底通道豁免
- ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED=false 可整体关闭
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.ai import integrator as integrator_module
from alpha_trading_bot.ai.adaptive_buy_condition import AdaptiveBuyCondition
from alpha_trading_bot.ai.integrator import AISignalIntegrator
from alpha_trading_bot.ai.integrator_config import IntegrationConfig
from alpha_trading_bot.config.thresholds import (
    ADAPTIVE_FLIP_MAX_DAILY_DECLINE,
    ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED,
)


def _make_integrator(
    mode: str = "trend_confirmation",
    confidence: float = 0.7333,
    can_buy: bool = True,
) -> AISignalIntegrator:
    """构造仅启用 AdaptiveBuy 的集成器, 自适应买入结果打桩。"""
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
        can_buy=can_buy,
        mode=mode,
        confidence=confidence,
    )
    return integ


def _stub_structure(integ: AISignalIntegrator, direction: str, note: str = "") -> None:
    """用桩替换市场结构分析, 隔离测试结构方向子门禁。"""
    analyzer = MagicMock()
    analyzer.analyze.return_value = SimpleNamespace(
        structure="bearish" if direction == "short" else "sideways",
        nearest_support=0.0,
        nearest_resistance=0.0,
        risk_reward_ratio=0.0,
        suggested_direction=direction,
        position_size_factor=0.0,
        htf_structure="unknown",
        htf_note=note,
    )
    integ.market_structure_analyzer = analyzer


def _incident_market_data(change_percent=-3.24, price: float = 45900.0) -> dict:
    """复现 12-21 19:33 周期: 24h -3.24% + neutral 趋势 + 3 连阳。"""
    data = {
        "price": price,
        "technical": {
            "rsi": 36.18,
            "trend_direction": "neutral",
            "trend_strength": 0.30,
            "atr_percent": 0.0092,
        },
        # 连续 3 根 15m 上涨 (confirmation_consecutive_up=3)
        "hourly_changes": [0.15, 0.12, 0.10, -0.05, 0.08, -0.02] + [0.0] * 18,
        "price_history": [price + i * 10 for i in range(20)],
    }
    if change_percent is not None:
        data["change_percent"] = change_percent
    return data


@pytest.fixture()
def relief_band_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """打开犹豫带放宽 (生产 .env 现状): 允许技术买入在 AI HOLD 55-65%
    犹豫带翻转, 复现 12-21 19:33 事故时 HOLD 58% 仍可翻转的前提。"""
    monkeypatch.setattr(integrator_module, "ADAPTIVE_BUY_RELIEF_ENABLED", True)
    monkeypatch.setattr(
        integrator_module, "ADAPTIVE_BUY_RELIEF_MIN_BUY_CONFIDENCE", 0.70
    )
    monkeypatch.setattr(
        integrator_module, "ADAPTIVE_BUY_RELIEF_MAX_HOLD_CONFIDENCE", 0.65
    )


@pytest.fixture()
def gate_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """门禁常量取代码默认值 (与运行环境变量解耦, 保证测试确定性)。"""
    monkeypatch.setattr(
        integrator_module, "ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED", True
    )
    monkeypatch.setattr(integrator_module, "ADAPTIVE_FLIP_MAX_DAILY_DECLINE", 0.0)


class TestConfigDefaults:
    def test_gate_enabled_by_default(self) -> None:
        assert ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED is True

    def test_default_decline_threshold_is_zero(self) -> None:
        assert ADAPTIVE_FLIP_MAX_DAILY_DECLINE == 0.0


class TestIncidentReplay:
    """12-21 19:33 事故场景: 24h 下跌 + 技术买入条件 2/3 通过 → 不翻转。"""

    def test_incident_mode_passes_2_of_3_with_trend_up_failed(self) -> None:
        """前提复现: trend_confirmation 2/3 通过且失败项恰为 trend_up。"""
        cond = AdaptiveBuyCondition()
        result = cond._check_trend_confirmation_mode(_incident_market_data(), 36.18)
        assert result["passed"] is True
        assert result["checks"]["trend_up"] is False
        assert sum(1 for v in result["checks"].values() if v) == 2

    def test_incident_not_flipped_to_buy(
        self, relief_band_enabled, gate_defaults
    ) -> None:
        """事故回放: 24h -3.24% + AI HOLD 58% (犹豫带放宽可翻转) →
        趋势对齐门禁拦截, 不再翻转为 BUY。"""
        integ = _make_integrator()
        result = integ.process(
            _incident_market_data(), original_signal="hold", original_confidence=0.58
        )
        assert result.final_signal != "BUY"
        assert result.final_signal == "HOLD"
        assert any("趋势对齐门禁" in a for a in result.adjustments_made)

    def test_incident_end_to_end_real_adaptive_condition(
        self, relief_band_enabled, gate_defaults
    ) -> None:
        """端到端: 真实 AdaptiveBuyCondition (非打桩) 在事故数据下
        can_buy=True, 但 integrator 不得翻转为 BUY。"""
        integ = AISignalIntegrator(
            config=IntegrationConfig(
                enable_adaptive_buy=True,
                enable_signal_optimizer=False,
                enable_high_price_filter=False,
                enable_btc_detector=False,
                enable_sustained_decline_detector=False,
            )
        )
        buy_result = integ.adaptive_buy.should_buy(market_data=_incident_market_data())
        assert buy_result.can_buy is True

        result = integ.process(
            _incident_market_data(), original_signal="hold", original_confidence=0.58
        )
        assert result.final_signal != "BUY"

    def test_extreme_oversold_rebound_exempted(
        self, relief_band_enabled, gate_defaults
    ) -> None:
        """极端超卖豁免: RSI(1h)≤10 + oversold_rebound 抄底通道保留翻转
        (自带 1h 动量守卫/每日上限/半仓兜底)。"""
        integ = _make_integrator(mode="oversold_rebound", confidence=0.53)
        data = _incident_market_data()
        data["technical"] = {"rsi": 5.9, "atr_percent": 0.0124}
        result = integ.process(data, original_signal="hold", original_confidence=0.62)
        assert result.final_signal == "BUY"


class TestTrendAlignmentGate:
    def test_24h_decline_blocks_flip(self, gate_defaults) -> None:
        """24h 负涨跌 → 禁止翻转 (AI 模糊 HOLD 40%)。"""
        integ = _make_integrator()
        result = integ.process(
            _incident_market_data(change_percent=-0.01),
            original_signal="hold",
            original_confidence=0.40,
        )
        assert result.final_signal == "HOLD"

    def test_positive_24h_change_allows_flip(self, gate_defaults) -> None:
        """回归: 24h 上涨日正常趋势翻转不受影响。"""
        integ = _make_integrator()
        data = _incident_market_data(change_percent=2.5)
        data["technical"]["trend_direction"] = "up"
        result = integ.process(data, original_signal="hold", original_confidence=0.40)
        assert result.final_signal == "BUY"

    def test_missing_change_percent_not_blocked(self, gate_defaults) -> None:
        """零回归: change_percent 缺失 (未知) 时子门禁 1 不启用。"""
        integ = _make_integrator()
        result = integ.process(
            _incident_market_data(change_percent=None),
            original_signal="hold",
            original_confidence=0.40,
        )
        assert result.final_signal == "BUY"

    def test_structure_short_conflict_blocks_flip(self, gate_defaults) -> None:
        """结构方向 short 与开多冲突 → 禁止翻转 (24h 为正也拦)。"""
        integ = _make_integrator()
        _stub_structure(integ, direction="short")
        result = integ.process(
            _incident_market_data(change_percent=1.0),
            original_signal="hold",
            original_confidence=0.40,
        )
        assert result.final_signal == "HOLD"
        assert any("趋势对齐门禁" in a for a in result.adjustments_made)

    def test_structure_conflict_downgrade_blocks_flip(self, gate_defaults) -> None:
        """结构方向因冲突 (HTF/24h) 降级为 none → 禁止翻转。"""
        integ = _make_integrator()
        _stub_structure(
            integ,
            direction="none",
            note="1h=bullish 与 4h=bearish 冲突, 方向已降级",
        )
        result = integ.process(
            _incident_market_data(change_percent=1.0),
            original_signal="hold",
            original_confidence=0.40,
        )
        assert result.final_signal == "HOLD"

    def test_structure_none_without_conflict_allows_flip(self, gate_defaults) -> None:
        """良性 none (无冲突降级注记, 如 R/R 不足观望) 不拦截。"""
        integ = _make_integrator()
        _stub_structure(integ, direction="none", note="")
        result = integ.process(
            _incident_market_data(change_percent=1.0),
            original_signal="hold",
            original_confidence=0.40,
        )
        assert result.final_signal == "BUY"

    def test_gate_disabled_via_config(self, monkeypatch) -> None:
        """逃生门: ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED=false 关闭门禁,
        24h 下跌日恢复旧行为 (可翻转)。"""
        monkeypatch.setattr(
            integrator_module, "ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED", False
        )
        integ = _make_integrator()
        result = integ.process(
            _incident_market_data(change_percent=-3.24),
            original_signal="hold",
            original_confidence=0.40,
        )
        assert result.final_signal == "BUY"

    def test_decline_threshold_config_relaxes_gate(
        self, monkeypatch, gate_defaults
    ) -> None:
        """阈值配置: ADAPTIVE_FLIP_MAX_DAILY_DECLINE=1.0 时, 浅跌 -0.5%
        放行, 深跌 -1.5% 仍拦截。"""
        monkeypatch.setattr(integrator_module, "ADAPTIVE_FLIP_MAX_DAILY_DECLINE", 1.0)

        integ = _make_integrator()
        shallow = integ.process(
            _incident_market_data(change_percent=-0.5),
            original_signal="hold",
            original_confidence=0.40,
        )
        assert shallow.final_signal == "BUY"

        integ2 = _make_integrator()
        deep = integ2.process(
            _incident_market_data(change_percent=-1.5),
            original_signal="hold",
            original_confidence=0.40,
        )
        assert deep.final_signal == "HOLD"

    def test_sell_never_flipped_by_gate_path(self, gate_defaults) -> None:
        """硬约束不变: SELL 永不翻转为 BUY (门禁不削弱既有守卫)。"""
        integ = _make_integrator(confidence=0.9)
        result = integ.process(
            _incident_market_data(change_percent=2.0),
            original_signal="sell",
            original_confidence=0.90,
        )
        assert result.final_signal != "BUY"
