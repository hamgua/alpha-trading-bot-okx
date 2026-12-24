"""AQ-014 W2 资金安全阻断包 · 风控场景 (R1-R6)。

判定基准引用归档材料, 不重复推导:
- 场景矩阵: AQ-014 第一阶段矩阵设计 (msg_f1d367297efd) R1-R6 行
- README:34/359-367 为 R1-R4 的用户可见口径 (矩阵第四节)
- AQ-009#1 (验收节原文): '双符号偏移10000正常、10001告警、25000告警、
  25001拒启，含非有限和运行期过期' → R6 的 [E] 反例基准
- v4.1.0 703dc10 (周期下限与持久化挂载) → R2 的回归锁

[R] 项应通过; [E] 项 (R6 非有限偏移) strict xfail 登记, 不发绿灯、
不修生产代码。

全部跑在 tests/harness 装置上: 真实 TradingBot + FakeExchange +
FakeClock + SyntheticMarket + FailureInjector, 不触网、不读 .env。
"""

import logging
import os
import re
import sys
import types
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import pytest

from alpha_trading_bot.core.drawdown_guard import DrawdownGuard
from alpha_trading_bot.core.exceptions import NetworkError
from alpha_trading_bot.core.position_manager import PositionManager

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScenarioRunner, build_harness_config
from tests.harness.scenario_injector import FailureInjector, FailureRule
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _market(phases: List[tuple], **kwargs) -> SyntheticMarket:
    kwargs.setdefault("bar_pct", 0.003)
    return SyntheticMarket(
        phases=phases,
        base_price=60000.0,
        base_time=BASE_TIME,
        **kwargs,
    )


def _far_tp_config(**trading_overrides: Any):
    from dataclasses import replace

    config = build_harness_config(**trading_overrides)
    config.stop_loss = replace(config.stop_loss, take_profit_rr_multiple=100.0)
    return config


# ======================================================================
# R1 回撤触 30%: 禁新开仓 + 持久化闩 (矩阵: R; E1 已有 test_bot_drawdown_guard)
# ======================================================================


@pytest.mark.asyncio
async def test_r1_drawdown_halt_blocks_new_open_and_latches() -> None:
    """R1 [R]: 权益回撤 ≥30% → BUY 被 blocked_drawdown, 零开仓写, 闩持久化。"""
    market = _market([("flat", 126), ("flat", 4)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    equity_seq = {1: 1000.0, 2: 600.0, 3: 600.0}
    injector = FailureInjector()
    injector.add(
        FailureRule(
            "get_equity",
            lambda cycle, _ci, _a, _k: True,
            lambda _o, _a, _k: equity_seq.get(injector.cycle, 1000.0),
            "r1_equity_drop",
        )
    )

    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "HOLD", "confidence": 0.5},
            {"signal": "HOLD", "confidence": 0.5},
            {"signal": "BUY", "confidence": 0.9},
        ],
        config=_far_tp_config(),
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(3)

    assert result.cycle_errors() == []
    # 周期2 权益 600 (回撤 40% ≥ 30%) → 闩生效; 周期3 BUY 被拦
    assert result.cycles[2].action == "blocked_drawdown", (
        "回撤 ≥30% 后 BUY 必须被 blocked_drawdown 拦截"
    )
    assert exchange.writes_for("create_order") == [], "停机期间零开仓写"
    assert not result.cycles[-1].local_has_position
    assert result.bot._drawdown_status is not None
    assert result.bot._drawdown_status.halted

    # 持久化闩: 基线文件落盘 (高水位不丢, 重启仍禁开)
    baseline = Path(os.environ["TRADING_STATE_DIR"]) / "drawdown_baseline.json"
    assert baseline.exists(), "回撤闩必须持久化 (P1 总闸持久化口径)"


# ======================================================================
# R2 容器重建后回撤基线不丢 (703dc10 回归锁) + guard 跨实例持久化
# ======================================================================


def test_r2_compose_mounts_state_dir() -> None:
    """R2 [R]: docker-compose 挂载 ./data (703dc10 回归锁, README:34 口径)。"""
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./data:/app/data" in compose, (
        "703dc10 回归锁: compose 必须挂载 ./data 承载 data/trading_state "
        "(否则容器重建丢回撤高水位/持仓/保护单 ID)"
    )


