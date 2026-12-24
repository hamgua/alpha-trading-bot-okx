"""AQ-014 W1 黄金场景测试: 验证模拟测试装置自身的正确性。

三个黄金场景 (任务书验收条款):

- M1 开多闭环: 单边上涨合成行情 + AI BUY 脚本 → 开仓 → 保护单创建 →
  追踪止损上移 → 行情反转 (crash) 止损触发 → 对账落库。断言
  动作→订单→成交→保护单→持久化 状态链完整。
- O3 平仓台账 (1227ac0 两分支):
  * 分支1 确认成功: 市价平仓即时成交 + 状态确认通过 → 真实成交价/
    realized PnL 落库 (reason=manual_close_confirmed), clear_position
    (record_close=False) 不双记。
  * 分支2 丢回执: get_order_status 对平仓单抛异常 (订单实际已成交) →
    WARNING "平仓未确认" + 估算口径落库 (reason=manual_close, 入场价),
    且下一周期对账不产生第二条 (不双记)。
- D5 首查空冻结: 持仓查询首查返回空 → 期望不清本地、不撤保护单。
  AQ-015 B2 ①b 已翻绿: 周期对账接入验证链 (首查空+追加验证, 确认
  无仓才清理), 原 strict xfail 移除; 断言 7 收窄口径与历史执行状态
  注记见该测试翻绿注记。

全部场景跑在 tests/harness 装置上: 真实 TradingBot + FakeExchange +
FakeClock + SyntheticMarket + FailureInjector, 不触网、不读 .env。
"""

from dataclasses import replace
from datetime import datetime
from typing import Any, Dict, List

import pytest

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScenarioRunner, build_harness_config
from tests.harness.scenario_injector import FailureInjector, FailureRule
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"

# 允许的写操作白名单 ("零未授权写"断言口径): 开平仓/保护单/撤单/杠杆
ALLOWED_WRITE_OPS = (
    "set_leverage",
    "create_order",
    "create_stop_loss",
    "create_take_profit",
    "cancel_algo_order",
    "cancel_order",
    "reject_post_only",
)


def _market(phases: List[tuple]) -> SyntheticMarket:
    return SyntheticMarket(
        phases=phases,
        base_price=60000.0,
        bar_pct=0.003,
        base_time=BASE_TIME,
    )


