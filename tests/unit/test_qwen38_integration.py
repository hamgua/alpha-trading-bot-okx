"""qwen38 (自建 ninfer 服务, 当前模型 qwen4-35b-a3b-fp8) 接入与契约测试。

2026-12-07 更新渠道地址，旧 qwen38 标识继续作为别名兼容。
API key 环境变量 QWEN38_API_KEY → QWEN_SELF_BUILT_API_KEY (旧名兼容回退)。
"""

import pytest

from alpha_trading_bot.ai.client import AIClient
from alpha_trading_bot.ai.providers import get_provider_config
from alpha_trading_bot.ai.response_parser import parse_response
from alpha_trading_bot.config.models import AIConfig, resolve_provider


def test_provider_registry_contains_qwen38() -> None:
    """自建渠道使用当前地址，旧提供商名称必须保持别名兼容。"""
    config = get_provider_config("qwen_self_built")
    assert config["base_url"] == (
        "https://test-models.xxfcloud.com/v1/chat/completions"
    )
    assert get_provider_config("qwen38") == config
    assert config["model"] == "qwen4-35b-a3b-fp8"


def test_ai_config_includes_qwen38_provider() -> None:
    """AIConfig 的合法 provider 列表必须包含 qwen38。"""
    assert "qwen_self_built" in AIConfig.VALID_PROVIDERS


def test_qwen38_api_key_defaults_to_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新旧环境变量均未配置时默认占位 sk-anything。"""
    monkeypatch.delenv("QWEN_SELF_BUILT_API_KEY", raising=False)
    monkeypatch.delenv("QWEN38_API_KEY", raising=False)

    config = AIConfig.from_env()

    assert config.api_keys["qwen_self_built"] == "sk-anything"


def test_qwen38_api_key_self_built_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-12-04: QWEN_SELF_BUILT_API_KEY (自建服务命名) 优先生效。"""
    monkeypatch.setenv("QWEN_SELF_BUILT_API_KEY", "sk-ninfer")
    monkeypatch.setenv("QWEN38_API_KEY", "sk-old")

    config = AIConfig.from_env()

    assert config.api_keys["qwen_self_built"] == "sk-ninfer"