def test_r2_drawdown_baseline_survives_restart(tmp_path: Path) -> None:
    """R2 [R]: 高水位+停机闩跨'重建' (新 guard 实例同目录) 不丢。"""
    guard1 = DrawdownGuard(threshold=0.30, data_dir=tmp_path)
    guard1.check(1000.0)  # 建立高水位
    status = guard1.check(600.0)  # 回撤 40% → 闩
    assert status.halted

    # 模拟容器重建: 全新实例读同一持久化目录
    guard2 = DrawdownGuard(threshold=0.30, data_dir=tmp_path)
    snapshot = guard2.snapshot()
    assert snapshot.halted, "重建后停机闩必须保留 (高水位不丢)"
    assert snapshot.high_water == pytest.approx(1000.0)


# ======================================================================
# R3 冷却期内再信号: 拒开 + mark_last_close 跨重启持久化 (P0-2)
# ======================================================================


@pytest.mark.asyncio
async def test_r3_cooldown_blocks_resignal_and_persists(tmp_path: Path) -> None:
    """R3 [R]: 平仓后 60 分钟内再 BUY → blocked_cooldown; 冷却标记跨重启。"""
    market = _market([("up", 126), ("up", 6)])
    config = _far_tp_config(post_close_cooldown_minutes=60)
    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "HOLD", "confidence": 0.5},
        ],
        config=config,
    )
    result = await runner.run(4)

    assert result.cycle_errors() == []
    assert result.cycles[0].action == "open_long"
    assert result.cycles[1].action == "close"
    # 周期3 (平仓后 30min) 再 BUY → 冷却拦截
    assert result.cycles[2].action == "blocked_cooldown", (
        "平仓后冷却期内再信号必须拒开 (P0-2 冷却门禁)"
    )
    buy_orders = [
        w for w in result.exchange.writes_for("create_order") if w.args.get("side") == "buy"
    ]
    assert len(buy_orders) == 1, "冷却期内不得产生第二笔开仓单"
    assert result.logs_with("blocked_cooldown") or result.logs_with("冷却")

    # mark_last_close 跨重启持久化 (P0-2): 新 PositionManager 同状态目录;
    # 冷却判定吃 datetime.now → 在虚拟时钟 (平仓后 15min) 下检查
    from tests.harness.fake_clock import FakeClock

    clock = FakeClock(datetime(2026, 1, 1, 0, 30))  # 平仓于 ~00:15, 60min 冷却内
    clock.install()
    try:
        pm2 = PositionManager(config)
        assert pm2.last_close_at, "平仓时间戳必须跨重启保留 (P0-2)"
        assert pm2.is_in_post_close_cooldown(60), "重启后冷却判定必须仍生效"
    finally:
        clock.restore()


# ======================================================================
# R4 每日开仓上限: 第 3 次拒 + 日期键口径 (跨日重置)
# ======================================================================


@pytest.mark.asyncio
async def test_r4_daily_open_limit_blocks_third_open() -> None:
    """R4 [R]: daily_open_limit=2 → 第 3 次开仓 blocked_daily_limit。"""
    market = _market([("up", 126), ("up", 12)])
    config = _far_tp_config(
        post_close_cooldown_minutes=0,  # 隔离冷却门禁, 单独考察日限
        daily_open_limit=2,
    )
    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "HOLD", "confidence": 0.5},
        ],
        config=config,
    )
    result = await runner.run(6)

    assert result.cycle_errors() == []
    assert result.cycles[4].action == "blocked_daily_limit", (
        "达到每日开仓上限后必须拒开 (成本防护)"
    )
    opens = [t for t in result.trade_history() if t.get("type") == "open"]
    assert len(opens) == 2, "上限 2 → 台账恰两笔开仓"

    # 跨日重置口径: 计数按日期键持久化 (新日期 → 新键 → 重置)
    state = result.state_file()
    counts = state.get("daily_open_counts") or {}
    assert counts.get("2026-01-01") == 2, (
        "开仓计数必须按日期键持久化 (跨日重置口径)"
    )


# ======================================================================
# R5 余额不足/容量 0: 拒开且不写本地状态 (分叉记录: standard 直接拒)
# ======================================================================


