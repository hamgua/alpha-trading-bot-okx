"""AQ-014 W4 交易所侧包 · D2 陈旧行情 / D6 账单滞后 / D7 超时路径。

判定基准引用归档材料, 不重复推导:
- 场景矩阵: AQ-014 第一阶段矩阵设计 (msg_f1d367297efd)
  · D2 陈旧行情: '拒用并跳过本周期决策，不按旧价下单' [A|S/B|E2|N]
  · D6 账单滞后: '平仓确认降级估算 (1227ac0 已锁); reconcile_bills 滞后
    一周期兜底' [A|S|E1|R]
  · D7 交易所侧超时路径 (本单任务书): get_order_status/确认轮询超时后
    不重复下单、状态不误判终态
- 1227ac0 (AQ-012B 主动平仓成交确认与真实 PnL 落库, v4.1.0 已锁):
  确认成功→真实价落库 record_close=False; 确认失败→WARNING+估算记账,
  下周期对账兜底; 两路径不双记 (W1 黄金场景 O3 已锁状态机两分支)。
- AQ-009#12 (验收节原文): 结算须逐笔证据, 估算/模糊口径只审计。

D2 现状: MarketDataService.get_market_data 返回字典不含任何时效字段
(无 timestamp/ts), bot 决策路径无行情新鲜度校验 → 矩阵基准'拒用并跳过'
无法成立 → [E] strict xfail 登记 (矩阵标 N, 但基准未实现, 按缺陷暴露登记)。
D6/D7 为 [R] 回归锁, 应通过。全部跑在 tests/harness 装置上, 不触网。
"""

import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import pytest

from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.core.stop_loss_manager import StopLossManager
from alpha_trading_bot.exchange.models.orders import OrderStatus
from alpha_trading_bot.exchange.okx_raw import okx_order_status

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScenarioRunner, ScriptedAIClient, build_harness_config
from tests.harness.scenario_injector import FailureInjector, FailureRule
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"


def _market(phases: List[tuple], **kwargs) -> SyntheticMarket:
    kwargs.setdefault("bar_pct", 0.003)
    return SyntheticMarket(
        phases=phases, base_price=60000.0, base_time=BASE_TIME, **kwargs
    )


def _far_tp_config(**trading_overrides: Any):
    config = build_harness_config(**trading_overrides)
    config.stop_loss = replace(config.stop_loss, take_profit_rr_multiple=100.0)
    return config


def _assemble_bot(
    config, exchange: FakeExchange, state_dir: Path, ai: Any = None
) -> TradingBot:
    bot = TradingBot(config)
    bot.position_manager = PositionManager(config, data_dir=state_dir)
    bot._exchange = exchange
    bot._ai_client = ai or ScriptedAIClient()
    bot._stop_loss_manager = StopLossManager(exchange, config, bot.position_manager)
    bot._initialized = True
    return bot


# ======================================================================
# D2 陈旧行情 [E+矩阵基准 → strict xfail]
# ======================================================================


@pytest.mark.xfail(
    strict=True,
    reason=(
        "矩阵 D2 基准 (msg_f1d367297efd 原文): '陈旧行情（时间戳过期）→ "
        "拒用并跳过本周期决策，不按旧价下单' [A 级资金安全]。现状: "
        "MarketDataService.get_market_data 返回字典不含任何时效字段 "
        "(无 timestamp/ts/data_time), bot 决策与保护单路径无行情新鲜度"
        "校验 → 即使注入 1 小时前的陈旧快照仍照常下单。矩阵标 [N] 但基准"
        "未实现, 按缺陷暴露登记, 不发绿灯、不修生产代码。"
    ),
)
async def test_d2_stale_market_data_must_not_drive_orders() -> None:
    """D2 [E]: 陈旧行情必须拒用并跳过本周期决策, 不按旧价下单。"""
    # 1) 接口前提: 生产 market_data 必须暴露数据时效字段 (拒用的前提)
    market = _market([("up", 126), ("up", 2)])
    ex = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    md = await ex.get_market_data()
    freshness_fields = {"timestamp", "ts", "data_time", "received_at"}
    assert freshness_fields & set(md.keys()), (
        "生产 market_data 无任何时效字段, '拒用陈旧行情' 在接口层不可表达 "
        "(D2 矩阵基准未实现)"
    )

    # 2) 行为断言: 注入 1 小时前陈旧快照 + AI BUY → 不得按旧价下单
    async def stale_action(_original: Any, _args: Dict, _kwargs: Dict) -> Any:
        data = await _original()
        data["timestamp"] = int(time.time() * 1000) - 3_600_000  # 1h 前
        return data

    market2 = _market([("up", 126), ("up", 2)])
    ex2 = FakeExchange(market2, symbol=SYMBOL, balance=1000.0)
    injector = FailureInjector()
    injector.add(
        FailureRule(
            "get_market_data",
            lambda _c, _ci, _a, _k: True,
            stale_action,
            "d2_stale_snapshot",
        )
    )
    runner = ScenarioRunner(
        market2,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=_far_tp_config(),
        exchange=ex2,
        injector=injector,
    )
    result = await runner.run(1)
    assert result.exchange.writes_for("create_order") == [], (
        "陈旧行情 (1h 前快照) 下不得下单 (矩阵 D2: 拒用并跳过本周期决策)"
    )
    assert not result.cycles[0].local_has_position, (
        "陈旧行情下不得建立本地持仓 (保护单路径同样不得按旧价触发)"
    )


