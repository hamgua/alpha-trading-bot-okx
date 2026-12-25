"""AQ-017 A: 影子模式——确认趋势衰减语境反事实日志 (零行为变化锁定)。

任务书硬约束:
- 零交易影响: SHADOW_TREND_DECAY_LOG 开启 vs 关闭下, get_signal 集成层
  输出 (final_signal / final_confidence / market_data 写入 / adjustments
  列表) 逐字段一致, 仅多出 [影子] 结构化日志行。
- 影子日志字段完整性: 周期时间、原始置信度、各惩罚项名称与扣减值、
  实际最终置信度、反事实置信度、open/skip 预判、当时价格、回填键。
- 覆盖对象: HighPrice 近高点项与 RSI 项、BTC 高位风险惩罚 (-70% 主导项)。
- candA 口径: HTF bullish + 24h 涨跌 >= +2% + trend_direction up;
  不成立时按约定输出 cand_a=false 且反事实字段为 null。
"""

import json
import logging
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.ai import integrator as integrator_module
from alpha_trading_bot.ai.integrator import AISignalIntegrator
from alpha_trading_bot.ai.integrator_config import (
    IntegrationConfig,
    SignalThresholdsConfig,
)
from alpha_trading_bot.config.thresholds import (
    SHADOW_CAND_A_MIN_CHANGE_PCT,
    SHADOW_OPEN_GATE_CONFIDENCE,
)

SHADOW_PREFIX = "[影子] "

REQUIRED_FIELDS = {
    "schema",
    "cycle_ts",
    "cycle_ts_ms",
    "original_signal",
    "original_confidence",
    "penalties",
    "actual_final_confidence",
    "cand_a",
    "cand_a_conditions",
    "counterfactual_confidence",
    "action_if_released",
    "final_signal",
    "price",
    "backfill_key",
}


def _make_integrator() -> AISignalIntegrator:
    """构造命中 BTC 高位惩罚 + HighPrice RSI/近高点惩罚的集成器。

    - BTC 检测器历史预置低价, 当前价即近期高点 → level=high 且
      distance_to_high < 1% → is_high_risk (无持续下跌语境 ×0.30 = -70%)
    - HighPrice 优化器历史预置贴近当前价 → 接近近期高点项 (-8%)
    - RSI=75 > 高位阈值 70 → RSI 渐进惩罚项
    - 结构分析打桩为 HTF bullish (candA 语境)
    """
    integ = AISignalIntegrator(
        config=IntegrationConfig(
            enable_adaptive_buy=False,
            enable_signal_optimizer=False,
            enable_high_price_filter=True,
            enable_btc_detector=True,
            enable_sustained_decline_detector=False,
        )
    )
    analyzer = MagicMock()
    analyzer.analyze.return_value = SimpleNamespace(
        structure="bullish",
        nearest_support=60000.0,
        nearest_resistance=61500.0,
        risk_reward_ratio=0.0,  # 跳过 R/R 过滤分支, 聚焦必覆盖惩罚项
        suggested_direction="long",
        position_size_factor=1.0,
        htf_structure="bullish",
        htf_note="",
    )
    integ.market_structure_analyzer = analyzer
    integ.btc_detector.price_history = [60000.0, 60500.0, 61000.0]
    integ.high_price_optimizer.price_history = [60800.0] * 12
    return integ


def _market_data(**overrides: Any) -> Dict[str, Any]:
    """candA 语境: HTF bullish + 24h +2.5% + trend up (打桩结构注入)。"""
    data: Dict[str, Any] = {
        "price": 61000.0,
        "high": 61050.0,
        "low": 60000.0,
        "change_percent": 2.5,
        "timestamp": 1770000000000,
        "technical": {
            "rsi": 75.0,
            "trend_direction": "up",
            "trend_strength": 0.3,
            "price_position": 0.5,
            "atr_percent": 0.002,
        },
        "price_history": [60500.0 + i * 20 for i in range(20)],
    }
    data.update(overrides)
    return data


def _run(integ: AISignalIntegrator, md: Dict[str, Any]) -> Tuple[Any, Dict[str, Any]]:
    result = integ.process(md, original_signal="BUY", original_confidence=0.90)
    return result, md


def _shadow_payloads(caplog: Any) -> List[Dict[str, Any]]:
    out = []
    for record in caplog.records:
        msg = record.getMessage()
        if msg.startswith(SHADOW_PREFIX.strip()):
            out.append(json.loads(msg[len(SHADOW_PREFIX) :]))
    return out


def _decision_signature(result: Any, md: Dict[str, Any]) -> Dict[str, Any]:
    """零行为锁定对比快照: 决策输出 + market_data 写入。"""
    return {
        "final_signal": result.final_signal,
        "final_confidence": result.final_confidence,
        "adjustments": list(result.adjustments_made or []),
        "price_level": result.price_level,
        "is_high_risk": result.is_high_risk,
        "is_low_opportunity": result.is_low_opportunity,
        "is_sustained_decline": result.is_sustained_decline,
        "market_data": dict(md),
    }


