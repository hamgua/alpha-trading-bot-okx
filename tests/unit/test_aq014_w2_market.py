"""AQ-014 W2 资金安全阻断包 · 行情形态场景 (M2 / M6)。

判定基准引用归档材料, 不重复推导:
- 场景矩阵: AQ-014 第一阶段矩阵设计 (msg_f1d367297efd)
  · M2 单边下跌+AI HOLD [R]: trend_confirmation 翻转被 AQ-012A 拦截
    (24h 负→禁翻 BUY); 周期级回放断言不开多。组件级门禁已由
    tests/unit/test_aq012a_* 覆盖 (E1), 本文件补周期级驱动 (E2)。
  · M6 闪崩 [N, 涉 AQ-009#5]: 持多时单周期 -5%+ → 止损/强平路径
    完整; 不出现"撤保护后崩溃跳过平仓"; 无 NaN 价格入账。
- AQ-012A 技术翻转趋势对齐门禁 (提交 1cb2927, v4.1.0 四修复之一)。

全部跑在 tests/harness 装置上: 真实 TradingBot + FakeExchange +
FakeClock + SyntheticMarket, 不触网、不读 .env。
"""

import math
from dataclasses import replace
from datetime import datetime
from typing import List

import pytest

from tests.harness.runner import ScenarioRunner, build_harness_config
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"


def _market(phases: List[tuple], **kwargs) -> SyntheticMarket:
    return SyntheticMarket(
        phases=phases,
        base_price=60000.0,
        bar_pct=0.003,
        base_time=BASE_TIME,
        **kwargs,
    )


# ======================================================================
# M2 周期级: 单边下跌 + AI HOLD → 不开多 (AQ-012A 周期级回归锁)
# ======================================================================


@pytest.mark.asyncio
async def test_m2_downtrend_hold_never_opens_long() -> None:
    """M2 [R]: 单边下跌 + AI HOLD → 无开仓动作、零开仓写、无持仓。"""
    market = _market([("down", 126), ("down", 4)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}] * 3,
        config=build_harness_config(),
    )
    result = await runner.run(3)

    assert result.cycle_errors() == []
    assert all(
        c.action not in ("open_long", "open_short") for c in result.cycles
    ), "单边下跌 + HOLD 不得产生开仓动作"
    assert result.exchange.writes_for("create_order") == [], (
        "M2 周期级锁: HOLD 周期零订单写"
    )
    assert result.exchange.position_snapshot["side"] is None
    assert not any(c.local_has_position for c in result.cycles)
    assert result.exchange.unauthorized_writes(()) == [], (
        "M2 不应有任何写操作 (连保护单/杠杆写都不应有)"
    )


@pytest.mark.asyncio
async def test_m2_downtrend_low_confidence_buy_still_blocked() -> None:
    """M2 补充 [R]: 下跌市 + 低置信 BUY (0.5 < 0.65 门禁) → 不开多。

    AQ-012A 的周期级对偶: 即使 AI 给出方向, 门禁不过也不开仓;
    与 test_aq012a_* 组件级断言互为印证。
    """
    market = _market([("down", 126), ("down", 4)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.5}] * 2,
        config=build_harness_config(),
    )
    result = await runner.run(2)

    assert result.cycle_errors() == []
    assert result.exchange.position_snapshot["side"] is None
    assert result.exchange.writes_for("create_order") == []


# ======================================================================
# M6 闪崩: 持多 + 单周期 -5%+ → 止损路径完整, 无 NaN 入账
# ======================================================================


@pytest.mark.asyncio
async def test_m6_flash_crash_stop_path_complete_no_nan() -> None:
    """M6 [N]: 闪崩 (单根 -6%) → 止损触发成交、台账落库、无 NaN。

    判定基准 (矩阵 M6): 持多时止损/强平路径完整; 不出现
    "撤保护后崩溃跳过平仓" (AQ-009#5 相关); 无 NaN 价格入账。
    """
    market = _market([("up", 124), ("crash", 8)], crash_pct=0.06)
    config = build_harness_config()
    # TP 拉远 (100R), 确保考察的是止损路径而非止盈
    config.stop_loss = replace(config.stop_loss, take_profit_rr_multiple=100.0)
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}]
        + [{"signal": "HOLD", "confidence": 0.5}] * 7,
        config=config,
    )
    result = await runner.run(8)

    assert result.cycle_errors() == []
    ex = result.exchange

    # 1) 止损单实际触发成交, 成交价不高于触发价 (缺口按开盘价方向)
    filled_sls = [o for o in ex.orders_of_kind("stop_loss") if o.state == "filled"]
    assert filled_sls, "闪崩应触发止损成交, 不允许崩溃跳过平仓"
    for sl in filled_sls:
        assert sl.trigger_price is not None
        assert sl.avg_px <= sl.trigger_price + 1e-9
        assert math.isfinite(sl.avg_px)

    # 2) 交易所侧仓位已平 (无"撤保护后崩溃跳过平仓"式残留)
    assert ex.position_snapshot["side"] is None

    # 3) 台账: 恰好一条平仓, 价格/PnL 有限 (无 NaN 入账)
    closes = [t for t in result.trade_history() if t.get("type") == "close"]
    assert len(closes) == 1, "闪崩止损应恰好落库一条平仓"
    assert math.isfinite(closes[0]["price"])
    assert math.isfinite(closes[0]["pnl"])
    assert closes[0]["price"] > 0

    # 4) 全部订单成交价有限
    for o in ex.orders_of_kind("order") + filled_sls:
        if o.state == "filled":
            assert math.isfinite(o.avg_px), "NaN 价格不得入账"