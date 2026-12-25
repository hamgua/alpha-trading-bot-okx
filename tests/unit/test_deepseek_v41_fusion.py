"""AQ-018: 双模型融合路径 (qwen_self_built + deepseek_v41_flash) 打桩单测。

不触网: monkeypatch AIClient._call_ai 返回桩响应。
覆盖: 权重归一化、双 provider 信号进入融合、分歧时 weighted 输出、
P1-1 修复后置信度三态 (正常/解析失败/策略层缺失回退)。
"""

import logging
from typing import Any, Dict, List, Optional

import pytest

from alpha_trading_bot.ai.client import AIClient
from alpha_trading_bot.ai.fusion.weighted import WeightedFusion
from alpha_trading_bot.config.models import AIConfig


class _RecordingStrategy:
    """包装 WeightedFusion, 记录 fuse 入参并透传真实融合结果。"""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []
        self._inner = WeightedFusion()

    def fuse(
        self,
        signals: List[Dict[str, str]],
        weights: Dict[str, float],
        threshold: float,
        *,
        confidences: Optional[Dict[str, float]] = None,
        market_data: Optional[Dict[str, Any]] = None,
    ) -> Any:
        self.calls.append(
            {
                "signals": signals,
                "weights": weights,
                "threshold": threshold,
                "confidences": confidences,
            }
        )
        return self._inner.fuse(
            signals,
            weights,
            threshold,
            confidences=confidences,
            market_data=market_data,
        )


def _make_fusion_client(
    monkeypatch: pytest.MonkeyPatch,
    responses: Dict[str, str],
    *,
    weights: str = "qwen_self_built:0.6,deepseek_v41_flash:0.4",
) -> tuple:
    """构建双模型融合客户端: _call_ai 打桩 + 策略入参记录。"""
    monkeypatch.setenv("AI_MODE", "fusion")
    monkeypatch.setenv("AI_FUSION_PROVIDERS", "qwen_self_built,deepseek_v41_flash")
    monkeypatch.setenv("AI_FUSION_WEIGHTS", weights)
    monkeypatch.setenv("QWEN_SELF_BUILT_API_KEY", "sk-test")
    config = AIConfig.from_env()
    client = AIClient(config=config, api_keys=config.api_keys, enable_cache=False)

    async def fake_call_ai(
        provider: str,
        market_data: Dict[str, Any],
        api_key: str,
        jev_context: Optional[str] = None,
    ) -> str:
        return responses[provider]

    monkeypatch.setattr(client, "_call_ai", fake_call_ai)
    recorder = _RecordingStrategy()
    client._get_fusion_strategy = lambda name: recorder
    return client, recorder