class TestZeroBehaviorLock:
    """开关开启 vs 关闭: 决策输出逐字段一致, 仅多出影子日志。"""

    def test_switch_on_off_identical_decisions(
        self, monkeypatch: pytest.MonkeyPatch, caplog: Any
    ) -> None:
        md_on = _market_data()
        md_off = _market_data()

        monkeypatch.setattr(integrator_module, "SHADOW_TREND_DECAY_LOG", True)
        with caplog.at_level(logging.INFO):
            result_on, md_on = _run(_make_integrator(), md_on)

        monkeypatch.setattr(integrator_module, "SHADOW_TREND_DECAY_LOG", False)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            result_off, md_off = _run(_make_integrator(), md_off)

        assert _decision_signature(result_on, md_on) == _decision_signature(
            result_off, md_off
        )
        # 仅多出影子日志: 开启时有 [影子] 行, 关闭时零 [影子] 行
        assert _shadow_payloads(caplog) == []

    def test_shadow_on_emits_single_line(
        self, monkeypatch: pytest.MonkeyPatch, caplog: Any
    ) -> None:
        monkeypatch.setattr(integrator_module, "SHADOW_TREND_DECAY_LOG", True)
        with caplog.at_level(logging.INFO):
            _run(_make_integrator(), _market_data())
        payloads = _shadow_payloads(caplog)
        assert len(payloads) == 1


class TestShadowLogFields:
    """影子日志字段完整性 + 必覆盖惩罚项 + 反事实公式。"""

    def test_field_completeness_and_required_penalties(
        self, monkeypatch: pytest.MonkeyPatch, caplog: Any
    ) -> None:
        monkeypatch.setattr(integrator_module, "SHADOW_TREND_DECAY_LOG", True)
        with caplog.at_level(logging.INFO):
            _run(_make_integrator(), _market_data())
        payloads = _shadow_payloads(caplog)
        assert len(payloads) == 1
        payload = payloads[0]

        # 字段完整性
        assert REQUIRED_FIELDS.issubset(payload.keys())
        assert payload["schema"] == "aq017_shadow_v1"
        # 回填键 = 周期时间戳 (market_data timestamp 毫秒 → ISO)
        assert payload["cycle_ts_ms"] == 1770000000000
        assert payload["backfill_key"] == payload["cycle_ts"]
        assert payload["original_confidence"] == pytest.approx(0.90)
        assert payload["price"] == pytest.approx(61000.0)

        # 必覆盖惩罚项: BTC 高位风险惩罚 (主导 -70%) + HighPrice 近高点项 + RSI 项
        names = {p["name"] for p in payload["penalties"]}
        assert "BTC高位风险惩罚" in names
        assert "HighPrice_RSI过高惩罚" in names
        assert "HighPrice接近近期高点惩罚" in names
        btc_penalty = next(
            p for p in payload["penalties"] if p["name"] == "BTC高位风险惩罚"
        )
        # -70% (0.90 → 0.27) 主导压制项必须入影子数据 (策略报告修正点)
        assert btc_penalty["deduction"] == pytest.approx(0.90 - 0.27)

    def test_counterfactual_formula_and_action(
        self, monkeypatch: pytest.MonkeyPatch, caplog: Any
    ) -> None:
        monkeypatch.setattr(integrator_module, "SHADOW_TREND_DECAY_LOG", True)
        with caplog.at_level(logging.INFO):
            _run(_make_integrator(), _market_data())
        payload = _shadow_payloads(caplog)[0]
        thresholds_cfg = SignalThresholdsConfig()

        assert payload["cand_a"] is True
        conds = payload["cand_a_conditions"]
        assert conds["htf_structure"] == "bullish"
        assert conds["change_percent"] >= SHADOW_CAND_A_MIN_CHANGE_PCT
        assert conds["trend_direction"] == "up"

        # 反事实 = 实际置信度 + 0.5 × Σ扣减值 (floor/ceiling clamp 同口径)
        penalty_sum = sum(p["deduction"] for p in payload["penalties"])
        expected = min(
            max(
                payload["actual_final_confidence"] + 0.5 * penalty_sum,
                thresholds_cfg.confidence_floor,
            ),
            thresholds_cfg.confidence_ceiling,
        )
        assert payload["counterfactual_confidence"] == pytest.approx(expected)
        expected_action = (
            "open"
            if payload["counterfactual_confidence"] >= SHADOW_OPEN_GATE_CONFIDENCE
            else "skip"
        )
        assert payload["action_if_released"] == expected_action


class TestCandANotHeld:
    """candA 不成立: 按约定输出 cand_a=false 且反事实字段为 null。"""

    @pytest.mark.parametrize(
        "overrides",
        [
            {"change_percent": 0.5},  # 24h 涨跌 < +2%
            {"change_percent": -3.0},  # 24h 下跌
        ],
    )
    def test_no_counterfactual_fields(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: Any,
        overrides: Dict[str, Any],
    ) -> None:
        monkeypatch.setattr(integrator_module, "SHADOW_TREND_DECAY_LOG", True)
        with caplog.at_level(logging.INFO):
            _run(_make_integrator(), _market_data(**overrides))
        payloads = _shadow_payloads(caplog)
        assert len(payloads) == 1
        payload = payloads[0]
        assert payload["cand_a"] is False
        assert payload["counterfactual_confidence"] is None
        assert payload["action_if_released"] == "n/a"


class TestShadowDisabledIsolation:
    """开关关闭: 不产生任何影子日志 (采集路径 also 不生效)。"""

    def test_no_shadow_lines_when_disabled(
        self, monkeypatch: pytest.MonkeyPatch, caplog: Any
    ) -> None:
        monkeypatch.setattr(integrator_module, "SHADOW_TREND_DECAY_LOG", False)
        with caplog.at_level(logging.INFO):
            _run(_make_integrator(), _market_data())
        assert _shadow_payloads(caplog) == []
        assert not any("影子" in record.getMessage() for record in caplog.records)
