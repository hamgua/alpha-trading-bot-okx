"""AQ-014 W4-AI 侧 · D7 AI 响应异常路径测试。

覆盖 alpha_trading_bot/ai/client.py 与 response_parser 的异常分支,
全部使用 mock HTTP 层 (monkeypatch aiohttp.ClientSession), 不联网:

1. 非 200 (HTTP 500): ValueError 上抛 + 重试 (5xx 瞬时错误) + 健康记录
   error_category=server。
2. 空 choices: 带 error 体 → "请求失败"; 无 error 体 → "响应缺少choices字段";
   余额类错误 → "余额不足" 且不重试。
3. 超时: asyncio.TimeoutError → ValueError("请求超时") + 重试。
4. 网络错误: aiohttp.ClientError → ValueError("网络错误")。
5. 截断 (content 空 + reasoning_content): 从 reasoning 提取信号 (降级标记)
   / 提取失败 → 空响应 → 默认 hold。
6. 降级提取: 降级 BUY 被 block_degraded_buy 阻断为 HOLD;
   降级 SELL/SHORT/HOLD 不阻断 (现状记录, 保护性平仓不受影响)。
7. 解析失败默认 hold: 垃圾文本 → ResponseParser 默认 hold。
"""

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, Optional

import aiohttp
import pytest

from alpha_trading_bot.ai.client import AIClient
from alpha_trading_bot.ai.response_parser import ResponseParser
from alpha_trading_bot.config.models import AIConfig


# ======================================================================
# mock HTTP 层
# ======================================================================


class _FakeResponse:
    def __init__(
        self,
        status: int = 200,
        json_data: Optional[Dict[str, Any]] = None,
        text: str = "",
    ) -> None:
        self.status = status
        self._json = json_data
        self._text = text

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def json(self) -> Dict[str, Any]:
        if self._json is None:
            raise asyncio.TimeoutError()
        return self._json

    async def text(self) -> str:
        return self._text


