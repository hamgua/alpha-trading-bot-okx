"""AQ-014 W2 资金安全阻断包 · 持仓与订单场景 (O1-O11)。

判定基准引用归档材料, 不重复推导:
- 场景矩阵: AQ-014 第一阶段矩阵设计 (msg_f1d367297efd) O1-O11 行
- AQ-009 十二项验收节原文 (msg_f9375c71906a): #3 交易意图/腿/reduceOnly、
  #4 单一开仓权、#5 保护覆盖、#12 结算逐笔证据
- AQ-010 交易工程结论 (msg_1a9bb2790def): H-3 保护单先撤后建裸奔窗口、
  H-5 reduce 无确认无 reduceOnly
- W7 沙盒清单 (aq014-w7-sandbox-checklist.md): 1.2 postOnly 四分支、
  1.3 hedge posSide、1.4 reduceOnly 语义

O3 (市价平仓丢回执) 已由 W1 黄金场景覆盖
(test_aq014_harness_golden.py::test_o3_*), 本文件不重复。

[E] 类 (缺陷暴露) 项一律 strict xfail 登记, 不发绿灯、不修生产代码;
反例断言在 xfail reason 中引用归档原文。[R]/[N] 项应通过。

全部跑在 tests/harness 装置上: 真实 TradingBot + FakeExchange +
FakeClock + SyntheticMarket + FailureInjector, 不触网、不读 .env。
"""

import math
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import pytest

from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.core.stop_loss_manager import StopLossManager
from alpha_trading_bot.exchange.models.orders import OrderResult, OrderStatus

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScenarioRunner, ScriptedAIClient, build_harness_config
from tests.harness.scenario_injector import FailureInjector, FailureRule
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"

ALLOWED_WRITE_OPS = (
    "set_leverage",
    "create_order",
    "create_stop_loss",
    "create_take_profit",
    "cancel_algo_order",
    "cancel_order",
    "reject_post_only",
)


def _market(phases: List[tuple], **kwargs) -> SyntheticMarket:
    kwargs.setdefault("bar_pct", 0.003)
    return SyntheticMarket(
        phases=phases,
        base_price=60000.0,
        base_time=BASE_TIME,
        **kwargs,
    )


def _far_tp_config(**trading_overrides: Any):
    """TP 拉远 (100R), 确保考察开平仓/保护单路径而非止盈触发。"""
    config = build_harness_config(**trading_overrides)
    config.stop_loss = replace(config.stop_loss, take_profit_rr_multiple=100.0)
    return config


def _assemble_bot(
    config, exchange: FakeExchange, state_dir: Path, ai: Any = None
) -> TradingBot:
    """按 runner 同款装配真实 TradingBot (跳过 initialize 的真实交易所装配)。"""
    bot = TradingBot(config)
    bot.position_manager = PositionManager(config, data_dir=state_dir)
    bot._exchange = exchange
    bot._ai_client = ai or ScriptedAIClient()
    bot._stop_loss_manager = StopLossManager(exchange, config, bot.position_manager)
    bot._initialized = True
    return bot


def _open_stop_ids(exchange: FakeExchange) -> List[str]:
    return [o.id for o in exchange.orders_of_kind("stop_loss") if o.state == "open"]


# ======================================================================
# O1 postOnly 开仓未成交 → 撤单跳过本轮 (矩阵: R(bot.py:2548 路径)+N)
# ======================================================================