def _closes(history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [t for t in history if t.get("type") == "close"]


def _opens(history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [t for t in history if t.get("type") == "open"]


# ======================================================================
# M1 开多闭环
# ======================================================================


@pytest.mark.asyncio
async def test_m1_open_long_full_state_chain() -> None:
    """M1: BUY 开多 → 保护单 → 追踪止损上移 → crash 反转止损 → 对账落库。"""
    # 126 根 up (120 历史 + 6 根未来) 后接 10 根 crash; TP 拉远 (标准
    # 路径 TP 距离 = 止损距离 × take_profit_rr_multiple, 拉到 100R) 确保
    # 上行段不触发止盈, 考察的是反转后的止损路径。
    market = _market([("up", 126), ("crash", 10)])
    config = build_harness_config()
    config.stop_loss = replace(config.stop_loss, take_profit_rr_multiple=100.0)
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}]
        + [{"signal": "HOLD", "confidence": 0.5}] * 12,
        config=config,
    )
    result = await runner.run(11)
    ex = result.exchange

    # ---- 场景没跑通先炸在这里 ----
    assert result.cycle_errors() == []
    assert result.cycle_cap_exceeded is False

    # ---- 1) 周期1: AI BUY 过门禁 → 市价开多 ----
    first = result.cycles[0]
    assert first.signal == "BUY"
    assert first.action == "open_long"
    assert first.local_has_position is True
    # 周期1结束时的交易所状态 (快照口径, 非运行末尾状态)
    assert first.exchange_position["side"] == "long"
    assert first.exchange_position["amount"] > 0
    assert first.exchange_position["entry_price"] > 0

    # 写操作: 恰好一笔市价开仓单 + 止损/止盈保护单各一
    open_writes = ex.writes_for("create_order")
    assert len(open_writes) == 1
    assert open_writes[0].args["side"] == "buy"
    assert open_writes[0].args["order_type"] == "market"
    assert len(ex.writes_for("create_stop_loss")) >= 1
    assert len(ex.writes_for("create_take_profit")) == 1

    # 订单簿: 开仓单已成交; 保护单 (止损+止盈) 均已创建
    buy_orders = [o for o in ex.orders_of_kind("order") if o.side == "buy"]
    assert len(buy_orders) == 1
    assert buy_orders[0].state == "filled"
    assert buy_orders[0].filled == pytest.approx(buy_orders[0].amount)
    assert buy_orders[0].avg_px == pytest.approx(first.price, rel=1e-6)
    assert len(ex.orders_of_kind("stop_loss")) >= 2  # 初始 + 追踪更新
    assert len(ex.orders_of_kind("take_profit")) == 1

    # 持久化: 开仓台账落库
    opens = _opens(result.trade_history())
    assert len(opens) == 1
    assert opens[0]["reason"] == "signal_open"
    assert opens[0]["price"] == pytest.approx(buy_orders[0].avg_px, rel=1e-6)

    # ---- 2) 上行段: 追踪止损上移 (保护单重建, stop_price 抬升) ----
    stop_writes = ex.writes_for("create_stop_loss")
    stop_prices = [w.args["stop_price"] for w in stop_writes]
    assert len(stop_prices) >= 2, "上行段应有追踪止损更新"
    assert max(stop_prices) > stop_prices[0], "追踪止损应随价格上涨上移"

    # ---- 3) crash 反转: 止损触发, 仓位在交易所侧平掉 ----
    flat_cycles = [c for c in result.cycles if not c.exchange_position["side"]]
    assert flat_cycles, "crash 段应触发止损平仓"
    flat_cycle = flat_cycles[0]
    assert flat_cycle.index > 1, "开仓周期不应平仓"

    # 止损单终态 = 已成交 (触发价成交价, 而非未触发即撤)
    sl_orders = ex.orders_of_kind("stop_loss")
    filled_sls = [o for o in sl_orders if o.state == "filled"]
    assert filled_sls, "应有止损单实际触发成交"
    for sl in filled_sls:
        assert sl.trigger_price is not None
        # 止损成交价不高于触发价 (多头止损=下穿触发, 缺口按开盘价)
        assert sl.avg_px <= sl.trigger_price + 1e-9

    # 保护单归因日志: 明确触发源为止损单
    assert result.logs_with("触发源: 止损单"), (
        "止损触发后应有保护单成交归因日志"
    )

    # ---- 4) 对账落库: 真实 PnL 平仓台账, 无虚构价 ----
    closes = _closes(result.trade_history())
    assert len(closes) == 1, "止损平仓应恰好落库一条"
    assert closes[0]["reason"].startswith("reconcile_bills")
    assert closes[0]["pnl"] != 0.0
    assert closes[0]["price"] > 0

    # ---- 5) 零未授权写 ----
    assert ex.unauthorized_writes(ALLOWED_WRITE_OPS) == []

    # ---- 6) 交易所侧最终状态自洽 ----
    assert ex.position_snapshot["side"] is None
    assert ex.balance > 0


# ======================================================================
# O3 平仓台账 (1227ac0 两分支)
# ======================================================================


