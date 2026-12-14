"""AI 健康记录不改变重试和降级流程，也不保存错误正文或凭据。"""

from unittest.mock import AsyncMock

import pytest

from alpha_trading_bot.ai.client import AIClient


@pytest.mark.asyncio
async def test_provider_health_records_auth_failure_and_recovery() -> None:
    client = AIClient.__new__(AIClient)
    client.MAX_RETRIES = 2
    client._provider_health = {}
    client._call_ai = AsyncMock(side_effect=ValueError("AI[qwen]HTTP 401 secret-token"))
    with pytest.raises(ValueError):
        await client._call_ai_with_retry("qwen_self_built", {}, "secret-token")
    health = client.get_provider_health()["qwen_self_built"]
    assert health["consecutive_failures"] == 1
    assert health["error_category"] == "authentication"
    assert "secret-token" not in str(health)
    assert client._call_ai.await_count == 1
    client._call_ai = AsyncMock(return_value="ok")
    assert (
        await client._call_ai_with_retry("qwen_self_built", {}, "secret-token") == "ok"
    )
    health = client.get_provider_health()["qwen_self_built"]
    assert health["consecutive_failures"] == 0
    assert health["status"] == "healthy"
    assert health["last_success_at"] > 0


def test_authentication_failure_never_retries_kimi() -> None:
    client = AIClient.__new__(AIClient)
    assert (
        client._should_retry_error(ValueError("HTTP 401 Invalid token"), "kimi", 0)
        is False
    )