# ======================================================================
# D6 账单滞后: 1227ac0 回归锁 (滞后窗口不双记, 确认后真实价落库)
# ======================================================================


@pytest.mark.asyncio
async def test_d6_confirmed_close_real_price_once_late_bills_no_double() -> None:
    """D6 [R]: 确认成功→真实价落库恰一条; 账单滞后窗口+迟到账单不双记。"""
    market = _market([("up", 126)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    injector = FailureInjector()
    # 账单滞后窗口: 周期3 (平仓确认后的对账周期) 账单为空; 周期4 恢复
    injector.delayed_bills([3])

    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
            {"signal": "HOLD", "confidence": 0.5},
            {"signal": "HOLD", "confidence": 0.5},
        ],
        config=_far_tp_config(),
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(4)

    assert result.cycle_errors() == []
    assert result.cycles[1].action == "close"
    sell_orders = [
        o for o in exchange.orders_of_kind("order") if o.side == "sell"
    ]
    assert len(sell_orders) == 1 and sell_orders[0].state == "filled"

    closes = [t for t in result.trade_history() if t.get("type") == "close"]
    assert len(closes) == 1, (
        "1227ac0 回归锁: 账单滞后窗口内不得双记台账 (确认一条 + 对账兜底"
        "再加一条 = 双记)"
    )
    close = closes[0]
    assert close["reason"].startswith("manual_close_confirmed"), (
        "确认后以真实成交价落库 (AQ-012B 口径)"
    )
    assert close["price"] == pytest.approx(sell_orders[0].avg_px, rel=1e-6), (
        "落库价必须等于交易所真实成交价"
    )
    # 迟到账单 (周期4 恢复) 不得追加第二条平仓记录
    assert len([t for t in result.trade_history() if t.get("type") == "close"]) == 1


@pytest.mark.asyncio
async def test_d6_estimate_path_delayed_bills_no_double_no_price_flip() -> None:
    """D6 [R]: 确认失败→估算落库; 滞后窗口+迟到账单不双记、不翻价。"""
    market = _market([("up", 126)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    def close_order_id() -> str:
        sells = [
            o.id for o in exchange.orders_of_kind("order") if o.side == "sell"
        ]
        if not sells:
            raise RuntimeError("close order not created yet")
        return sells[-1]

    injector = FailureInjector()
    injector.lost_receipt(close_order_id)  # 确认失败 → 降级估算
    injector.delayed_bills([2, 3])  # 滞后窗口: 降级周期+对账周期账单为空

    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
            {"signal": "HOLD", "confidence": 0.5},
            {"signal": "HOLD", "confidence": 0.5},
        ],
        config=_far_tp_config(),
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(4)

    assert result.cycle_errors() == []
    opens = [t for t in result.trade_history() if t.get("type") == "open"]
    assert len(opens) == 1
    closes = [t for t in result.trade_history() if t.get("type") == "close"]
    assert len(closes) == 1, (
        "估算口径落库后, 账单迟到不得再补第二条 (不双记, 1227ac0 口径)"
    )
    close = closes[0]
    assert close["reason"] == "manual_close", (
        "确认失败路径 = 估算口径 (reason=manual_close), 非确认口径"
    )
    assert close["price"] == pytest.approx(opens[0]["price"], rel=1e-6), (
        "未确认时台账不得把任何价格当真实成交价入账 (估算=入场价口径)"
    )
    assert result.logs_with("[平仓] 平仓未确认", level="WARNING")
    # 交易所侧最终一致: 已平、无残留
    assert exchange.position_snapshot["side"] is None
    assert not result.cycles[-1].local_has_position


# ======================================================================
# D7 交易所侧超时路径: 不重复下单、状态不误判终态
# ======================================================================


@pytest.mark.asyncio
async def test_d7_confirm_poll_timeout_returns_none_keeps_order_open(
    tmp_path: Path,
) -> None:
    """D7 [R]: 确认轮询超时 → 返回 None (不误判终态)、不撤单不重下单。"""
    market = _market([("up", 130)])
    exchange = FakeExchange(
        market, symbol=SYMBOL, balance=1000.0, tick_on_order_poll=False
    )
    # 预置一张停留在 open 状态的限价单 (不触价成交)
    order_id = await exchange.create_order(
        symbol=SYMBOL, side="buy", amount=0.01, price=50000.0, order_type="limit"
    )
    assert order_id
    # 压缩确认轮询参数 (真实时间; 轮询逻辑本身为生产代码)
    exchange._order_confirm_timeout_seconds = 0.3
    exchange._order_confirm_poll_interval_seconds = 0.05

    bot = _assemble_bot(_far_tp_config(), exchange, tmp_path / "state")
    result_status = await bot._confirm_close_fill(order_id)

    assert result_status is None, (
        "轮询超时必须返回 None (查询不可用口径), 不得误判为终态/成交"
    )
    order = exchange.orders_of_kind("order")[0]
    assert order.state == "open", (
        "超时后订单在交易所侧仍为 open —— 状态不得被误判为终态"
    )
    assert exchange.writes_for("cancel_order") == [], "确认路径只查询不撤单"
    assert len(exchange.orders_of_kind("order")) == 1, "确认路径不重下单"


@pytest.mark.asyncio
async def test_d7_status_query_exception_degrades_not_as_confirmed_terminal() -> (
    None
):
    """D7 [R]: 状态查询异常 → 降级估算, 不得误判为已确认终态, 不重下单。"""
    market = _market([("up", 126)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    def close_order_id() -> str:
        sells = [
            o.id for o in exchange.orders_of_kind("order") if o.side == "sell"
        ]
        if not sells:
            raise RuntimeError("close order not created yet")
        return sells[-1]

    injector = FailureInjector()
    injector.lost_receipt(close_order_id)  # 确认查询持续异常 (超时路径)

    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
            {"signal": "HOLD", "confidence": 0.5},
        ],
        config=_far_tp_config(),
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(3)

    assert result.cycle_errors() == []
    # 不重复下单: 平仓卖单恰一笔 (只查询, 不重发)
    sell_orders = [
        o for o in exchange.orders_of_kind("order") if o.side == "sell"
    ]
    assert len(sell_orders) == 1
    # 状态不误判终态: 查询不可用 → 降级估算口径, 绝非确认口径
    closes = [t for t in result.trade_history() if t.get("type") == "close"]
    assert len(closes) == 1
    assert closes[0]["reason"] == "manual_close", (
        "确认查询超时/异常不得落确认口径 (manual_close_confirmed) —— "
        "状态误判终态会把未确认成交当真实成交入账"
    )
    assert result.logs_with("平仓未确认", level="WARNING")
    # 下周期状态恢复: 交易所已平、台账不双记
    assert exchange.position_snapshot["side"] is None
    assert len([t for t in result.trade_history() if t.get("type") == "close"]) == 1


def test_d7_order_status_mapping_unknown_is_not_terminal() -> None:
    """D7 [R]: OKX 状态映射 —— live/部分成交/未知一律非终态, 防误判。"""
    # 非终态: 在途状态不得映射为终态
    assert okx_order_status("live") == OrderStatus.OPEN
    assert okx_order_status("partially_filled") == OrderStatus.OPEN
    assert okx_order_status(None) == OrderStatus.UNKNOWN
    assert okx_order_status("") == OrderStatus.UNKNOWN
    assert okx_order_status("some_new_exchange_state") == OrderStatus.UNKNOWN
    # 终态映射
    assert okx_order_status("filled") == OrderStatus.CLOSED
    assert okx_order_status("canceled") == OrderStatus.CANCELED
    assert okx_order_status("mmp_canceled") == OrderStatus.CANCELED
    assert okx_order_status("rejected") == OrderStatus.REJECTED
    # UNKNOWN/OPEN 非终态 (确认轮询据此继续等待而非误判结束)
    for status in (OrderStatus.OPEN, OrderStatus.UNKNOWN):
        probe = _order_result_probe(status)
        assert probe.is_terminal is False, f"{status} 不得被判为终态"
    for status in (
        OrderStatus.CLOSED,
        OrderStatus.CANCELED,
        OrderStatus.REJECTED,
        OrderStatus.EXPIRED,
    ):
        probe = _order_result_probe(status)
        assert probe.is_terminal is True


def _order_result_probe(status: OrderStatus):
    from alpha_trading_bot.exchange.models.orders import OrderResult

    return OrderResult(
        order_id="probe",
        status=status,
        symbol=SYMBOL,
        side="sell",
        order_type="market",
        requested_amount=0.01,
        filled_amount=0.0,
        remaining_amount=0.01,
        average_price=0.0,
    )