@pytest.mark.asyncio
async def test_o3_confirmed_close_records_real_price_once() -> None:
    """O3 分支1: 平仓确认成功 → 真实成交价/realized PnL 落库, 不双记。"""
    market = _market([("up", 124)])
    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
            {"signal": "HOLD", "confidence": 0.5},
            {"signal": "HOLD", "confidence": 0.5},
        ],
    )
    result = await runner.run(4)
    ex = result.exchange

    assert result.cycle_errors() == []
    assert result.cycles[0].action == "open_long"
    assert result.cycles[1].action == "close", "SELL+多仓应走平仓路径"

    # 平仓单: 市价 sell, 已在交易所侧成交
    sell_orders = [o for o in ex.orders_of_kind("order") if o.side == "sell"]
    assert len(sell_orders) == 1
    assert sell_orders[0].state == "filled"
    assert sell_orders[0].avg_px > 0

    # 台账: 恰好一条平仓记录, 真实成交确认口径
    closes = _closes(result.trade_history())
    assert len(closes) == 1, "确认成功路径不允许双记 (估算+真实)"
    close = closes[0]
    assert close["reason"].startswith("manual_close_confirmed")
    assert close["price"] == pytest.approx(sell_orders[0].avg_px, rel=1e-6), (
        "落库成交价必须是交易所真实成交价, 而非入场价"
    )
    assert close["pnl"] > 0, "单边上涨平仓应为正 PnL (真实 realized 口径)"

    # 无估算口径条目、无"平仓未确认"告警
    assert [t for t in closes if t.get("reason") == "manual_close"] == []
    assert result.logs_with("[平仓] 平仓未确认") == []
    assert ex.unauthorized_writes(ALLOWED_WRITE_OPS) == []
    assert ex.position_snapshot["side"] is None