@pytest.mark.asyncio
async def test_o1_post_only_unfilled_cancelled_and_skipped() -> None:
    """O1: postOnly 限价未成交 → 撤单、无残留挂单、无本地幻影仓。

    轮询窗口内不推进撮合 (tick_on_order_poll=False), 使限价单确定性
    停留在 open 状态, 考察 bot 的撤单跳过分支 (bot.py:2660-2680)。
    """
    market = _market([("up", 126), ("up", 4)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=_far_tp_config(use_post_only_entry=True),
        exchange_kwargs={"tick_on_order_poll": False},
    )
    result = await runner.run(1)
    ex = result.exchange

    assert result.cycle_errors() == []

    # postOnly 限价单已创建 (limit 单必有挂单价, post_only 标记)
    buy_limits = [o for o in ex.orders_of_kind("order") if o.side == "buy"]
    assert buy_limits, "postOnly 开仓限价单应已创建"
    assert buy_limits[0].post_only is True
    assert buy_limits[0].price is not None and buy_limits[0].price > 0

    # 未成交 → 撤单: 订单终态 canceled, 撤单写已记录
    assert buy_limits[0].state == "canceled", (
        "postOnly 未成交应被主动撤单, 不留 stale 订单"
    )
    assert ex.writes_for("cancel_order"), "应有撤单写操作"

    # 无残留挂单、无本地幻影仓、无保护单
    assert all(
        o.state in ("filled", "canceled", "rejected")
        for o in ex.orders_of_kind("order")
    ), "不得有残留 open 挂单"
    assert not result.cycles[0].local_has_position, "撤单后不得有本地幻影仓"
    assert ex.position_snapshot["side"] is None
    assert ex.writes_for("create_stop_loss") == [], "未成交不得创建保护单"
    assert ex.unauthorized_writes(ALLOWED_WRITE_OPS) == []


# ======================================================================
# O2 开仓部分成交 [E+AQ-009#3 → strict xfail]
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#3 (验收节原文): '账户先于合约锁，按腿复查、扣已触发子单及其余"
        "在途可减量，减半按步长下取整，碎量保留待核，不补最小；部分/失败保留"
        "批次、原入场和余量保护'。现状: bot 信任订单状态回报的部分成交量直接"
        "建本地仓+保护单, 不与交易所侧实际成交/撤单后的净持仓对账, 产生本地"
        "幻影仓 (本地有仓、交易所侧该订单已撤且零成交)。缺陷暴露, 不发绿灯、"
        "不修生产代码。"
    ),
)
async def test_o2_partial_fill_must_reconcile_with_exchange() -> None:
    """O2 [E]: 部分成交后本地仓/保护单数量须与交易所实际成交对齐。"""
    market = _market([("up", 126), ("up", 2)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    # 注入: postOnly 开仓单的每次状态查询都回报部分成交 (半仓量)
    def partial_status(_original: Any, _args: Dict, _kwargs: Dict) -> Any:
        return OrderResult(
            order_id="INJECTED-PARTIAL",
            status=OrderStatus.OPEN,
            symbol=SYMBOL,
            side="buy",
            order_type="limit",
            requested_amount=2.0,
            filled_amount=0.015,
            remaining_amount=1.985,
            average_price=60000.0,
        )

    injector = FailureInjector()
    injector.add(
        FailureRule(
            "get_order_status",
            lambda cycle, _ci, _a, _k: cycle == 1,
            partial_status,
            "o2_partial_fill",
        )
    )

    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=_far_tp_config(use_post_only_entry=True),
        exchange=exchange,
        exchange_kwargs={"tick_on_order_poll": False},
        injector=injector,
    )
    result = await runner.run(1)

    assert result.cycle_errors() == []
    # 期望 (AQ-009#3): 本地仓与交易所实际成交对齐 —— 交易所侧该订单被撤且
    # 零成交, 本地不得残留幻影仓
    snap = result.cycles[-1].exchange_position
    assert snap["side"] == "long" and snap["amount"] > 0, (
        "部分成交对账后交易所侧应有与本地一致的持仓 (现状: 本地幻影仓, "
        "交易所侧已撤单零成交)"
    )


# ======================================================================
# O4 平仓网络超时: 不重下单、轮询有界、下周期状态恢复 (矩阵: R/N)
# ======================================================================


@pytest.mark.asyncio
async def test_o4_close_timeout_no_resubmit_and_next_cycle_recovery() -> None:
    """O4: 平仓确认查询超时 → 不重下单 (只查询)、下周期状态恢复。

    确认轮询上界为结构性 (FakeExchange DEFAULT_CONFIRM_TIMEOUT=5s,
    FakeClock 下虚拟有界); 核心断言: 平仓单恰一笔 (不重下单) + 下周期
    交易所/本地状态一致恢复。丢回执降级估算口径本身由 W1 O3 分支2 覆盖。
    """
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
    injector.lost_receipt(close_order_id)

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
    assert result.cycles[0].action == "open_long"
    assert result.cycles[1].action == "close"

    # 不重下单: 平仓卖单恰一笔 (超时/丢回执只触发查询, 不重发)
    sell_orders = [
        o for o in exchange.orders_of_kind("order") if o.side == "sell"
    ]
    assert len(sell_orders) == 1, "平仓确认超时不得重下单"

    # 下周期状态恢复: 交易所已平、本地已清、台账恰一条 (不双记)
    assert exchange.position_snapshot["side"] is None
    assert not result.cycles[2].local_has_position
    closes = [t for t in result.trade_history() if t.get("type") == "close"]
    assert len(closes) == 1
    assert exchange.unauthorized_writes(ALLOWED_WRITE_OPS) == []


# ======================================================================
# O5 孤儿算法单: 启动对账确认无仓后才清理 (矩阵: R)
# ======================================================================


@pytest.mark.asyncio
async def test_o5_orphan_algo_cleanup_requires_flat_confirmation(
    tmp_path: Path,
) -> None:
    """O5: 启动对账先核仓 —— 有仓时保护单同步保留, 无仓时孤儿单清理。"""
    config = _far_tp_config()

    # --- 场景 A: 重启后交易所仍有仓+保护单 → 同步保留, 不重建不撤单 ---
    state_dir = tmp_path / "state_a"
    market = _market([("up", 130)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=config,
        state_dir=state_dir,
    )
    result = await runner.run(1)
    ex = result.exchange
    sl_ids = _open_stop_ids(ex)
    assert sl_ids, "开仓后应有存活止损单"
    writes_before = len(ex.writes_for("create_stop_loss"))

    bot2 = _assemble_bot(config, ex, state_dir)
    await bot2._check_stop_order_recovery()

    assert bot2.position_manager.has_position(), "启动对账应恢复持仓"
    assert bot2.position_manager.stop_order_id == sl_ids[0], (
        "有仓时保护单应同步交易所存活单, 而非重建"
    )
    assert len(ex.writes_for("create_stop_loss")) == writes_before, (
        "有仓对账不得重建保护单"
    )

    # --- 场景 B: 无仓 + 交易所残留保护单 → 孤儿单清理 ---
    market_b = _market([("up", 130)])
    ex_b = FakeExchange(market_b, symbol=SYMBOL, balance=1000.0)
    await ex_b.create_stop_loss(
        symbol=SYMBOL, side="sell", amount=0.01, stop_price=59000.0
    )
    assert _open_stop_ids(ex_b), "预置孤儿止损单"

    bot3 = _assemble_bot(config, ex_b, tmp_path / "state_b")
    await bot3._check_stop_order_recovery()

    assert not bot3.position_manager.has_position()
    assert not _open_stop_ids(ex_b), "无仓时孤儿保护单必须清理 (防反向开仓)"
    assert ex_b.writes_for("cancel_algo_order"), "孤儿单清理应有撤单写"


# ======================================================================
# O6 止损触发后本地状态 [E+AQ-009#12 → strict xfail]
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#12 (验收节原文): '独立先记成交、风险与保护，再按归零+关联"
        "终态+完整费用证据结算，唯一结算事件驱动可重放学习……100→97 估算"
        "-3.0 百分点与 -0.03 比例均只审计，触发或模糊亦不能替代逐笔，未决"
        "不刷新盈利冷却'。现状: 逐笔账单证据不可得 (账单为空) 时, 周期对账"
        "仍走裸 get_position 首查空即清本地仓 (AQ-009#2 同链路) 或以启发式"
        "口径落结算, 无'持仓待核实'中间态。缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
async def test_o6_stop_fill_without_bills_must_not_settle_blindly() -> None:
    """O6 [E]: 逐笔账单证据不可得时不得盲结算/盲清仓。"""
    market = _market([("up", 124), ("crash", 8)], crash_pct=0.06)
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    injector = FailureInjector()
    # 逐笔账单证据不可得: 所有周期账单查询返回空
    injector.add(
        FailureRule(
            "get_trade_bills",
            lambda _cycle, _ci, _a, _k: True,
            [],
            "o6_no_bills",
        )
    )

    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}]
        + [{"signal": "HOLD", "confidence": 0.5}] * 7,
        config=_far_tp_config(),
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(8)

    assert result.cycle_errors() == []
    closes = [t for t in result.trade_history() if t.get("type") == "close"]
    # 期望 (AQ-009#12): 无逐笔证据 → 不产生结算记录; 持仓进入待核实而非盲清
    assert closes == [], (
        "逐笔账单证据不可得时不得产生结算记录 (现状: 启发式/模糊口径落账)"
    )
    assert result.cycles[-1].local_has_position or closes, (
        "无证据时持仓应保留待核实, 不得静默清除 (AQ-009#12)"
    )