def test_qwen38_api_key_legacy_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧名 QWEN38_API_KEY 兼容回退 (存量部署零改动)。"""
    monkeypatch.delenv("QWEN_SELF_BUILT_API_KEY", raising=False)
    monkeypatch.setenv("QWEN38_API_KEY", "sk-custom")

    config = AIConfig.from_env()

    assert config.api_keys["qwen_self_built"] == "sk-custom"


def test_ai_config_accepts_qwen38_in_fusion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """qwen38 可作为 fusion provider 参与并自动补齐权重。"""
    monkeypatch.setenv("AI_MODE", "fusion")
    monkeypatch.setenv("AI_FUSION_PROVIDERS", "qwen_self_built,kimi")
    monkeypatch.setenv("AI_FUSION_WEIGHTS", "qwen_self_built:0.7")
    monkeypatch.setenv("QWEN_SELF_BUILT_API_KEY", "sk-anything")

    config = AIConfig.from_env()

    assert not config.validate()
    assert set(config.fusion_weights.keys()) == {"qwen_self_built", "kimi"}
    assert pytest.approx(sum(config.fusion_weights.values()), abs=1e-6) == 1.0


def test_qwen38_timeout_mapping() -> None:
    """qwen38 推理模型需要独立的超时映射。"""
    config = AIConfig(
        mode="single",
        default_provider="qwen_self_built",
        api_keys={"qwen_self_built": "k"},
    )
    client = AIClient(config=config, api_keys=config.api_keys)
    timeout = client._get_timeout_config("qwen_self_built")
    assert timeout.total == 45  # 2026-12-03 ⑦: 90→45s (超时重试总预算控制)


@pytest.mark.asyncio
async def test_single_mode_routes_to_qwen38(monkeypatch: pytest.MonkeyPatch) -> None:
    """single 模式下默认 provider=qwen_self_built 时必须路由到 qwen_self_built。"""
    config = AIConfig(
        mode="single",
        default_provider="qwen_self_built",
        api_keys={"qwen_self_built": "k"},
    )
    client = AIClient(config=config, api_keys=config.api_keys, enable_cache=False)

    calls = {"provider": ""}

    async def fake_call(
        provider: str, market_data: dict, api_key: str, jev_context=None
    ) -> str:
        calls["provider"] = provider
        return '{"signal": "buy", "confidence": 0.72}'

    monkeypatch.setattr(client, "_call_ai_with_retry", fake_call)

    signal, confidence = await client._get_single_signal({"technical": {"rsi": 45}})
    assert calls["provider"] == "qwen_self_built"
    assert signal == "buy"
    assert confidence == pytest.approx(0.72)


def test_qwen38_json_output_parses() -> None:
    """实测 ninfer 服务返回的标准 JSON 输出应可被解析。"""
    signal, confidence = parse_response('{"signal":"buy","confidence":62}')
    assert signal == "buy"
    assert confidence == 62


@pytest.mark.asyncio
async def test_qwen38_reasoning_fallback_extracts_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """qwen_self_built 思考模式下 content 为空时应从 reasoning_content 提取信号。"""
    import aiohttp

    config = AIConfig(
        mode="single",
        default_provider="qwen_self_built",
        api_keys={"qwen_self_built": "sk-anything"},
    )
    client = AIClient(config=config, api_keys=config.api_keys, enable_cache=False)

    payload = {
        "choices": [
            {
                "finish_reason": "length",
                "message": {
                    "content": "",
                    "reasoning_content": (
                        "...推理链... Final decision: Signal buy with moderate confidence."
                    ),
                    "role": "assistant",
                },
            }
        ],
        "usage": {
            "completion_tokens": 3000,
            "completion_tokens_details": {"reasoning_tokens": 2990},
            "prompt_tokens": 119,
            "total_tokens": 3109,
        },
    }

    class _FakeResponse:
        status = 200

        async def text(self) -> str:
            return ""

        async def json(self) -> dict:
            return payload

        async def __aenter__(self) -> "_FakeResponse":
            return self

        async def __aexit__(self, *args) -> None:
            return None

    class _FakeSession:
        def post(self, *args, **kwargs) -> "_FakeResponse":
            return _FakeResponse()

        async def __aenter__(self) -> "_FakeSession":
            return self

        async def __aexit__(self, *args) -> None:
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: _FakeSession())

    content = await client._call_ai(
        "qwen_self_built", {"technical": {"rsi": 45}}, "sk-anything"
    )

    # reasoning_content 尾部信号提取兜底生效
    assert "buy" in content.lower()
    metrics = client.get_metrics()
    assert metrics["max_tokens_truncated"] >= 1
    assert metrics["reasoning_fallback_hits"] >= 1


# ==================== 旧 ID qwen38 别名兼容 (2026-12-05 渠道化更名) ====================


def test_provider_alias_qwen38_resolves_to_self_built() -> None:
    """旧 ID qwen38 走别名解析到 qwen_self_built (存量部署零改动)。"""
    assert resolve_provider("qwen38") == "qwen_self_built"
    assert resolve_provider("kimi") == "kimi"
    assert get_provider_config("qwen38") is get_provider_config("qwen_self_built")


def test_from_env_normalizes_legacy_default_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """存量 .env 的 AI_DEFAULT_PROVIDER=qwen38 → from_env 归一化为新 ID。"""
    monkeypatch.setenv("AI_DEFAULT_PROVIDER", "qwen38")
    config = AIConfig.from_env()
    assert config.default_provider == "qwen_self_built"
    assert "qwen_self_built" in config.api_keys
    assert not config.validate()


def test_from_env_normalizes_legacy_fusion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """存量 AI_FUSION_PROVIDERS/WEIGHTS=qwen38 → 提供商与权重键均归一化。"""
    monkeypatch.setenv("AI_MODE", "fusion")
    monkeypatch.setenv("AI_FUSION_PROVIDERS", "qwen38,kimi")
    monkeypatch.setenv("AI_FUSION_WEIGHTS", "qwen38:0.7")
    config = AIConfig.from_env()
    assert set(config.fusion_providers) == {"qwen_self_built", "kimi"}
    assert set(config.fusion_weights.keys()) == {"qwen_self_built", "kimi"}


def test_qwen_self_built_timeout_mapping_alias() -> None:
    """超时/max_tokens 映射对新旧 ID 均生效 (别名防御)。"""
    config = AIConfig(
        mode="single",
        default_provider="qwen_self_built",
        api_keys={"qwen_self_built": "k"},
    )
    client = AIClient(config=config, api_keys=config.api_keys)
    assert client._get_timeout_config("qwen38").total == 45
    assert client._get_timeout_config("qwen_self_built").total == 45
    assert client._reasoning_max_tokens("qwen38") == 8000
    assert client._reasoning_max_tokens("qwen_self_built") == 8000


@pytest.mark.asyncio
async def test_single_mode_routes_legacy_id_to_self_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧 ID 直接构造的 AIConfig 在客户端入口归一化后路由到新 ID。"""
    config = AIConfig(
        mode="single",
        default_provider="qwen38",
        api_keys={"qwen_self_built": "k"},
    )
    client = AIClient(config=config, api_keys=config.api_keys, enable_cache=False)

    calls = {"provider": ""}

    async def fake_call(
        provider: str, market_data: dict, api_key: str, jev_context=None
    ) -> str:
        calls["provider"] = provider
        return '{"signal": "buy", "confidence": 0.72}'

    monkeypatch.setattr(client, "_call_ai_with_retry", fake_call)

    signal, confidence = await client._get_single_signal({"technical": {"rsi": 45}})
    assert calls["provider"] == "qwen_self_built"
    assert signal == "buy"