@pytest.mark.asyncio
async def test_dual_provider_signals_enter_fusion_with_normalized_weights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两 provider 信号均进入融合, 权重按 env 配置归一化传入。"""
    client, recorder = _make_fusion_client(
        monkeypatch,
        {
            "qwen_self_built": "buy | confidence: 70%",
            "deepseek_v41_flash": "buy | confidence: 50%",
        },
    )

    signal, confidence = await client._get_fusion_signal({})

    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    # 权重: 0.6/0.4 已归一化
    assert call["weights"] == {
        "qwen_self_built": pytest.approx(0.6),
        "deepseek_v41_flash": pytest.approx(0.4),
    }
    # 两 provider 均入列
    assert {s["provider"] for s in call["signals"]} == {
        "qwen_self_built",
        "deepseek_v41_flash",
    }
    # 置信度: 正常解析态 (0-100 → 0-1)
    assert call["confidences"] == {
        "qwen_self_built": pytest.approx(0.7),
        "deepseek_v41_flash": pytest.approx(0.5),
    }
    # 同向 buy: 加权全票 → buy 1.0
    assert signal == "buy"
    assert confidence == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_fusion_divergence_weighted_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """分歧裁决: qwen buy 0.7×0.6 vs deepseek hold 0.5×0.4 → buy 0.677。"""
    client, _ = _make_fusion_client(
        monkeypatch,
        {
            "qwen_self_built": "buy | confidence: 70%",
            "deepseek_v41_flash": "hold | confidence: 50%",
        },
    )

    signal, confidence = await client._get_fusion_signal({})

    # buy = 0.6*0.7 = 0.42; hold = 0.4*0.5 = 0.20; 归一化 0.42/0.62
    assert signal == "buy"
    assert confidence == pytest.approx(0.42 / 0.62)
    # 0.677 ≥ fusion_threshold 0.6 → is_valid (仅日志, 见 P1-2 分析)
    assert confidence >= 0.6


@pytest.mark.asyncio
async def test_p1_1_parse_failure_defaults_half_before_entering_fusion(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """P1-1 修复: 解析失败置信度先置 0.50 再入列/入 confidences。

    判别点: deepseek_v41_flash 响应 "hold" (无置信度) → 修复后按 0.50 加权,
    buy 归一化 = 0.42/(0.42+0.20) ≈ 0.677; 若仍走 weighted.py 的 0.7 回退
    (旧缺陷) 则为 0.42/0.70 = 0.60 —— 两值可判别。
    """
    client, recorder = _make_fusion_client(
        monkeypatch,
        {
            "qwen_self_built": "buy | confidence: 70%",
            "deepseek_v41_flash": "hold",  # 简单解析 → 置信度 None
        },
    )

    with caplog.at_level(logging.WARNING):
        signal, confidence = await client._get_fusion_signal({})

    call = recorder.calls[0]
    # confidences 字典必须包含解析失败的 provider (旧行为缺失)
    assert call["confidences"] == {
        "qwen_self_built": pytest.approx(0.7),
        "deepseek_v41_flash": pytest.approx(0.5),
    }
    # signals 列表项 confidence 恒非 None
    ds_entry = next(s for s in call["signals"] if s["provider"] == "deepseek_v41_flash")
    assert ds_entry["confidence"] == pytest.approx(0.5)
    # 日志口径与实际一致
    assert "置信度解析失败，使用默认0.50" in caplog.text
    # 实际融合按 0.50 加权 (非 0.7 回退)
    assert signal == "buy"
    assert confidence == pytest.approx(0.42 / 0.62)


@pytest.mark.asyncio
async def test_p1_1_all_parse_failures_use_half(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1 修复: 双方均解析失败时 confidences 全为 0.50 (无缺失键)。"""
    client, recorder = _make_fusion_client(
        monkeypatch,
        {"qwen_self_built": "buy", "deepseek_v41_flash": "hold"},
    )

    signal, confidence = await client._get_fusion_signal({})

    call = recorder.calls[0]
    assert call["confidences"] == {
        "qwen_self_built": pytest.approx(0.5),
        "deepseek_v41_flash": pytest.approx(0.5),
    }
    assert all(s["confidence"] is not None for s in call["signals"])
    # buy = 0.6*0.5 = 0.30; hold = 0.4*0.5 = 0.20 → 0.6
    assert signal == "buy"
    assert confidence == pytest.approx(0.6)


def test_p1_1_weighted_strategy_missing_confidence_fallback_boundary() -> None:
    """边界记录: WeightedFusion 直调且 confidences 缺 provider 时仍按 0.7 回退。

    客户端路径修复后不会再触发该回退 (confidences 恒完整);
    此测试锁定策略层回退语义未被本次修复改动。
    """
    strategy = WeightedFusion()
    signals = [
        {"provider": "a", "signal": "buy", "confidence": None},
        {"provider": "b", "signal": "hold", "confidence": 1.0},
    ]
    result = strategy.fuse(
        signals,
        {"a": 0.5, "b": 0.5},
        0.6,
        confidences={"b": 1.0},  # "a" 缺失 → 0.7 回退
    )
    # buy = 0.5*0.7 = 0.35; hold = 0.5*1.0 = 0.50 → hold 0.588
    # (若回退为 0.5: hold = 0.5/0.75 ≈ 0.667, 可判别)
    assert result.signal == "hold"
    assert result.confidence == pytest.approx(0.5 / 0.85)