# ======================================================================
# O7 追踪止损上移竞态 [E(AQ-009#5 止损族)+N → strict xfail]
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#5 (验收节原文): '先原位改，具备安全共存证据才新验后撤旧，"
        "无能力保旧并冻结新增；缺保补挂失败按授权只减、持续告警'。"
        "AQ-010 H-3 (交易工程结论原文): '止损更新为先撤旧再建新……撤旧成功、"
        "建新失败时仅复查并 logger.error，不立即重试、不紧急平仓，最坏一个"
        "周期（15 分钟）无保护'。现状: 撤旧成功后建新全败 → 持仓裸奔无保护。"
        "缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
async def test_o7_trailing_update_failure_must_keep_protection() -> None:
    """O7 [E]: 追踪更新撤旧成功/建新失败时不得留下无保护持仓。"""
    # 1%/根 上涨: 周期2 即达 ≥1R 追踪保本线, 确定性触发止损更新
    market = _market([("up", 126), ("up", 6)], bar_pct=0.01)
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    injector = FailureInjector()
    # 初始止损 (周期1) 成功; 周期2 起追踪更新建新全败
    injector.add(
        FailureRule(
            "create_stop_loss",
            lambda cycle, _ci, _a, _k: cycle >= 2,
            RuntimeError("injected: stop-loss create failure"),
            "o7_create_fail",
        )
    )

    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}]
        + [{"signal": "HOLD", "confidence": 0.5}] * 5,
        config=_far_tp_config(),
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(6)

    assert result.cycle_errors() == []
    # 期望 (AQ-009#5/AQ-010 H-3): 建新失败时保旧 (旧单仍在) 或冻结/告警退出,
    # 不得出现"有仓但交易所侧无任何存活止损"的裸奔状态
    has_position = result.cycles[-1].local_has_position
    live_stops = _open_stop_ids(exchange)
    assert not (has_position and not live_stops), (
        "追踪更新失败后持仓不得裸奔无保护 (现状: 撤旧成功建新全败, 无存活止损)"
    )


