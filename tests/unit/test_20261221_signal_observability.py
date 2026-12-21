"""2026-12-21 信号可观测性 + prompt 调优第一批（建议 1/2/3）

1. LLM 返回的 reason/hold_reason/三向 score 必须可日志观测（原实现丢弃）。
2. 默认 provider（qwen_self_built 等）获得积极性引导；人设去掉"宁缺毋滥"。
3. prompt 做多 R/R 改用执行层同款 ATR 口径（long_risk_reward_ratio），
   结构口径降级为参照行，消除"prompt 6.5 vs 执行层 0.15"的矛盾噪声。
"""

from alpha_trading_bot.ai.prompt_builder import build_prompt
from alpha_trading_bot.ai.response_parser import extract_decision_details


def _market_data(**overrides):
    data = {
        "price": 47000.0,
        "has_position": False,
        "position_side": "none",
        "risk_reward_ratio": 6.54,  # 结构口径（几何伪影风险）
        "long_risk_reward_ratio": 0.61,  # ATR 口径（执行层同款）
        "short_risk_reward_ratio": 0.27,
        "market_structure": "bullish",
        "market_structure_direction": "long",
        "nearest_support": 46300.0,
        "nearest_resistance": 47400.0,
        "position_size_factor": 0.5,
        "technical": {
            "rsi": 55.0,
            "macd": 10.0,
            "macd_histogram": 0.02,
            "adx": 22.0,
            "atr_percent": 0.004,
            "bb_position": 0.55,
            "trend_direction": "up",
            "trend_strength": 0.2,
        },
    }
    data.update(overrides)
    return data


# ============ 1. LLM 决策细节提取与日志 ============


class TestExtractDecisionDetails:
    def test_full_json(self) -> None:
        raw = (
            '{"signal": "hold", "confidence": 58, '
            '"position_action": "wait", "reason": "结构冲突", '
            '"long_score": 40, "short_score": 35, "close_score": 10, '
            '"hold_reason": "等待HTF共振"}'
        )
        d = extract_decision_details(raw)
        assert d["reason"] == "结构冲突"
        assert d["hold_reason"] == "等待HTF共振"
        assert d["position_action"] == "wait"
        assert d["long_score"] == 40
        assert d["short_score"] == 35
        assert d["close_score"] == 10

    def test_markdown_code_block_wrapped(self) -> None:
        raw = '```json\n{"signal": "buy", "confidence": 70, "reason": "突破确认"}\n```'
        d = extract_decision_details(raw)
        assert d["reason"] == "突破确认"

    def test_invalid_response_returns_empty(self) -> None:
        assert extract_decision_details("not json at all") == {}
        assert extract_decision_details("") == {}

    def test_json_without_signal_still_extracts(self) -> None:
        """即使 signal 字段缺失/非法，score/reason 仍应尽力提取（观测优先）。"""
        d = extract_decision_details('{"reason": "r", "long_score": 60}')
        assert d["reason"] == "r"
        assert d["long_score"] == 60


class TestFormatDecisionDetails:
    def test_format_contains_all_fields(self) -> None:
        from alpha_trading_bot.ai.client import format_decision_details

        s = format_decision_details(
            {
                "reason": "等待确认",
                "hold_reason": "R/R不足",
                "position_action": "wait",
                "long_score": 40,
                "short_score": 35,
                "close_score": 10,
            }
        )
        assert "等待确认" in s
        assert "R/R不足" in s
        assert "L=40" in s and "S=35" in s and "C=10" in s

    def test_empty_details_returns_empty_string(self) -> None:
        from alpha_trading_bot.ai.client import format_decision_details

        assert format_decision_details({}) == ""


# ============ 2. 默认 provider 积极性引导 + 人设再平衡 ============


class TestProviderHintAndPersona:
    def test_default_provider_gets_proactive_hint(self) -> None:
        prompt = build_prompt(_market_data(), provider="qwen_self_built")
        assert "果断给出" in prompt

    def test_persona_no_longer_says_ning_que_wu_lan(self) -> None:
        prompt = build_prompt(_market_data(), provider="qwen_self_built")
        assert "宁缺毋滥" not in prompt
        # 风险纪律保留
        assert "风险收益比" in prompt

    def test_kimi_hint_unchanged(self) -> None:
        prompt = build_prompt(_market_data(), provider="kimi")
        assert "【Kimi模式】" in prompt


# ============ 3. R/R 口径统一（执行层 ATR 口径优先） ============


class TestRRAlignment:
    def test_long_rr_prefers_atr_caliber(self) -> None:
        prompt = build_prompt(_market_data(), provider="qwen_self_built")
        # ATR 口径 0.61 作为主展示值（执行层同款）
        assert "做多风险收益比(long R/R): 0.61" in prompt
        # 结构口径降级为参照
        assert "结构参照" in prompt and "6.54" in prompt

    def test_falls_back_to_structure_when_atr_missing(self) -> None:
        data = _market_data()
        data.pop("long_risk_reward_ratio")
        prompt = build_prompt(data, provider="qwen_self_built")
        assert "做多风险收益比(long R/R): 6.54" in prompt

    def test_old_label_compatible_when_no_structure_ref(self) -> None:
        """无 long_risk_reward_ratio 且结构=展示值时不输出参照行（零回归）。"""
        data = _market_data(risk_reward_ratio=0.6)
        data.pop("long_risk_reward_ratio")
        prompt = build_prompt(data, provider="deepseek")
        assert "做多风险收益比(long R/R): 0.60" in prompt
        assert "结构参照" not in prompt