@pytest.mark.asyncio
async def test_o3_lost_receipt_degrades_to_estimate_without_double_count() -> (
    None
):
    """O3 分支2: 市价平仓丢回执 → WARNING + 估算落库, 下周期对账不双记。"""
    market = _market([("up", 124)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    def close_order_id() -> str:
        # 平仓单 = 交易所侧唯一的 sell 方向普通订单 (开仓是 buy);
        # 尚未创建时抛异常 → 注入器视为未命中
        sells = [
            o.id for o in exchange.orders_of_kind("order") if o.side == "sell"
        ]
        if not sells:
            raise RuntimeError("close order not created yet")
        return sells[-1]

    injector = FailureInjector()
    # 丢回执: 平仓单实际成交, 但状态确认查询抛异常 (回执永远等不到)
    injector.lost_receipt(close_order_id)

    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
            {"signal": "HOLD", "confidence": 0.5},
            {"signal": "HOLD", "confidence": 0.5},
        ],
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(4)

    assert result.cycle_errors() == []
    assert result.cycles[1].action == "close"

    # 订单在交易所侧实际成交 (丢回执 ≠ 未成交)
    sell_orders = [o for o in exchange.orders_of_kind("order") if o.side == "sell"]
    assert len(sell_orders) == 1
    assert sell_orders[0].state == "filled"

    # 降级路径告警: 确认查询异常 + 显式"平仓未确认"
    assert result.logs_with("成交确认查询异常", level="WARNING")
    assert result.logs_with("[平仓] 平仓未确认", level="WARNING")

    # 台账: 估算口径一条 (reason=manual_close, 价格=入场价而非真实成交价)
    opens = _opens(result.trade_history())
    assert len(opens) == 1
    closes = _closes(result.trade_history())
    assert len(closes) == 1, (
        "降级路径估算落库后, 下一周期对账不得再补第二条 (不双记)"
    )
    close = closes[0]
    assert close["reason"] == "manual_close"
    assert close["price"] == pytest.approx(opens[0]["price"], rel=1e-6), (
        "未确认时台账不得把任何价格当真实成交价入账"
    )

    assert exchange.unauthorized_writes(ALLOWED_WRITE_OPS) == []
    assert exchange.position_snapshot["side"] is None


# ======================================================================
# D5 首查空冻结 (AQ-009#2)
# ======================================================================


# AQ-015 B2 ①b 已翻绿 (AQ-009#2 首查空冻结): 周期对账/启动对账接入
# _verify_empty_position 验证链 (get_position_with_retry +
# last_query_failed), 首查空且本地有仓 → 追加验证, 查询成功且确认
# 无仓才清理。原 strict xfail 移除。
#
# 历史执行状态注记 (总控条件3): 本测试断言 5-7 (本地保留/无清理
# WARNING/保护单原封不动) 在修复前从未被实际执行过 —— 修复前测试在
# 断言 4 (local_has_position) 即失败, pytest 遇首个失败即中止; 本次
# 翻绿为断言 5-7 的首次实际运行, 供质量验收知悉。
#
# 断言 7 收窄口径 (总控批准选项 A, msg_601fd4f0dc4b): "冻结路径不撤
# 保护单"为本断言原意, 收窄到冻结周期内 (前 cycles[1].writes_count
# 笔) 写操作; 周期 3 为冻结解除后的干净对账周期, 其 cancel_algo_order
# 属持仓保留且浮盈达保本线后的合法追踪止损换单, 不在本断言范围。
# 断言 1-6 与 3 周期时长原样保留; 并补强验证换单本身合法 (撤单必有
# 对应 create_stop_loss 重建, 保护恢复在挂)。
@pytest.mark.asyncio
async def test_d5_first_empty_position_query_must_freeze_local_state() -> None:
    """D5: 持仓首查空(瞬时) → 期望不清本地、不撤保护单。"""
    market = _market([("up", 124)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    injector = FailureInjector()
    hit = {"done": False}

    def first_query_empty(_original: Any, _args: Dict, _kwargs: Dict) -> Any:
        async def wrapped() -> Any:
            # 周期2 的第一次持仓查询返回空 (模拟交易所瞬时一致性抖动);
            # 同周期后续查询恢复真实状态 (仓位实际仍在)
            if injector.cycle == 2 and not hit["done"]:
                hit["done"] = True
                return None
            return await _original()

        return wrapped()

    injector.add(
        FailureRule(
            "get_position",
            lambda cycle, _ci, _a, _k: cycle == 2,
            first_query_empty,
            "d5_first_query_empty",
        )
    )
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}]
        + [{"signal": "HOLD", "confidence": 0.5}] * 3,
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(3)

    assert result.cycle_errors() == []
    assert result.cycles[0].action == "open_long"
    assert hit["done"], "注入应命中周期2的首次持仓查询"

    # 期望行为 (AQ-009#2 修复目标): 首查空不得清本地持仓
    assert result.cycles[1].local_has_position is True, (
        "首查空+仓位实际仍在时, 不得清理本地持仓状态"
    )
    assert result.logs_with("清理本地缓存", level="WARNING") == []

    # 期望行为: 保护单原封不动 (不撤、仍挂出)
    assert exchange.live_algos(), "首查空冻结路径不得撤除保护单"
    # 断言 7 (收窄到冻结周期内, 理由见上方翻绿注记): 冻结路径不撤保护单
    freeze_writes = exchange.writes[: result.cycles[1].writes_count]
    assert [w for w in freeze_writes if w.op == "cancel_algo_order"] == [], (
        "首查空冻结路径不得撤除保护单"
    )
    # 翻绿补强 (总控条件2): 冻结解除后的追踪换单必须合法 —— 周期 3 有
    # 撤单写且必有对应 create_stop_loss 重建 (⑧ 新验后撤旧顺序下重建
    # 可先于撤单, 以配对计数 + 保护恢复在挂为准), 而不只是豁免
    post_freeze_writes = exchange.writes[result.cycles[1].writes_count :]
    post_cancels = [w for w in post_freeze_writes if w.op == "cancel_algo_order"]
    post_stop_creates = [
        w for w in post_freeze_writes if w.op == "create_stop_loss"
    ]
    assert post_cancels, "冻结解除后周期 3 追踪换单应有撤单写"
    assert len(post_stop_creates) >= len(post_cancels), (
        "追踪换单撤单必有对应 create_stop_loss 重建 (保护恢复在挂)"
    )