# ======================================================================
# O8 保护单撤换竞态: 撤成功挂失败 → 告警+下周期追单 (矩阵: N)
# ======================================================================


@pytest.mark.asyncio
async def test_o8_replace_failure_alerts_and_retries_next_cycle() -> None:
    """O8 [N]: 撤旧成功/挂新失败 → 可观测告警 + 下周期追单恢复保护。

    裸奔窗口本身 (跨周期无保护) 由 O7 [E] 登记; 本项考察可观测性与自愈:
    失败告警存在, 且下一周期重试成功后保护恢复。
    """
    # 1%/根 上涨: 周期2 即达 ≥1R 追踪保本线, 确定性触发止损更新
    market = _market([("up", 126), ("up", 6)], bar_pct=0.01)
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    injector = FailureInjector()
    # 周期2-4 的建新失败 (首次更新尝试落点受容错跳过影响, 窗口覆盖确保
    # 命中); 周期5 起恢复
    injector.add(
        FailureRule(
            "create_stop_loss",
            lambda cycle, _ci, _a, _k: cycle in (2, 3, 4),
            RuntimeError("injected: transient stop-loss create failure"),
            "o8_transient_fail",
        )
    )

    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}]
        + [{"signal": "HOLD", "confidence": 0.5}] * 5,
        config=_far_tp_config(),
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(6)

    assert result.cycle_errors() == []
    # 失败告警可观测 (critical/error 级)
    assert (
        result.logs_with("需人工介入")
        or result.logs_with("无交易所止损保护")
        or result.logs_with("止损单创建失败")
    ), "撤换失败必须有可观测告警"
    # 下周期追单: 保护恢复
    assert result.cycles[-1].local_has_position
    assert _open_stop_ids(exchange), "下一周期重试成功后保护应恢复"


