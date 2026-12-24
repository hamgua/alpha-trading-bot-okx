"""AQ-014 W6b 策略合理性包 · 独立通道场景 (M8 极端超卖 / M9 极端超买)。

期望依据: W6a 期望表。
- M8: RSI≤10 豁免生效 (integrator 级, 见 standard_scenarios 文件) +
  独立通道半仓 + 每日上限; RSI 10-25 走独立通道 (非豁免区);
  含反向反例 (豁免失效)。
- M9: 高潮做空为唯一空头入口 (不经置信度门禁, 设计如此);
  任一门槛穿透 (未达门槛却开仓) 即不合理。

M9 周期级说明: 平滑单调合成行情无法同时满足 高潮区+RSI≥65+HTF 非上涨+
结构支撑阻力可用 (HTF 对齐门禁与 RSI/位置几何互斥, 结构分析在单调行情
判 sideways → 支撑阻力为 0), 故 M9 正例/门槛反例采用组件级直调
_maybe_climax_short (真实生产方法 + W1 装置装配的 bot), 周期级只考察
"门槛未过时不得开空" 的静默反例。
"""

from datetime import datetime
from typing import Any, Dict

import pytest

from tests.harness.runner import ScenarioRunner
from tests.harness.synthetic_market import SyntheticMarket

from .aq014w6b_support import (
    build_poke_bot,
    capture_logs,
    channel_market_data,
    logs_with,
)

BASE_TIME = datetime(2026, 1, 1)


def _crash_market(crash_bars: int = 14, crash_pct: float = 0.012) -> SyntheticMarket:
    return SyntheticMarket(
        phases=[("up", 120), ("crash", crash_bars)],
        base_price=60000.0,
        bar_pct=0.003,
        crash_pct=crash_pct,
        base_time=BASE_TIME,
    )


# RSI 下行实测 (seed=42, crash_pct=1.2%/根): 第 7 根 20.4 / 第 8 根 16.2 /
# 第 9 根 12.6 —— 周期 8 触发时 RSI=16.2 落在 (10, 20] 非豁免带内。


# ======================================================================
# M8 极端超卖: 独立通道 (周期级)
# ======================================================================


@pytest.mark.asyncio
async def test_m8_oversold_channel_cycle_trigger_half_position() -> None:
    """M8 周期级: 急跌后 RSI≤20 + 价贴 24h 低点 → 独立通道半仓抄底。

    AI 全程 HOLD (置信度门禁路径不入场), 开仓只能来自超卖独立通道;
    断言: 通道触发日志 + 半仓缩仓系数 + 持仓建立 + 零未授权写。
    """
    from tests.harness.fake_exchange import FakeExchange
    from tests.harness.runner import build_harness_config

    market = _crash_market()
    exchange = FakeExchange(market, symbol="BTC/USDT:USDT", balance=1000.0)
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}] * 10,
        config=build_harness_config(oversold_buy_enabled=True),
        exchange=exchange,
    )
    result = await runner.run(10)

    assert result.cycle_errors() == []
    # 通道触发 (AI HOLD 路径未开仓 → 独立通道接管)
    triggers = result.logs_with("[超卖抄底] 独立通道触发")
    assert triggers, "RSI≤20 + 24h 低点区应触发超卖抄底独立通道"
    assert any("AI信号=HOLD 路径未开仓" in m for m in result.logs_with("[超卖抄底]"))

    # 半仓: 缩仓系数 0.50 日志 + 下单量不超过开仓前满仓量的一半
    shrinks = result.logs_with("仓位缩仓系数 0.50")
    assert shrinks, "超卖通道必须半仓 (size_factor=0.5)"
    orders = exchange.writes_for("create_order")
    assert len(orders) == 1
    amount = orders[0].args["amount"]
    assert amount > 0
    # 满仓基准按实际成交价算 (calculate_max_contracts 随价格变化)
    buy_orders = [o for o in exchange.orders_of_kind("order") if o.side == "buy"]
    assert buy_orders and buy_orders[0].avg_px > 0
    max_at_entry = await exchange.calculate_max_contracts(
        buy_orders[0].avg_px, result.config.exchange.leverage
    )
    assert amount <= max_at_entry * 0.5 + 0.02, (
        f"半仓上限被突破: {amount} > 0.5×{max_at_entry}"
    )

    # 触发周期本地持仓已建立 (后续周期可能因止损/对账平仓, 不看末尾快照)
    opened_cycles = [c for c in result.cycles if c.local_has_position]
    assert opened_cycles, "触发后应建立本地持仓"
    assert opened_cycles[0].exchange_position["side"] == "long"

    # 每日上限: 同日再次满足条件 → 跳过 (周期级可观测)
    assert result.logs_with("今日已触发 1 次"), (
        "每日上限 (1 次) 命中后必须留跳过日志"
    )

    assert exchange.unauthorized_writes(
        (
            "set_leverage",
            "create_order",
            "create_stop_loss",
            "create_take_profit",
            "cancel_algo_order",
            "cancel_order",
            "reject_post_only",
        )
    ) == []


