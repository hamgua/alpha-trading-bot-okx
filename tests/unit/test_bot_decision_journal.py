"""TradingBot × DecisionJournal 集成测试（P1）"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from alpha_trading_bot.config.models import Config, ExchangeConfig, TradingConfig
from alpha_trading_bot.core.bot import TradingBot


def _make_bot(tmp_path: Path, decision_journal_enabled: bool = True) -> TradingBot:
    config = Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(
            test_mode=True, decision_journal_enabled=decision_journal_enabled
        ),
    )
    bot = TradingBot(config)
    bot._exchange = MagicMock()
    bot._exchange.get_balance = AsyncMock(return_value=1000.0)
    bot._exchange.create_order = AsyncMock(return_value="")
    bot._stop_loss_manager = None
    # 模拟 AIClient 溯源
    bot._ai_client = MagicMock()
    bot._ai_client.get_last_signal_trace = MagicMock(
        return_value={
            "cache_hit": False,
            "jev": {"choice": "hold", "confidence": 0.95, "reason": "adopt"},
            "llm": None,
            "integrator": {
                "original_signal": "hold",
                "original_confidence": 0.95,
                "final_signal": "HOLD",
                "final_confidence": 0.95,
                "adjustments": [],
            },
        }
    )
    return bot


def _journal_lines(tmp_path: Path) -> list:
    # conftest autouse fixture isolate_trading_state 将 TRADING_STATE_DIR 隔离到
    # tmp_path/trading-state，决策日志写入该目录
    state_dir = tmp_path / "trading-state"
    lines = []
    for f in state_dir.glob("decision_journal-*.jsonl"):
        lines += [
            json.loads(line)
            for line in f.read_text(encoding="utf-8").splitlines()
            if line
        ]
    return lines


@pytest.mark.asyncio
async def test_cycle_writes_journal_entry(tmp_path) -> None:
    bot = _make_bot(tmp_path)
    market_data = {
        "price": 84000.0,
        "rsi": 50.0,
        "atr": 300.0,
        "change_percent": 0.5,
    }
    await bot._record_decision(market_data, "HOLD", None)
    # 无持仓路径：execution 由调用方传入
    from alpha_trading_bot.core.bot import ExecutionResult

    await bot._record_decision(market_data, "HOLD", ExecutionResult("none"))
    entries = [line for line in _journal_lines(tmp_path) if line["type"] == "cycle"]
    assert len(entries) == 2
    e = entries[-1]
    assert e["price"] == 84000.0
    assert e["market"]["price"] == 84000.0
    assert e["market"]["change_24h"] == 0.5
    assert e["jev"]["choice"] == "hold"
    assert e["execution"]["action"] == "none"
    assert e["final"] == "HOLD"


@pytest.mark.asyncio
async def test_journal_exposes_blocking_gates_and_health(tmp_path: Path) -> None:
    from alpha_trading_bot.core.bot import ExecutionResult

    bot = _make_bot(tmp_path)
    bot._ai_client.get_provider_health.return_value = {
        "qwen_self_built": {"status": "healthy", "consecutive_failures": 0}
    }
    bot._drawdown_guard.check(100)
    bot._drawdown_status = bot._drawdown_guard.check(69)
    await bot._record_decision(
        {
            "price": 60000,
            "final_confidence": 0.61,
            "long_risk_reward_ratio": 2.3,
            "short_risk_reward_ratio": 0.4,
            "market_structure_direction": "long",
            "entry_channel_audit": {
                "trend": {"result": "skipped", "reason": "high_volatility"}
            },
            "technical": {"rsi": 0},
        },
        "BUY",
        ExecutionResult("blocked_confidence", "below_gate"),
    )
    entry = _journal_lines(tmp_path)[-1]
    assert entry["drawdown"]["halted"] is True
    assert entry["drawdown"]["threshold"] == 0.3
    assert entry["gates"]["min_confidence_open"] == 0.65
    assert entry["gates"]["final_confidence"] == 0.61
    assert entry["gates"]["long_rr"] == 2.3
    assert entry["market"]["rsi"] == 0
    assert entry["entry_channel_audit"]["trend"]["reason"] == "high_volatility"
    assert entry["ai_health"]["qwen_self_built"]["status"] == "healthy"


@pytest.mark.asyncio
async def test_ai_failure_does_not_reuse_stale_direction(tmp_path: Path) -> None:
    from alpha_trading_bot.core.bot import ExecutionResult

    bot = _make_bot(tmp_path)
    bot._ai_client.get_last_signal_trace.return_value = {
        "integrator": {"final_signal": "BUY"}
    }
    await bot._record_decision(
        {"price": 60000}, None, ExecutionResult("ai_unavailable", "timeout")
    )
    entry = _journal_lines(tmp_path)[-1]
    assert entry["final"] == "UNAVAILABLE"
    assert entry["integrator"] == {}


@pytest.mark.asyncio
async def test_journal_disabled_writes_nothing(tmp_path) -> None:
    bot = _make_bot(tmp_path, decision_journal_enabled=False)
    assert bot._decision_journal is None
    from alpha_trading_bot.core.bot import ExecutionResult

    await bot._record_decision({"price": 84000.0}, "HOLD", ExecutionResult("none"))
    assert _journal_lines(tmp_path) == []


@pytest.mark.asyncio
async def test_record_survives_journal_failure(tmp_path) -> None:
    # Review Focus #3：journal 内部抛异常也不得中断周期
    bot = _make_bot(tmp_path)
    import unittest.mock as mock

    with mock.patch.object(
        bot._decision_journal, "record_cycle", side_effect=RuntimeError("boom")
    ):
        from alpha_trading_bot.core.bot import ExecutionResult

        await bot._record_decision(
            {"price": 1.0}, "HOLD", ExecutionResult("none")
        )  # 不抛
