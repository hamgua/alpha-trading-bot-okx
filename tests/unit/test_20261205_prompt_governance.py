# -*- coding: utf-8 -*-
"""Prompt 统一治理 (2026-12-05) + 提供商展示名测试。

背景: qwen3.8-27b → qwen4-35b-a3b-fp8 换模型, prompt 存在多处自相矛盾
(暴跌阈值 -2% vs -2.5%、"R/R<2:1 不做" vs 追加场景不提 R/R、"HOLD 必须
25-65" vs "才能高于60") 与整段重复 (超卖反弹模式 ×2)。指令遵循更强的
新模型会在矛盾指令间摇摆, 故统一口径 + 参数化 (env 可覆盖)。
"""

import pytest

from alpha_trading_bot.ai.client import AIClient
from alpha_trading_bot.ai.prompt_builder import (
    PromptBuilder,
    PromptConfig,
    build_prompt,
)
from alpha_trading_bot.ai.providers import get_provider_config
from alpha_trading_bot.config.models import AIConfig


def _market_data():
    return {
        "price": 60000.0,
        "has_position": False,
        "position_side": "",
        "risk_reward_ratio": 1.8,
        "short_risk_reward_ratio": 1.2,
        "market_structure": "bullish",
        "market_structure_direction": "long",
        "nearest_support": 59000.0,
        "nearest_resistance": 61500.0,
        "position_size_factor": 0.5,
        "technical": {
            "rsi": 45.0,
            "macd": 5.0,
            "macd_histogram": 0.01,
            "adx": 22.0,
            "atr_percent": 0.004,
            "bb_position": 0.4,
            "trend_direction": "up",
            "trend_strength": 0.3,
        },
    }


# ==================== 1. 暴跌/抄底阈值矛盾统一 ====================


def test_crash_threshold_unified() -> None:
    """暴跌保护线统一为 "1h 跌幅超过 2%" (买入/超卖反弹/风控三处同口径)。"""
    prompt = build_prompt(_market_data())
    assert "1h 跌幅超过 2%" in prompt
    # 旧的矛盾表述全部移除
    assert "-2.5%" not in prompt
    assert "1小时跌幅 > -2%" not in prompt
    assert "1小时跌幅 < -2.5%" not in prompt


def test_oversold_rebound_window_unified() -> None:
    """超卖反弹触发窗口统一为 1.5%~2% (原 -1.5%~-2.5% 与暴跌保护线重叠矛盾)。"""
    prompt = build_prompt(_market_data())
    assert "1.5% ~ 2%" in prompt
    assert "超跌买入" in prompt
    assert "跌幅超过 2% 按暴跌保护处理" in prompt


# ==================== 2. 重复段落删除 ====================


def test_duplicate_oversold_block_removed() -> None:
    """文末重复的【超卖反弹模式】块已删除, 独有约束并入第 2 节。"""
    prompt = build_prompt(_market_data())
    assert "【超卖反弹模式】" not in prompt
    # 独有约束 (趋势非 down 才有效) 保留在第 2 节
    assert '仅在趋势不为 "down" 时有效' in prompt


# ==================== 3. HOLD 置信度规则歧义消除 ====================


def test_hold_confidence_rule_explicit() -> None:
    """HOLD 置信度规则改为明确数学区间 (原 "必须 25-65" vs "才能高于60" 矛盾)。"""
    prompt = build_prompt(_market_data())
    assert "HOLD 置信度必须在 25-65 的整数区间" in prompt
    assert "(65, 70]" in prompt
    assert "禁止高于 70" in prompt
    # 旧矛盾表述移除
    assert "HOLD 才能高于60" not in prompt


def test_confidence_range_line_parameterized() -> None:
    """置信度范围行使用集中化常量渲染。"""
    prompt = build_prompt(_market_data())
    assert "BUY/SHORT 50%-90%" in prompt
    assert "HOLD 25%-65%" in prompt
    assert "例外情形最高 70%" in prompt


# ==================== 4. R/R 门禁口径统一 ====================


def test_rr_gate_unified() -> None:
    """R/R 引导门禁统一为 1.5:1 (原三处 "2:1" 与追加场景不提 R/R 冲突)。"""
    prompt = build_prompt(_market_data())
    assert "R/R < 1.5:1 的交易不做" in prompt
    assert "潜在收益/风险 < 1.5:1 时不出BUY/SHORT信号" in prompt
    assert "潜在收益必须是风险的1.5倍以上" in prompt
    assert "2:1 时不出BUY" not in prompt
    # 追加场景明确受 R/R 门禁约束; 高潮顶专属 2.5 保留
    assert "同样受 R/R 门禁约束" in prompt
    assert "做空R/R >= 2.5" in prompt


# ==================== 5. 置信度带参数化 (env 可覆盖) ====================


def test_confidence_band_configurable() -> None:
    """PromptConfig 字段可覆盖置信度带渲染 (调带不改代码)。"""
    original = PromptBuilder._config
    try:
        PromptBuilder.set_config(
            PromptConfig(hold_conf_max=60, hold_conf_exception_max=68)
        )
        prompt = build_prompt(_market_data())
        assert "HOLD 置信度必须在 25-60 的整数区间" in prompt
        assert "(60, 68]" in prompt
    finally:
        PromptBuilder._config = original


def test_rr_gate_configurable() -> None:
    """R/R 引导值可配置渲染。"""
    original = PromptBuilder._config
    try:
        PromptBuilder.set_config(PromptConfig(rr_gate_min=2.0))
        prompt = build_prompt(_market_data())
        assert "R/R < 2.0:1 的交易不做" in prompt
    finally:
        PromptBuilder._config = original


# ==================== 6. 提供商展示名与日志标识 ====================


def test_qwen38_display_name() -> None:
    """qwen38 注册 display_name = 部署标识:模型名。"""
    config = get_provider_config("qwen38")
    assert config["display_name"] == "QWEN_SELF_BUILT:qwen4-35b-a3b-fp8"
    assert config["model"] == "qwen4-35b-a3b-fp8"


def test_provider_label_channel_only() -> None:
    """有 display_name 只显示渠道标识 (不再前缀历史 provider ID qwen38)。"""
    assert AIClient._provider_label("qwen38") == ("QWEN_SELF_BUILT:qwen4-35b-a3b-fp8")
    # 无 display_name 的提供商原样返回
    assert AIClient._provider_label("kimi") == "kimi"
    assert AIClient._provider_label("nonexistent_provider") == ("nonexistent_provider")


# ==================== max_tokens 环境变量覆盖 ====================


def _make_client() -> AIClient:
    config = AIConfig(
        mode="single", default_provider="qwen38", api_keys={"qwen38": "k"}
    )
    return AIClient(config=config, api_keys=config.api_keys, enable_cache=False)


def test_reasoning_max_tokens_default_and_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AI_MAX_TOKENS_{PROVIDER} 覆盖生效; 非法值回退默认; 未配置提供商=0。"""
    client = _make_client()
    monkeypatch.delenv("AI_MAX_TOKENS_QWEN_SELF_BUILT", raising=False)
    assert client._reasoning_max_tokens("qwen38") == 8000
    monkeypatch.setenv("AI_MAX_TOKENS_QWEN_SELF_BUILT", "12000")
    assert client._reasoning_max_tokens("qwen38") == 12000
    monkeypatch.setenv("AI_MAX_TOKENS_QWEN_SELF_BUILT", "not-a-number")
    assert client._reasoning_max_tokens("qwen38") == 8000
    assert client._reasoning_max_tokens("kimi") == 0
