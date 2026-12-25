"""
AI提供商配置
"""

from alpha_trading_bot.config.models import resolve_provider

# AI提供商配置
PROVIDERS = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/chat/completions",
        "model": "deepseek-v4-flash",
    },
    "kimi": {
        "base_url": "https://api.moonshot.cn/v1/chat/completions",
        "model": "moonshot-v1-8k",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1/chat/completions",
        "model": "gpt-4o-mini",
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-turbo",
    },
    "gemini": {
        # 使用 Gemini OpenAI 兼容层，保持与现有调用链同构
        "base_url": (
            "https://generativelanguage.googleapis.com"
            "/v1beta/openai/chat/completions"
        ),
        "model": "gemini-2.5-flash",
    },
    "minimax": {
        "base_url": "https://api.minimaxi.com/v1/chat/completions",
        "model": "MiniMax-M2.7",
    },
    # 自建 Qwen4-35B-A3B-FP8 (ninfer 部署，OpenAI 兼容接口)，默认替代 deepseek 使用
    # 2026-10-04 起走反向代理域名（原直连 140.206.177.114:16078 有 TCP 挂起问题）
    # 2026-12-04: 模型 qwen3.8-27b → qwen4-35b-a3b-fp8 (地址不变);
    # API key 环境变量更名 QWEN38_API_KEY → QWEN_SELF_BUILT_API_KEY (自建服务命名,
    # 旧名仍兼容回退)。
    # 2026-12-05: 渠道化更名 provider ID qwen38 → qwen_self_built (旧名走
    # PROVIDER_ALIASES 别名); base_url 域名含 qwen38 字样但服务地址不变。
    # 注意: 模型默认开启思考模式 (reasoning_content)，max_tokens 需按推理模型处理
    # 注意: 新端点校验 API key，QWEN_SELF_BUILT_API_KEY 必须配置真实 key（占位 sk-anything 会被拒）
    "qwen_self_built": {
        "base_url": "https://test-models.xxfcloud.com/v1/chat/completions",
        "model": "qwen4-35b-a3b-fp8",
        # 2026-12-05: 日志展示名 (提供商ID → 部署标识:模型名),
        # [AI请求]/[AI响应] 日志附带, 便于多环境/多模型对照归因
        "display_name": "QWEN_SELF_BUILT:qwen4-35b-a3b-fp8",
    },
    # AQ-018: 同端点 (test-models.xxfcloud.com) 新增 DeepSeek-V4.1-Flash 部署,
    # 模型名 deepseek-v41-flash-unbound, API key 与 qwen_self_built 共用
    # (端点不变 → 密钥链复用 QWEN_SELF_BUILT_API_KEY/QWEN38_API_KEY,
    # 见 config/models.py AIConfig.from_env 注释)。
    # 用途: AI_MODE=fusion 下与 qwen_self_built 组成双模型融合决策。
    "deepseek_v41_flash": {
        "base_url": "https://test-models.xxfcloud.com/v1/chat/completions",
        "model": "deepseek-v41-flash-unbound",
        "display_name": "DEEPSEEK_V41_FLASH:deepseek-v41-flash-unbound",
    },
}


def get_provider_config(
    provider: str,
    *,
    allow_fallback: bool = True,
    fallback_provider: str = "deepseek",
) -> dict:
    """获取提供商配置。

    Args:
        provider: 提供商名称
        allow_fallback: 是否允许回退到 fallback_provider
        fallback_provider: 回退目标 provider

    Returns:
        提供商配置字典

    Raises:
        ValueError: 当 provider 未注册且禁用回退，或 fallback_provider 无效
    """
    if resolve_provider(provider) in PROVIDERS:
        return PROVIDERS[resolve_provider(provider)]

    if not allow_fallback:
        raise ValueError(f"未知AI提供商: {provider}")

    if fallback_provider not in PROVIDERS:
        raise ValueError(f"无效回退提供商: {fallback_provider}")

    return PROVIDERS[fallback_provider]