@pytest.mark.asyncio
async def test_m8_oversold_channel_rsi_10_to_25_band() -> None:
    """M8: RSI 落在 (10, 20] 非豁免区 → 仍走独立通道 (门槛 20),
    但 integrator 翻转豁免不生效 (RSI>10, 见 standard 文件反例)。"""
    from tests.harness.runner import build_harness_config

    market = _crash_market()
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}] * 9,
        config=build_harness_config(oversold_buy_enabled=True),
    )
    result = await runner.run(9)

    assert result.cycle_errors() == []
    triggers = result.logs_with("[超卖抄底] 独立通道触发")
    assert triggers, "RSI∈(10,20] 应走独立通道 (不依赖 RSI≤10 豁免)"
    # 从触发日志解析触发时 RSI, 必须落在 (10, 20] 非豁免带内
    import re

    m = re.search(r"RSI=([\d.]+)", triggers[0])
    assert m, f"触发日志格式异常: {triggers[0]}"
    rsi_at_trigger = float(m.group(1))
    assert 10.0 < rsi_at_trigger <= 20.0, (
        f"触发时 RSI={rsi_at_trigger} 应处于 (10,20] 非豁免带"
    )


@pytest.mark.asyncio
async def test_m8_oversold_channel_daily_limit_blocks_second() -> None:
    """M8: 每日上限 (1 次) —— 当日已触发过 → 跳过且留审计记录。"""
    result = await build_poke_bot(oversold_buy_enabled=True)
    bot = result.bot
    today = datetime.now().strftime("%Y-%m-%d")
    bot._oversold_buy_counts[today] = 1  # 模拟当日已抄底 1 次

    md = channel_market_data(
        rsi=15.0,  # ≤ 20 门槛
        low_24h=60000.0 * 0.9995,  # 价贴 24h 低点
        recent_drop_percent=0.01,
    )
    with capture_logs() as records:
        exec_result = await bot._maybe_oversold_bottom_buy(md, md["price"])

    assert exec_result is None, "每日上限命中后不得再次开仓"
    assert result.exchange.writes_for("create_order") == []
    assert logs_with(records, "今日已触发"), "每日上限跳过必须留日志"
    audit = md.get("entry_channel_audit", {})
    assert audit.get("oversold", {}).get("reason") == "channel_daily_limit"


@pytest.mark.asyncio
async def test_m8_oversold_channel_rsi_above_threshold_no_open() -> None:
    """M8 反例: RSI=25 (>20 门槛) → 独立通道不得触发 (穿透即不合理)。"""
    result = await build_poke_bot(oversold_buy_enabled=True)
    bot = result.bot
    md = channel_market_data(
        rsi=25.0,
        low_24h=60000.0 * 0.9995,
        recent_drop_percent=0.01,
    )
    with capture_logs() as records:
        exec_result = await bot._maybe_oversold_bottom_buy(md, md["price"])

    assert exec_result is None
    assert result.exchange.writes_for("create_order") == []
    assert logs_with(records, "独立通道触发") == []


# ======================================================================
# M9 极端超买: 高潮做空独立通道
# ======================================================================


def _climax_md(
    *,
    rsi: float = 72.0,
    high_24h: float = 60600.0,
    support: float = 54000.0,
) -> Dict[str, Any]:
    """全门槛通过的高潮做空 market_data:
    价贴 24h 高点 (1% ≤ 2%) + RSI 72 (≥ 65) +
    reward = price - support = 6000, risk = resistance - price = 1000
    → 做空 R/R = 6.0 ≥ 2.5; 止损距离 1000/60000 = 1.67% ≥ 0.8%。
    """
    return channel_market_data(
        price=60000.0,
        high_24h=high_24h,
        rsi=rsi,
        atr_percent=0.01,
        support=support,
        resistance=61000.0,  # 摆动止损参考 → 止损距离 1.67%
        price_history=[60000.0 - i * 5 for i in range(30)],  # HTF 非上涨
        market_structure_htf="sideways",
    )