class _FakeSession:
    """aiohttp.ClientSession 替身: post 行为由 responder_factory 决定。"""

    def __init__(self, responder_factory) -> None:
        self._factory = responder_factory
        self.calls = 0

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    def post(self, url: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return self._factory(self.calls)


def _install_session(
    monkeypatch: pytest.MonkeyPatch, responder
) -> _FakeSession:
    session = _FakeSession(responder)
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    return session


def _chat_response(content: str, reasoning: Optional[str] = None) -> Dict[str, Any]:
    message: Dict[str, Any] = {"content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return {"choices": [{"message": message}]}


def _make_client(monkeypatch: pytest.MonkeyPatch, **config_kwargs: Any) -> AIClient:
    config = AIConfig(
        mode="single",
        default_provider="deepseek",
        api_keys={"deepseek": "test-key"},
        **config_kwargs,
    )
    client = AIClient(config=config, api_keys=config.api_keys, enable_cache=False)
    # 免真实退避等待; 重试次数保持默认 (验证重试语义)
    monkeypatch.setattr(client, "BASE_DELAY", 0.0)
    monkeypatch.setattr(client, "MAX_RETRIES", 2)
    return client


def _passthrough_integrator(
    monkeypatch: pytest.MonkeyPatch, client: AIClient
) -> None:
    """集成器打桩为原样透传 (隔离集成逻辑, 只考察响应解析分支)。"""

    def fake_process(market_data, original_signal, original_confidence):
        return SimpleNamespace(
            final_signal=str(original_signal).upper(),
            final_confidence=0.7,
            is_high_risk=False,
            is_low_opportunity=False,
            price_level="neutral",
            adjustments_made=[],
        )

    monkeypatch.setattr(client.integrator, "process", fake_process)


# ======================================================================
# 1/2/3/4. HTTP 层异常
# ======================================================================


class TestHttpErrorPaths:
    @pytest.mark.asyncio
    async def test_non_200_server_error_raises_and_retries(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def responder(call: int) -> _FakeResponse:
            return _FakeResponse(status=500, text="internal error")

        session = _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch)

        with pytest.raises(ValueError, match="HTTP 500"):
            await client.get_signal({"price": 60000.0})

        assert session.calls == 2, "5xx 属瞬时错误, 应重试 (MAX_RETRIES=2)"
        health = client.get_provider_health()["deepseek"]
        assert health["status"] == "unavailable"
        assert health["error_category"] == "server"

    @pytest.mark.asyncio
    async def test_empty_choices_with_error_body(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def responder(call: int) -> _FakeResponse:
            return _FakeResponse(
                status=200,
                json_data={"error": {"message": "rate limited", "type": "rate_limit"}},
            )

        _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch)

        with pytest.raises(ValueError, match="请求失败"):
            await client.get_signal({"price": 60000.0})
        health = client.get_provider_health()["deepseek"]
        assert health["status"] == "unavailable"

    @pytest.mark.asyncio
    async def test_empty_choices_without_error_body(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def responder(call: int) -> _FakeResponse:
            # error.message 为空串 → 走 "响应缺少choices字段" 分支
            return _FakeResponse(status=200, json_data={"error": {"message": ""}})

        _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch)

        with pytest.raises(ValueError, match="choices"):
            await client.get_signal({"price": 60000.0})

    @pytest.mark.asyncio
    async def test_insufficient_balance_no_retry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def responder(call: int) -> _FakeResponse:
            return _FakeResponse(
                status=200,
                json_data={
                    "error": {"message": "Insufficient balance", "type": "auth"}
                },
            )

        session = _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch)

        with pytest.raises(ValueError, match="余额不足"):
            await client.get_signal({"price": 60000.0})
        assert session.calls == 1, "余额不足属不可重试错误"

    @pytest.mark.asyncio
    async def test_timeout_raises_and_retries(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def responder(call: int) -> _FakeResponse:
            return _FakeResponse(status=200, json_data=None)  # json() 抛超时

        session = _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch)

        with pytest.raises(ValueError, match="超时"):
            await client.get_signal({"price": 60000.0})
        assert session.calls == 2, "超时应重试"
        health = client.get_provider_health()["deepseek"]
        assert health["error_category"] == "timeout"

    @pytest.mark.asyncio
    async def test_network_error_wrapped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _BoomSession:
            calls = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            def post(self, url, **kwargs):
                raise aiohttp.ClientConnectionError("connection reset")

        monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: _BoomSession())
        client = _make_client(monkeypatch)

        with pytest.raises(ValueError, match="网络错误"):
            await client.get_signal({"price": 60000.0})
        health = client.get_provider_health()["deepseek"]
        assert health["error_category"] == "network"


# ======================================================================
# 5. 截断 (content 空 + reasoning_content)
# ======================================================================


class TestTruncatedResponse:
    @pytest.mark.asyncio
    async def test_truncated_extract_from_reasoning_degraded_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """content 空 + reasoning_content 含信号 → 降级提取成功。"""

        def responder(call: int) -> _FakeResponse:
            return _FakeResponse(
                status=200,
                json_data=_chat_response(
                    content="",
                    reasoning="……综合分析后，最终判断: BUY，置信度较高。",
                ),
            )

        _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch, block_degraded_buy=False)
        _passthrough_integrator(monkeypatch, client)
        # block 关闭以单独考察提取路径 (阻断语义见 TestDegradedExtraction)
        md = {"price": 60000.0, "technical": {"rsi": 50}}
        signal = await client.get_signal(md)

        assert signal == "BUY"
        assert client._metrics["max_tokens_truncated"] == 1
        assert client._metrics["reasoning_fallback_hits"] == 1

    @pytest.mark.asyncio
    async def test_truncated_reasoning_without_signal_defaults_hold(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """截断且 reasoning 无可提取信号 → 空响应 → 解析默认 hold。"""

        def responder(call: int) -> _FakeResponse:
            return _FakeResponse(
                status=200,
                json_data=_chat_response(content="", reasoning="嗯，让我想想……"),
            )

        _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch)
        _passthrough_integrator(monkeypatch, client)
        md = {"price": 60000.0, "technical": {"rsi": 50}}
        signal = await client.get_signal(md)

        assert signal == "HOLD"
        assert client._metrics["reasoning_fallback_misses"] == 1


