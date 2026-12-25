"""AQ-018: deepseek-v41-flash-unbound 接入与配置契约测试。

新模型 deepseek-v41-flash-unbound 部署在与 qwen_self_built 相同的自建端点
(test-models.xxfcloud.com/v1)，API key 复用 QWEN_SELF_BUILT_API_KEY/QWEN38_API_KEY
链（所有者明确 "apikey 不变"，不新增密钥项）。
"""

import pytest

from alpha_trading_bot.ai.client import AIClient
from alpha_trading_bot.ai.providers import PROVIDERS, get_provider_config
from alpha_trading_bot.config.models import AIConfig, resolve_provider

SELF_BUILT_URL = "https://test-models.xxfcloud.com/v1/chat/completions"


def test_provider_registry_contains_deepseek_v41_flash() -> None:
    """新 provider 必须注册且复用自建端点。"""
    config = get_provider_config("deepseek_v41_flash")
    assert config["base_url"] == SELF_BUILT_URL
    assert config["model"] == "deepseek-v41-flash-unbound"
    # display_name 风格与 qwen_self_built 对齐 (渠道:模型)
    assert config["display_name"] == "DEEPSEEK_V41_FLASH:deepseek-v41-flash-unbound"
    # 与 qwen_self_built 同端点不同模型
    assert config["base_url"] == PROVIDERS["qwen_self_built"]["base_url"]
    assert config["model"] != PROVIDERS["qwen_self_built"]["model"]


def test_valid_providers_contains_deepseek_v41_flash() -> None:
    """AIConfig 的合法 provider 列表必须包含新 ID。"""
    assert "deepseek_v41_flash" in AIConfig.VALID_PROVIDERS


def test_resolve_provider_passthrough_for_new_id() -> None:
    """新 ID 无历史别名，resolve_provider 原样返回。"""
    assert resolve_provider("deepseek_v41_flash") == "deepseek_v41_flash"
    # 不与既有 deepseek / deepseek-v4 系 ID 冲突
    assert resolve_provider("deepseek") == "deepseek"


def test_deepseek_v41_api_key_defaults_to_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """三个环境变量均未配置时与 qwen_self_built 同样回退占位 sk-anything。"""
    monkeypatch.delenv("QWEN_SELF_BUILT_API_KEY", raising=False)
    monkeypatch.delenv("QWEN38_API_KEY", raising=False)

    config = AIConfig.from_env()

    assert config.api_keys["deepseek_v41_flash"] == "sk-anything"


def test_deepseek_v41_api_key_reuses_self_built_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """所有者需求 "apikey 不变": 新 provider 默认取 QWEN_SELF_BUILT_API_KEY。"""
    monkeypatch.setenv("QWEN_SELF_BUILT_API_KEY", "sk-shared")
    monkeypatch.delenv("QWEN38_API_KEY", raising=False)

    config = AIConfig.from_env()

    assert config.api_keys["deepseek_v41_flash"] == "sk-shared"
    assert config.api_keys["deepseek_v41_flash"] == config.api_keys["qwen_self_built"]


def test_deepseek_v41_api_key_legacy_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧名 QWEN38_API_KEY 兼容回退链对新 provider 同样生效。"""
    monkeypatch.delenv("QWEN_SELF_BUILT_API_KEY", raising=False)
    monkeypatch.setenv("QWEN38_API_KEY", "sk-old")

    config = AIConfig.from_env()

    assert config.api_keys["deepseek_v41_flash"] == "sk-old"


def test_fusion_with_deepseek_v41_flash_passes_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """双模型融合 env 组合可通过配置校验且权重归一化。"""
    monkeypatch.setenv("AI_MODE", "fusion")
    monkeypatch.setenv("AI_FUSION_PROVIDERS", "qwen_self_built,deepseek_v41_flash")
    monkeypatch.setenv(
        "AI_FUSION_WEIGHTS", "qwen_self_built:0.6,deepseek_v41_flash:0.4"
    )
    monkeypatch.setenv("QWEN_SELF_BUILT_API_KEY", "sk-anything")

    config = AIConfig.from_env()

    assert not config.validate()
    assert config.fusion_providers == ["qwen_self_built", "deepseek_v41_flash"]
    assert config.fusion_weights == {
        "qwen_self_built": pytest.approx(0.6),
        "deepseek_v41_flash": pytest.approx(0.4),
    }


def test_fusion_weights_autocompleted_for_new_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """权重缺项时新 provider 自动补齐并归一化 (0.7 → 0.7/0.7)。"""
    monkeypatch.setenv("AI_MODE", "fusion")
    monkeypatch.setenv("AI_FUSION_PROVIDERS", "qwen_self_built,deepseek_v41_flash")
    monkeypatch.setenv("AI_FUSION_WEIGHTS", "qwen_self_built:0.7")

    config = AIConfig.from_env()

    assert set(config.fusion_weights.keys()) == {
        "qwen_self_built",
        "deepseek_v41_flash",
    }
    assert pytest.approx(sum(config.fusion_weights.values()), abs=1e-6) == 1.0
    # 仅一项显式权重时补齐为均值 → 各 0.5
    assert config.fusion_weights["deepseek_v41_flash"] == pytest.approx(0.5)


def test_reasoning_max_tokens_default_for_new_provider() -> None:
    """推理模型 max_tokens 参照 qwen_self_built 取 8000。"""
    client = AIClient(enable_cache=False)
    assert client._reasoning_max_tokens("deepseek_v41_flash") == 8000
    # 非推理模型仍返回 0 (不覆盖默认 100)
    assert client._reasoning_max_tokens("kimi") == 0


def test_timeout_config_for_new_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """超时与同端点 qwen_self_built 对齐 45s (重试总预算 <= ~1.5min)。"""
    monkeypatch.delenv("AI_TIMEOUT_DEEPSEEK_V41_FLASH_SECONDS", raising=False)
    client = AIClient(enable_cache=False)
    timeout = client._get_timeout_config("deepseek_v41_flash")
    assert timeout.total == 45
    assert timeout.sock_connect == 15


def test_env_overrides_for_new_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AI_MAX_TOKENS_/AI_TIMEOUT_ 环境变量覆盖链对新 ID 生效。"""
    monkeypatch.setenv("AI_MAX_TOKENS_DEEPSEEK_V41_FLASH", "12000")
    monkeypatch.setenv("AI_TIMEOUT_DEEPSEEK_V41_FLASH_SECONDS", "30")
    client = AIClient(enable_cache=False)
    assert client._reasoning_max_tokens("deepseek_v41_flash") == 12000
    assert client._get_timeout_config("deepseek_v41_flash").total == 30