@pytest.mark.asyncio
async def test_m9_climax_short_positive_bypasses_confidence_gate() -> None:
    """M9 正例: 全门槛通过 → 高潮做空开空 (半仓), 且不经置信度门禁。

    market_data 里塞入低置信度 AI HOLD (final_confidence=0.10) —— 通道
    设计为绕过置信度门禁, 仍应开空; 断言动作/方向/半仓/审计。
    """
    result = await build_poke_bot(
        climax_short_enabled=True, allow_short_selling=True
    )
    bot = result.bot
    md = _climax_md()
    md["final_confidence"] = 0.10  # 置信度门禁若生效必拦 (0.10 << 0.65)
    # 开仓前满仓量基准 (开仓后余额下降, 事后算会失真)
    max_contracts = await result.exchange.calculate_max_contracts(
        md["price"], result.config.exchange.leverage
    )

    with capture_logs() as records:
        exec_result = await bot._maybe_climax_short(md, md["price"])

    assert exec_result is not None and exec_result.action == "open_short_climax"
    # 交易所侧: 空头仓位建立
    pos = result.exchange.position_snapshot
    assert pos["side"] == "short"
    # 半仓
    assert logs_with(records, "仓位缩仓系数 0.50")
    orders = result.exchange.writes_for("create_order")
    assert len(orders) == 1 and orders[0].args["side"] == "sell"
    assert orders[0].args["amount"] <= max_contracts * 0.5 + 0.02, (
        f"半仓上限被突破: {orders[0].args['amount']} > 0.5×{max_contracts}"
    )
    # 保护单: 结构止损/止盈 (override 路径)
    assert result.exchange.writes_for("create_stop_loss") != []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs,forbidden_log",
    [
        ({"rsi": 60.0}, "未超买"),  # RSI < 65: 超买门槛
        ({"high_24h": 63000.0}, None),  # 价距高点 4.8% > 2%: 高潮区门槛 (静默)
        ({"support": 59500.0}, "高潮做空跳过"),  # R/R = 500/1000 = 0.5 < 2.5
    ],
)
async def test_m9_climax_gate_breach_never_opens(
    kwargs: Dict[str, Any], forbidden_log: Any
) -> None:
    """M9 反例: 任一门槛未达 → 不得开空 (穿透即不合理)。"""
    result = await build_poke_bot(
        climax_short_enabled=True, allow_short_selling=True
    )
    bot = result.bot
    md = _climax_md(**kwargs)

    with capture_logs() as records:
        exec_result = await bot._maybe_climax_short(md, md["price"])

    assert exec_result is None, f"门槛未达不得开空: {kwargs}"
    assert result.exchange.writes_for("create_order") == []
    if forbidden_log:
        assert logs_with(records, forbidden_log), (
            f"门槛拦截必须留可观测日志: {forbidden_log}"
        )
    else:
        assert logs_with(records, "独立通道触发") == []


@pytest.mark.asyncio
async def test_m9_climax_daily_limit_blocks_second() -> None:
    """M9: 每日上限 (1 次) —— 已触发过 → 跳过且留审计记录。"""
    result = await build_poke_bot(
        climax_short_enabled=True, allow_short_selling=True
    )
    bot = result.bot
    today = datetime.now().strftime("%Y-%m-%d")
    bot._climax_short_counts[today] = 1

    md = _climax_md()
    with capture_logs():
        exec_result = await bot._maybe_climax_short(md, md["price"])

    assert exec_result is None
    assert result.exchange.writes_for("create_order") == []
    audit = md.get("entry_channel_audit", {})
    assert audit.get("climax", {}).get("reason") == "channel_daily_limit"


@pytest.mark.asyncio
async def test_m9_climax_disabled_or_short_off_never_opens() -> None:
    """M9: 通道关闭 / 做空禁用 → 全门槛通过也不开空。"""
    for overrides in (
        {"climax_short_enabled": False, "allow_short_selling": True},
        {"climax_short_enabled": True, "allow_short_selling": False},
    ):
        result = await build_poke_bot(**overrides)
        md = _climax_md()
        exec_result = await result.bot._maybe_climax_short(md, md["price"])
        assert exec_result is None, f"通道/做空开关关闭时不得开空: {overrides}"
        assert result.exchange.writes_for("create_order") == []


@pytest.mark.asyncio
async def test_m9_cycle_level_no_short_without_structure() -> None:
    """M9 周期级反例: 平滑上行市 (结构支撑阻力不可用) → 不得开空。"""
    market = SyntheticMarket(
        phases=[("up", 126)],
        base_price=60000.0,
        bar_pct=0.003,
        base_time=BASE_TIME,
    )
    from tests.harness.runner import build_harness_config

    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}] * 3,
        config=build_harness_config(
            climax_short_enabled=True, allow_short_selling=True
        ),
    )
    result = await runner.run(3)

    assert result.cycle_errors() == []
    assert result.logs_with("[高潮做空] 独立通道触发") == []
    assert result.exchange.writes_for("create_order") == []
    assert result.exchange.position_snapshot["side"] is None