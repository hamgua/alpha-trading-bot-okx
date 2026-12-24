"""AQ-014 W4-AI 侧 · AQ-009#11 缓存命中不跳过集成 —— [E] 登记测试。

登记事项 (AQ-009#11): AIClient.get_signal 的缓存命中路径直接返回缓存
信号, **跳过 AISignalIntegrator.process** —— 直调路径会写入的集成语义
字段 (is_high_risk / is_low_opportunity / price_level / 调整项) 在命中
路径缺失, 两条路径在集成/门禁语义上不一致。

本测试按任务书要求:
- 以 xfail 标记 (理由注明 AQ-009#11), 验证"缓存命中路径与直调路径在
  集成/门禁语义上的一致性"当前不成立 → xfail 成立;
- 不发绿灯, 不得使用 xfail_strict 改成通过;
- 不修改生产代码迁就。

全 mock (provider 层打桩), 不联网。
"""

from typing import Any, Dict

import pytest

from alpha_trading_bot.ai.client import AIClient
from alpha_trading_bot.config.models import AIConfig


def _make_client(monkeypatch: pytest.MonkeyPatch) -> AIClient:
    config = AIConfig(
        mode="single",
        default_provider="deepseek",
        api_keys={"deepseek": "test-key"},
    )
    client = AIClient(config=config, api_keys=config.api_keys, enable_cache=True)

    async def fake_call(provider, market_data, api_key, jev_context=None):
        return "buy | confidence: 70%"

    monkeypatch.setattr(client, "_call_ai_with_retry", fake_call)
    return client


def _market_data(price: float = 60000.0) -> Dict[str, Any]:
    return {
        "price": price,
        "technical": {"rsi": 50.0, "atr_percent": 0.002},
        "change_percent": 0.5,
    }


@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#11: 缓存命中路径直接返回缓存信号并跳过 integrator, "
        "直调路径写入的集成语义字段 (is_high_risk/is_low_opportunity/"
        "price_level) 在命中路径缺失, 两路径集成/门禁语义不一致。"
        "当前不成立 → xfail; 不发绿灯, 不得改为 xfail_strict 通过。"
    )
)
@pytest.mark.asyncio
async def test_cache_hit_path_keeps_integration_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[E] 缓存命中不得跳过集成语义: 命中路径应与直调路径产出一致的
    market_data 集成字段。"""
    client = _make_client(monkeypatch)

    # 直调路径 (第一次, 冷缓存): 真实 integrator 处理并写回集成字段
    md_direct = _market_data()
    signal_direct = await client.get_signal(md_direct)

    # 命中路径 (第二次, 相同市场快照键): 应产出同样的集成语义
    md_cached = _market_data()
    signal_cached = await client.get_signal(md_cached)

    assert client.get_last_signal_trace().get("cache_hit") is True, (
        "前置条件: 第二次调用应命中缓存"
    )
    assert signal_cached == signal_direct

    # 一致性断言 (AQ-009#11 修复目标): 命中路径也必须提供集成语义字段
    for key in ("is_high_risk", "is_low_opportunity", "price_level"):
        assert key in md_cached, (
            f"缓存命中路径缺少集成语义字段 {key} (直调路径存在: "
            f"{key in md_direct})"
        )
        assert md_cached[key] == md_direct[key]


@pytest.mark.asyncio
async def test_cache_hit_records_trace_with_cache_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """现状正记录: 命中路径的溯源 trace 带 cache_hit + adjustments 标记,
    final_confidence 写回与直调同口径 (P0-1 已补齐的部分)。"""
    client = _make_client(monkeypatch)
    md = _market_data()
    await client.get_signal(md)
    md2 = _market_data()
    await client.get_signal(md2)

    trace = client.get_last_signal_trace()
    assert trace["cache_hit"] is True
    integrator_trace = trace["integrator"]
    assert integrator_trace["adjustments"] == ["cache_hit"]
    assert md2["final_confidence"] == md["final_confidence"]
    assert md2["ai_final_confidence"] == md["ai_final_confidence"]