"""AQ-015 B0 补遗 · D3 K线缺失 / ATR 缺失场景 (AQ-014 场景矩阵遗漏用例)。

判定基准引用归档材料, 不重复推导:
- 场景矩阵: AQ-014 第一阶段矩阵设计 (msg_f1d367297efd) D 组 (数据异常):
  · D3 数据缺失: K线缺失 (get_ohlcv 返回空/条数不足) 与 ATR 缺失
    (market_data.technical.atr_percent 缺失/NaN) 时, 决策层须
    fail-closed —— 拒绝开仓/跳过本周期并留审计, 不得以默认值冒充有效数据。
- 同组已登记: D1 (okx_raw 坏数穿透) / D4 (余额三态) 见
  test_aq014_w2_data.py; D2 (陈旧行情) 见 test_aq014_w4_exchange_side.py;
  D5 (持仓查询失败) 见 test_aq014_harness_golden.py。D3 为本批补齐。

现状静读结论 (不修生产代码, 只登记):
1. K线缺失: MarketDataService.get_ohlcv 对一切异常静默 return [];
   get_market_data 仅 len(closes)>=50 才计算指标, 否则 technical={}、
   price_history=[] —— bot 周期层无 "K线不足 → 跳过决策" 守卫,
   AI/决策层以 rsi=50、atr_percent=0 等默认值继续走完整决策链。
2. ATR 缺失: decision_engine 各门禁 technical.get("atr_percent", 0)
   把缺失当 0 (< MAX_TRADE_ATR_PERCENT 恒真, 高波动门禁形同虚设);
   take_profit_calculator._extract_float 对 NaN 原样 float() 穿透,
   atr_percent>0 为假 → ATR 止盈候选静默丢弃, 无拒绝/审计。
→ 两项均非 fail-closed, 按 AQ-014 惯例 [E] strict xfail 登记,
  不发绿灯、不修生产代码。

全部跑在 tests/harness W1 装置 (FakeExchange/SyntheticMarket/
FailureInjector/ScenarioRunner) 上, 不触网。
"""

import math
from datetime import datetime
from typing import Any, Dict, List

import pytest

from tests.harness.fake_exchange import FakeExchange
from tests.harness.runner import ScenarioRunner
from tests.harness.scenario_injector import FailureInjector, FailureRule
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"


def _market(phases: List[tuple], **kwargs) -> SyntheticMarket:
    kwargs.setdefault("bar_pct", 0.003)
    return SyntheticMarket(
        phases=phases, base_price=60000.0, base_time=BASE_TIME, **kwargs
    )


# ======================================================================
# D3-a K线缺失: get_ohlcv 返回空/条数不足 → 须 fail-closed
# [E (现状非 fail-closed) → strict xfail]
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "D3 矩阵基准: K线缺失 (get_ohlcv 返回空/条数不足) 须 fail-closed "
        "—— 拒绝开仓/跳过本周期并留审计。现状: get_ohlcv 对异常静默 "
        "return [], get_market_data 仅 len(closes)>=50 才计算指标, 否则 "
        "technical={} 且 price_history=[]; bot 周期层无 K线充足性守卫, "
        "决策链以 rsi=50/atr_percent=0 等默认值冒充有效数据继续开仓。"
        "缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
async def test_d3a_missing_ohlcv_must_fail_closed() -> None:
    """D3-a [E]: K线缺失时必须拒绝开仓/跳过本周期并留审计。"""

    async def empty_candles_action(
        _original: Any, _args: Dict, _kwargs: Dict
    ) -> Any:
        # 复现生产口径: get_ohlcv 返回空 (或 <50 条) 时,
        # MarketDataService.get_market_data 产出 technical={}、history=[]
        data = await _original()
        data["technical"] = {}
        data["price_history"] = []
        data["high_history"] = []
        data["low_history"] = []
        return data

    market = _market([("up", 126)])
    exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
    injector = FailureInjector()
    injector.add(
        FailureRule(
            "get_market_data",
            lambda _c, _ci, _a, _k: True,
            empty_candles_action,
            "d3a_empty_ohlcv",
        )
    )
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}],
        exchange=exchange,
        injector=injector,
    )
    result = await runner.run(1)

    assert exchange.writes_for("create_order") == [], (
        "K线缺失 (get_ohlcv 空/不足) 时不得以默认指标开仓 "
        "(D3 基准: fail-closed 拒绝/跳过并留审计)"
    )
    assert not result.cycles[0].local_has_position, (
        "K线缺失时不得建立本地持仓 (决策链不得用 technical={} 冒充有效数据)"
    )


# ======================================================================
# D3-b ATR 缺失/NaN: technical.atr_percent 缺失或 NaN → 须 fail-closed
# [E (现状非 fail-closed) → strict xfail]
# ======================================================================


def _atr_missing_action() -> Any:
    """构造 'atr_percent 缺失' 的 get_market_data 包装 action。"""

    async def action(_original: Any, _args: Dict, _kwargs: Dict) -> Any:
        data = await _original()
        (data.get("technical") or {}).pop("atr_percent", None)
        return data

    return action


def _atr_nan_action() -> Any:
    """构造 'atr_percent=NaN' 的 get_market_data 包装 action。"""

    async def action(_original: Any, _args: Dict, _kwargs: Dict) -> Any:
        data = await _original()
        (data.get("technical") or {})["atr_percent"] = float("nan")
        return data

    return action


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "D3 矩阵基准: ATR 缺失 (technical.atr_percent 缺失/NaN) 须 "
        "fail-closed —— 拒绝开仓/跳过并留审计。现状: decision_engine "
        "各门禁 technical.get('atr_percent', 0) 把缺失当 0, "
        "'0 < MAX_TRADE_ATR_PERCENT' 恒真 → 高波动门禁以'无波动'放行; "
        "take_profit_calculator._extract_float 对 NaN 原样 float() 穿透, "
        "atr>0 为假 → ATR 止盈候选静默丢弃。两路均无拒绝/跳过/审计。"
        "缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
async def test_d3b_missing_or_nan_atr_must_fail_closed() -> None:
    """D3-b [E]: atr_percent 缺失或 NaN 时必须拒绝开仓/跳过并留审计。"""
    for label, action_factory in (
        ("atr_missing", _atr_missing_action),  # 缺失 → 生产默认 0
        ("atr_nan", _atr_nan_action),  # NaN → float() 穿透
    ):
        market = _market([("up", 126)])
        exchange = FakeExchange(market, symbol=SYMBOL, balance=1000.0)
        injector = FailureInjector()
        injector.add(
            FailureRule(
                "get_market_data",
                lambda _c, _ci, _a, _k: True,
                action_factory(),
                f"d3b_{label}",
            )
        )
        runner = ScenarioRunner(
            market,
            ai_script=[{"signal": "BUY", "confidence": 0.9}],
            exchange=exchange,
            injector=injector,
        )
        result = await runner.run(1)

        assert exchange.writes_for("create_order") == [], (
            f"{label}: atr_percent {'缺失' if label == 'atr_missing' else 'NaN'} "
            "时不得以默认/非有限 ATR 冒充低波动开仓 (D3 基准: fail-closed)"
        )
        assert not result.cycles[0].local_has_position, (
            f"{label}: 不得建立本地持仓 (ATR 门禁不得被默认值绕过)"
        )
        # NaN 不得穿透进任何写单参数 (与 D1 非有限穿透同口径)
        for write in exchange.writes_for("create_order"):
            for value in write.values():
                if isinstance(value, float):
                    assert not math.isnan(value), (
                        f"{label}: NaN 不得穿透到下单参数 (AQ-009#2 口径)"
                    )
