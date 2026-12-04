# -*- coding: utf-8 -*-
"""趋势通道高波动禁开门禁 (TREND_FOLLOW_MAX_ATR_PERCENT) 单元测试。

2026-12-04: 20 种子蒙特卡洛模拟 (scripts/simulate_rule_fluctuations.py)——
高波动场景趋势通道触发 213 次, 多/空扫损率 72%/65%、均 MAE -2.5%;
其余场景 (实盘摆动点止损口径) 扫损率 ≤10%。与主通道
MAX_TRADE_ATR_PERCENT=0.0055 口径对齐: 主通道高波动早已禁开,
趋势独立通道此前无此防线。
"""

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from alpha_trading_bot.config.models import Config, TradingConfig
from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager


def _make_config(**trading_kwargs: Any) -> Config:
    return Config(
        exchange=MagicMock(),
        trading=TradingConfig(
            test_mode=True,
            real_trading_confirmed=True,
            runtime_environment="dev",
            **trading_kwargs,
        ),
    )


def _make_bot(tmp_path: Path, **trading_kwargs: Any) -> TradingBot:
    config = _make_config(**trading_kwargs)
    bot = TradingBot(config)
    bot.position_manager = PositionManager(config, data_dir=tmp_path)
    bot._exchange = MagicMock()
    bot._open_position = AsyncMock(return_value=True)
    bot._close_position = AsyncMock(return_value=True)
    bot._decision_journal = None
    return bot


def _htf_closes(start: float, slope: float, n: int = 100) -> list:
    """合成 1h 收盘序列 (n 根, 满足 HTF ≥84 根要求)。"""
    return [start + slope * i for i in range(n)]


def _md_atr(atr_percent: float) -> dict:
    """趋势通道必触发的做空 market_data, 仅 ATR 可变。"""
    return {
        "price": 59000.0,
        "change_percent": -2.5,
        "technical": {
            "trend_direction": "down",
            "rsi": 35.0,
            "atr_percent": atr_percent,
        },
        "high_history": [61000.0] * 24,
        "low_history": [59500.0] * 24,
        # 下跌 1h 序列 → HTF(4h) = down (对齐门禁)
        "price_history": _htf_closes(65000.0, -100.0),
    }


# ==================== 门禁行为 ====================


@pytest.mark.asyncio
async def test_trend_atr_gate_blocks_high_volatility(tmp_path: Path) -> None:
    """ATR(1h)=1.0% > 0.55% 高波动 → 禁开 (蒙特卡洛: 该场景扫损率 65-72%)。"""
    bot = _make_bot(tmp_path)
    assert await bot._maybe_trend_follow(_md_atr(0.010), 59000.0) is None


@pytest.mark.asyncio
async def test_trend_atr_gate_allows_normal_volatility(tmp_path: Path) -> None:
    """ATR(1h)=0.3% < 0.55% → 正常放行开空 (零回归)。"""
    bot = _make_bot(tmp_path)
    res = await bot._maybe_trend_follow(_md_atr(0.003), 59000.0)
    assert res is not None
    assert res.action == "open_trend_follow"


@pytest.mark.asyncio
async def test_trend_atr_gate_boundary_is_exclusive(tmp_path: Path) -> None:
    """边界口径与主通道一致: atr > 阈值才拦截, 等于阈值放行。"""
    bot = _make_bot(tmp_path)
    res = await bot._maybe_trend_follow(_md_atr(0.0055), 59000.0)
    assert res is not None
    assert res.action == "open_trend_follow"


@pytest.mark.asyncio
async def test_trend_atr_gate_disabled_when_zero(tmp_path: Path) -> None:
    """TREND_FOLLOW_MAX_ATR_PERCENT=0 → 门禁关闭 (一键回滚), 高波动照开。"""
    bot = _make_bot(tmp_path, trend_follow_max_atr_percent=0.0)
    res = await bot._maybe_trend_follow(_md_atr(0.010), 59000.0)
    assert res is not None
    assert res.action == "open_trend_follow"


@pytest.mark.asyncio
async def test_trend_atr_gate_blocks_long_side_too(tmp_path: Path) -> None:
    """多空对称: 上涨趋势 + 高波动同样禁开多。"""
    bot = _make_bot(tmp_path)
    md = {
        "price": 61000.0,
        "change_percent": 2.5,
        "technical": {
            "trend_direction": "up",
            "rsi": 60.0,
            "atr_percent": 0.012,
        },
        "high_history": [61500.0] * 24,
        "low_history": [59500.0] * 24,
        "price_history": _htf_closes(55000.0, +100.0),
    }
    assert await bot._maybe_trend_follow(md, 61000.0) is None


# ==================== 配置校验 ====================


def test_trend_atr_gate_default_value() -> None:
    """默认 0.0055, 与主通道 MAX_TRADE_ATR_PERCENT 口径对齐。"""
    assert TradingConfig().trend_follow_max_atr_percent == 0.0055


def test_trend_atr_gate_validation_rejects_out_of_range() -> None:
    """负数 / >0.1 → 校验错误; 0 (关闭) 合法。

    直接断言错误列表 (避开测试环境无 AI key 的无关校验噪音)。
    """
    for bad in (-0.01, 0.5):
        errors = _make_config(trend_follow_max_atr_percent=bad).validate()
        assert any("trend_follow_max_atr_percent" in e for e in errors), bad
    errors = _make_config(trend_follow_max_atr_percent=0.0).validate()
    assert not any("trend_follow_max_atr_percent" in e for e in errors)


def test_trend_atr_gate_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """环境变量解析: 默认 0.0055, 可覆盖。"""
    from alpha_trading_bot.config import models as m

    # from_env 会校验交易所配置, 测试环境需先填充
    monkeypatch.setenv("OKX_API_KEY", "test-key")
    monkeypatch.setenv("OKX_SECRET", "test-secret")
    monkeypatch.setenv("OKX_PASSWORD", "test-pass")
    monkeypatch.delenv("TREND_FOLLOW_MAX_ATR_PERCENT", raising=False)
    cfg = m.Config.from_env()
    assert cfg.trading.trend_follow_max_atr_percent == 0.0055
    monkeypatch.setenv("TREND_FOLLOW_MAX_ATR_PERCENT", "0.008")
    cfg = m.Config.from_env()
    assert cfg.trading.trend_follow_max_atr_percent == 0.008