# ======================================================================
# 6. 降级提取 + block_degraded_buy (现状记录)
# ======================================================================


class TestDegradedExtraction:
    def _degraded_client(
        self, monkeypatch: pytest.MonkeyPatch, final_signal: str, block: bool
    ) -> AIClient:
        """_call_ai 走真实截断提取 (reasoning 含 BUY), 集成器透传打桩。"""

        def responder(call: int) -> _FakeResponse:
            return _FakeResponse(
                status=200,
                json_data=_chat_response(
                    content="",
                    reasoning="推理链末尾决定: SELL，立即卖出。"
                    if final_signal == "SELL"
                    else "推理链末尾决定: BUY。",
                ),
            )

        _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch, block_degraded_buy=block)
        _passthrough_integrator(monkeypatch, client)
        return client

    @pytest.mark.asyncio
    async def test_degraded_buy_blocked_to_hold(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """降级 BUY → 阻断为 HOLD + market_data 标记 (block_degraded_buy)。"""
        client = self._degraded_client(monkeypatch, "BUY", block=True)
        md = {"price": 60000.0, "technical": {"rsi": 50}}
        assert await client.get_signal(md) == "HOLD"
        assert md.get("ai_degraded_buy_blocked") is True

    @pytest.mark.asyncio
    async def test_degraded_buy_killswitch_off_passes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """kill-switch (block=False) → 降级 BUY 原样放行 (现状语义)。"""
        client = self._degraded_client(monkeypatch, "BUY", block=False)
        md = {"price": 60000.0, "technical": {"rsi": 50}}
        assert await client.get_signal(md) == "BUY"

    @pytest.mark.asyncio
    async def test_degraded_sell_not_blocked_current_behavior(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """现状记录: 降级 SELL 不阻断 (保护性平仓不受 block_degraded_buy
        影响; 与降级 BUY 的不对称是有意设计, 见 client.py dream C3 注释)。"""
        client = self._degraded_client(monkeypatch, "SELL", block=True)
        md = {"price": 60000.0, "technical": {"rsi": 50}}
        assert await client.get_signal(md) == "SELL"
        assert "ai_degraded_buy_blocked" not in md


# ======================================================================
# 7. 解析失败默认 hold
# ======================================================================


class TestParseFailureDefaultsHold:
    @pytest.mark.asyncio
    async def test_garbage_200_response_defaults_hold(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def responder(call: int) -> _FakeResponse:
            return _FakeResponse(
                status=200, json_data=_chat_response(content="我觉得今天天气不错。")
            )

        _install_session(monkeypatch, responder)
        client = _make_client(monkeypatch)
        _passthrough_integrator(monkeypatch, client)
        md = {"price": 60000.0, "technical": {"rsi": 50}}
        assert await client.get_signal(md) == "HOLD"

    @pytest.mark.parametrize(
        "raw,expected_signal,expected_conf",
        [
            ("完全无法解析的文本 #@$%", "hold", None),  # 默认 hold, 无置信度
            ("", "hold", None),  # 空响应 → hold
            ("buy | confidence: 70%", "buy", 70),  # 标准格式
            ('{"signal": "buy", "confidence": 0.8}', "buy", 80),  # JSON 0-1
            ("```json\n{\"signal\": \"hold\", \"confidence\": 55}\n```", "hold", 55),
            ("<think>内部推理</think>hold | confidence: 40%", "hold", 40),
            ("建议卖出仓位", "sell", None),  # 中文关键词回退
        ],
    )
    def test_response_parser_branches(
        self, raw: str, expected_signal: str, expected_conf: Optional[int]
    ) -> None:
        signal, conf = ResponseParser.parse(raw)
        assert signal == expected_signal
        assert conf == expected_conf

    def test_parse_never_raises_on_garbage(self) -> None:
        """解析器对任意输入必须收敛到合法信号 (默认 hold), 不抛异常。"""
        for garbage in ("???!!!", "null", "[]", "12345", "signal: maybe"):
            signal, _ = ResponseParser.parse(garbage)
            assert signal in ResponseParser.VALID_SIGNALS