@pytest.mark.asyncio
async def test_r5_insufficient_balance_rejects_without_local_state() -> None:
    """R5 [N]: 余额不足 → 容量 0 → 拒开, 零写、零本地状态、零台账。

    分叉记录 (矩阵 R5): adaptive 容量失败回退最小张数, standard 直接拒 —
    本项锁定 standard 口径: 不产生任何回退写。
    """
    market = _market([("up", 126), ("up", 2)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=_far_tp_config(),
        balance=1.0,  # 1 USDT → 容量远低于最小张数 → 0
    )
    result = await runner.run(1)

    assert result.cycle_errors() == []
    ex = result.exchange
    assert ex.writes_for("create_order") == [], "容量 0 不得产生任何订单写"
    assert ex.writes_for("create_stop_loss") == []
    assert not result.cycles[0].local_has_position, "拒开不得写本地持仓状态"
    assert not ex.position_snapshot["side"]
    opens = [t for t in result.trade_history() if t.get("type") == "open"]
    assert opens == [], "拒开不得落开仓台账"


# ======================================================================
# R6 时钟偏移: >25s 拒启 / >10s 告警 [R] + 非有限偏移不穿透 [E]
# ======================================================================


def _install_fake_ccxt(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ccxt = types.ModuleType("ccxt")
    fake_ccxt.okx = object
    monkeypatch.setitem(sys.modules, "ccxt", fake_ccxt)


def _make_drift_exchange(offset_seconds: float):
    """构造 fetch_time 带固定偏移的假 ccxt 交易所 (含规格加载所需端点)。"""
    import time as _time

    class _Exchange:
        def set_sandbox_mode(self, enabled):
            pass

        def fetch_time(self):
            if offset_seconds != offset_seconds:  # NaN
                return float("nan")
            return int((_time.time() + offset_seconds) * 1000)

        def public_get_public_instruments(self, params):
            return {
                "code": "0",
                "data": [
                    {
                        "instId": "BTC-USDT-SWAP",
                        "instType": "SWAP",
                        "settleCcy": "USDT",
                        "ctVal": "0.01",
                        "ctMult": "1",
                        "ctValCcy": "BTC",
                        "minSz": "0.01",
                        "lotSz": "0.01",
                        "tickSz": "0.1",
                    }
                ],
            }

    return _Exchange()


@pytest.mark.asyncio
async def test_r6_clock_drift_refuses_startup_and_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R6 [R]: 偏移 >25s 拒启 (NetworkError); >10s 告警但可启动。"""
    _install_fake_ccxt(monkeypatch)
    from alpha_trading_bot.exchange import client as client_module
    from alpha_trading_bot.exchange.client import ExchangeClient

    # >25s → 拒启
    monkeypatch.setattr(
        client_module.ccxt, "okx", lambda config: _make_drift_exchange(26.0)
    )
    client = ExchangeClient(symbol=SYMBOL)
    with pytest.raises(NetworkError):
        await client.initialize()

    # >10s → 告警但可启动
    monkeypatch.setattr(
        client_module.ccxt, "okx", lambda config: _make_drift_exchange(11.0)
    )
    client2 = ExchangeClient(symbol=SYMBOL)
    with caplog.at_level(logging.WARNING, logger="alpha_trading_bot"):
        await client2.initialize()
    assert any("偏移" in r.message for r in caplog.records), (
        "偏移 >10s 必须产生告警日志 (既有规格)"
    )


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#1 (验收节原文): '双符号偏移10000正常、10001告警、25000告警、"
        "25001拒启，含非有限和运行期过期'。现状: client.py 偏移判定为 "
        "drift > 25_000 / > 10_000 的普通比较, NaN 偏移对两者皆 False → "
        "非有限偏移静默穿透启动。缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
async def test_r6_nan_drift_must_not_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """R6 [E]: 非有限 (NaN) 时钟偏移必须被拒, 不得静默穿透。"""
    _install_fake_ccxt(monkeypatch)
    from alpha_trading_bot.exchange import client as client_module
    from alpha_trading_bot.exchange.client import ExchangeClient

    monkeypatch.setattr(
        client_module.ccxt, "okx", lambda config: _make_drift_exchange(float("nan"))
    )
    client = ExchangeClient(symbol=SYMBOL)
    with pytest.raises(NetworkError):
        await client.initialize()