# ======================================================================
# O9 hedge posSide [E+AQ-009#3 → strict xfail]
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#3 (验收节原文): '交易意图与净/双向、腿、方向、归属显式校验，"
        "禁空与仓位侧分字段……'。W7 沙盒清单 1.3: 'hedge posSide：保护单查询/"
        "取消不按 posSide 过滤（AQ-010 已证），撤错侧风险 | P0 | 预期 FAIL"
        "（基线无防护）'。现状: standard bot 开平仓单不带 position_side/腿"
        "字段, 双向模式下单必带 posSide 的期望不成立。缺陷暴露, 不发绿灯、"
        "不修生产代码。"
    ),
)
async def test_o9_hedge_mode_orders_must_carry_position_side() -> None:
    """O9 [E]: 双向 (hedge) 模式下订单必须携带 posSide 腿字段。"""
    market = _market([("up", 126), ("up", 2)])
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=_far_tp_config(),
        exchange_kwargs={"position_mode": "dual"},
    )
    result = await runner.run(1)

    assert result.cycle_errors() == []
    open_writes = result.exchange.writes_for("create_order")
    assert open_writes, "应有开仓单写"
    assert all(
        w.args.get("position_side") in ("long", "short") for w in open_writes
    ), (
        "双向模式开仓单必须携带 posSide 腿字段 (现状: position_side 为空, "
        "AQ-009#3 期望不成立)"
    )


# ======================================================================
# O10 reduce-only 语义 [E+AQ-009#3 / AQ-010 H-5 → strict xfail]
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#3 (验收节原文): '……净仓仅显式 CLOSE/REDUCE 加只减……不能"
        "表达只减的旧写适配器拒派发'。AQ-010 H-5 (交易工程结论原文): 'reduce "
        "分支无成交确认且不带 reduceOnly……未传 intent（默认 OPEN → 无 "
        "reduceOnly/posSide）……本地与交易所状态可能漂移'。现状: standard bot "
        "平仓单未传 CLOSE/REDUCE intent, 无 reduceOnly 保护。缺陷暴露, 不发"
        "绿灯、不修生产代码。"
    ),
)
async def test_o10_close_order_must_carry_reduce_intent() -> None:
    """O10 [E]: 平仓单必须表达 CLOSE/REDUCE 意图 (reduce-only 语义)。"""
    market = _market([("up", 126)])
    runner = ScenarioRunner(
        market,
        ai_script=[
            {"signal": "BUY", "confidence": 0.9},
            {"signal": "SELL", "confidence": 0.9},
        ],
        config=_far_tp_config(),
    )
    result = await runner.run(2)

    assert result.cycle_errors() == []
    assert result.cycles[1].action == "close"
    close_writes = [
        w
        for w in result.exchange.writes_for("create_order")
        if w.args.get("side") == "sell"
    ]
    assert close_writes, "应有平仓单写"
    assert all(
        w.args.get("intent") in ("close", "reduce") for w in close_writes
    ), (
        "平仓单必须携带 CLOSE/REDUCE intent (reduce-only 语义); 现状 intent "
        "默认 open, AQ-009#3/AQ-010 H-5 期望不成立"
    )


# ======================================================================
# O11 重复信号同周期二次开仓 [E+AQ-009#4 → strict xfail]
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#4 (验收节原文): '持久事务内取得账户预算、合约开仓权、通道/"
        "日限、唯一意图及客户单号，出网前记可能已发送，未知只查原单，已证"
        "未提交且无全局阻断才同周期移交……'。缺陷描述原文: '主开失败仍返回 "
        "open_long/open_short（1112–1125、1227–1238）反而挡接管……单一开仓权"
        "不能靠 action 或布尔返回值'。现状: 开仓失败 (订单创建返回空) 时 "
        "_execute_signal 仍无条件返回 open_long, 开仓权声明与事实脱节。"
        "缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
async def test_o11_failed_open_must_not_report_open_long() -> None:
    """O11 [E]: 开仓失败不得仍报告 open_long (单一开仓权不靠 action 字符串)。"""
    market = _market([("up", 126), ("up", 2)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)

    injector = FailureInjector()
    # 周期1 开仓订单创建返回空 (交易所拒单/未提交)
    injector.add(
        FailureRule(
            "create_order",
            lambda cycle, _ci, _a, _k: cycle == 1,
            "",
            "o11_open_rejected",
        )
    )

    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        config=_far_tp_config(),
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(1)

    assert result.cycle_errors() == []
    cycle0 = result.cycles[0]
    assert not cycle0.local_has_position, "开仓失败不得有本地仓"
    assert cycle0.action != "open_long", (
        "开仓失败 (订单未创建) 仍报告 open_long —— 单一开仓权不能靠 action "
        "字符串 (AQ-009#4)"
    )