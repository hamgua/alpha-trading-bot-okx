"""AQ-012B: 主动平仓成交确认与真实 PnL 落库回归测试。

背景 (2026-12-22 04:27 运行期证据): 市价平仓订单 4207137671649751041
创建后仅有"订单成功 状态=open 成交=0.0"日志, 无成交确认, 持久化记录用
入场价 (close@44963.2) 而非实际平仓价 44699.9, pnl 缺省。

覆盖:
1. 成交确认成功 → 台账落库实际成交价 + 真实 PnL + 费用 (record_realized_close 口径)。
2. 成交确认失败/超时 → WARNING "平仓未确认", 保留原估算口径, 不虚构真实成交价入账。
3. clear_position(record_close=False) 跳过估算记账 (避免双记)。
"""

import logging
import time
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.config.models import (
    Config,
    ExchangeConfig,
    StopLossConfig,
    TradingConfig,
)
from alpha_trading_bot.exchange.models.orders import OrderResult, OrderStatus


def _live_config() -> Config:
    return Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(
            test_mode=False,
            real_trading_confirmed=True,
            runtime_environment="prod",
            allow_short_selling=True,
            decision_journal_enabled=False,
        ),
        stop_loss=StopLossConfig(),
    )


class _FakeExchange:
    """主动平仓路径的最小假交易所: 下单 + 撤保护单 + 订单查询 + 账单。"""

    symbol = "BTC/USDT:USDT"

    def __init__(self) -> None:
        self.calls: List[Tuple[str, Any]] = []
        self.create_order_result: Any = "ORD-1"
        self.cancel_result: Tuple[bool, str] = (True, "")
        # 订单状态查询: 默认立即 CLOSED 全成交
        self.order_status: Optional[OrderResult] = OrderResult(
            order_id="ORD-1",
            status=OrderStatus.CLOSED,
            symbol="BTC/USDT:USDT",
            side="sell",
            order_type="market",
            requested_amount=0.01,
            filled_amount=0.01,
            remaining_amount=0.0,
            average_price=44699.9,
        )
        self.status_error: Optional[Exception] = None
        self.bills: List[Dict[str, Any]] = []
        # 缩短确认轮询, 加速超时用例
        self._order_confirm_timeout_seconds = 0.05
        self._order_confirm_poll_interval_seconds = 0.01

    async def create_order(self, **kwargs: Any) -> Any:
        self.calls.append(("create_order", kwargs.get("side")))
        return self.create_order_result

    async def cancel_algo_order(self, algo_id: str, symbol: str) -> Tuple[bool, str]:
        self.calls.append(("cancel_algo", algo_id))
        return self.cancel_result

    async def get_order_status(self, order_id: str, symbol: str) -> OrderResult:
        self.calls.append(("get_order_status", order_id))
        if self.status_error is not None:
            raise self.status_error
        assert self.order_status is not None
        return self.order_status

    async def get_trade_bills(
        self, symbol: str, limit: int = 20
    ) -> List[Dict[str, Any]]:
        self.calls.append(("get_trade_bills", symbol))
        return list(self.bills)


def _make_bot(tmp_path, monkeypatch) -> Any:
    from alpha_trading_bot.core.bot import TradingBot

    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path))
    return TradingBot(_live_config())


def _open_long(bot: Any, entry: float = 44963.2, amount: float = 0.01) -> None:
    bot.position_manager.update_position(
        amount, entry, "BTC/USDT:USDT", side="long", origin="ai"
    )
    bot.position_manager.set_stop_order("STOP-1", 44000.0)
    bot.position_manager.set_take_profit_order("TP-1", 46000.0)


def _bills_with_close_fill(
    now_ms: int,
    close_px: str = "44699.9",
    realized: str = "-2.633",
    close_fee: str = "-0.05",
    entry_fee: str = "-0.05",
    amount: str = "0.01",
    distractor_ord_id: Optional[str] = "ORD-OTHER",
) -> List[Dict[str, Any]]:
    """开仓单 + 本笔平仓单成交 (ordId=ORD-1), 外加一条干扰平仓成交。"""
    bills: List[Dict[str, Any]] = [
        {
            # 开仓单 (buy, 计入 entry_fee, 数量吻合时纳入)
            "ordId": "ORD-0",
            "tradeId": "t0",
            "side": "buy",
            "ts": str(now_ms - 3_000),
            "fillPx": "44963.2",
            "fillSz": amount,
            "realizedPnl": "0",
            "fee": entry_fee,
            "feeCcy": "USDT",
        },
        {
            # 本笔主动平仓成交 (真实成交价 44699.9)
            "ordId": "ORD-1",
            "tradeId": "t1",
            "side": "sell",
            "ts": str(now_ms),
            "fillPx": close_px,
            "fillSz": amount,
            "realizedPnl": realized,
            "fee": close_fee,
            "feeCcy": "USDT",
        },
    ]
    if distractor_ord_id:
        bills.append(
            {
                # 干扰项: 其他订单的平仓成交, ordId 过滤后必须被排除,
                # 否则数量核验会失败或价格被污染
                "ordId": distractor_ord_id,
                "tradeId": "t2",
                "side": "sell",
                "ts": str(now_ms + 500),
                "fillPx": "44000",
                "fillSz": "0.05",
                "realizedPnl": "-9",
                "fee": "-0.2",
                "feeCcy": "USDT",
            }
        )
    return bills


# ---------------------------------------------------------------------------
# 成功路径: 成交确认 → 真实成交价 + 真实 PnL 落库
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manual_close_records_real_fill_price_and_pnl(
    tmp_path, monkeypatch
) -> None:
    """mock 市价平仓返回成交明细 → 台账价格为成交价, 真实 PnL 字段齐全。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    bot._exchange = ex
    _open_long(bot)
    ex.bills = _bills_with_close_fill(int(time.time() * 1000))

    spy = MagicMock()
    bot.position_manager._persistence.record_trade = spy

    await bot._close_position(44700.0)

    # 成交确认查询已发生 (复用 get_order_status), 且账单按 ordId 查询
    assert ("get_order_status", "ORD-1") in ex.calls
    assert ("get_trade_bills", "BTC/USDT:USDT") in ex.calls

    # 只落库一次: 真实口径 (record_realized_close), 估算记账必须被跳过
    spy.assert_called_once()
    kwargs = spy.call_args.kwargs
    assert kwargs["trade_type"] == "close"
    assert kwargs["side"] == "long"
    assert kwargs["amount"] == pytest.approx(0.01)
    # 持久化价格 = 实际成交价, 而非入场价 44963.2
    assert kwargs["price"] == pytest.approx(44699.9)
    # 真实 PnL = realizedPnl + 平仓费 + 开仓费 (数量吻合): -2.633 -0.05 -0.05
    assert kwargs["pnl"] == pytest.approx(-2.733)
    reason = kwargs["reason"]
    assert reason.startswith("manual_close_confirmed")
    assert "order_id=ORD-1" in reason
    assert "fills=1" in reason
    assert "entry_fee_complete=True" in reason
    assert "quantity_verified=True" in reason
    assert not bot.position_manager.has_position()


@pytest.mark.asyncio
async def test_manual_close_logs_real_pnl_on_completion(
    tmp_path, monkeypatch, caplog
) -> None:
    """平仓完成日志输出真实 PnL 与实际成交价。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    bot._exchange = ex
    _open_long(bot)
    ex.bills = _bills_with_close_fill(int(time.time() * 1000))

    caplog.set_level(logging.INFO)
    await bot._close_position(44700.0)

    assert "[真实PnL] 已落库" in caplog.text
    assert "44699.9" in caplog.text
    assert "真实PnL:-2.733000 USDT" in caplog.text


# ---------------------------------------------------------------------------
# 降级路径: 确认失败/超时 → WARNING "平仓未确认", 不虚构真实成交价入账
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manual_close_confirm_failure_warns_and_keeps_estimate(
    tmp_path, monkeypatch, caplog
) -> None:
    """成交确认查询异常 → 保留原估算记账行为, 显式 WARNING, 不虚构成交价。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    ex.status_error = RuntimeError("order query down")
    bot._exchange = ex
    _open_long(bot)

    spy = MagicMock()
    bot.position_manager._persistence.record_trade = spy

    with caplog.at_level(logging.WARNING, logger="alpha_trading_bot.core.bot"):
        await bot._close_position(44700.0)

    assert "平仓未确认" in caplog.text
    # 降级保留现有行为: 估算口径记账 (reason=manual_close, 入场价),
    # 但绝不能以真实口径 (manual_close_confirmed / 成交价) 入账
    spy.assert_called_once()
    kwargs = spy.call_args.kwargs
    assert kwargs["reason"].startswith("manual_close")
    assert "manual_close_confirmed" not in kwargs["reason"]
    assert kwargs["price"] == pytest.approx(44963.2)  # 原估算口径 = 入场价
    # 查询失败后不应继续查账单虚构数据
    assert not any(c[0] == "get_trade_bills" for c in ex.calls)
    assert not bot.position_manager.has_position()


@pytest.mark.asyncio
async def test_manual_close_confirm_timeout_warns_and_keeps_estimate(
    tmp_path, monkeypatch, caplog
) -> None:
    """订单一直 open (超时) → WARNING, 不虚构入账, 走原估算口径。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    ex.order_status = OrderResult(
        order_id="ORD-1",
        status=OrderStatus.OPEN,
        symbol="BTC/USDT:USDT",
        side="sell",
        order_type="market",
        requested_amount=0.01,
        filled_amount=0.0,
        remaining_amount=0.01,
        average_price=0.0,
    )
    bot._exchange = ex
    _open_long(bot)
    ex.bills = _bills_with_close_fill(int(time.time() * 1000))

    spy = MagicMock()
    bot.position_manager._persistence.record_trade = spy

    with caplog.at_level(logging.WARNING, logger="alpha_trading_bot.core.bot"):
        await bot._close_position(44700.0)

    assert "平仓未确认" in caplog.text
    assert "成交确认超时" in caplog.text
    spy.assert_called_once()
    kwargs = spy.call_args.kwargs
    assert "manual_close_confirmed" not in kwargs["reason"]
    assert kwargs["price"] == pytest.approx(44963.2)


@pytest.mark.asyncio
async def test_manual_close_partial_fill_not_recorded_as_real(
    tmp_path, monkeypatch, caplog
) -> None:
    """订单终态但仅部分成交 → 不按真实口径落库, 走降级路径。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    ex.order_status = OrderResult(
        order_id="ORD-1",
        status=OrderStatus.CANCELED,  # 部分成交后撤单
        symbol="BTC/USDT:USDT",
        side="sell",
        order_type="market",
        requested_amount=0.01,
        filled_amount=0.004,
        remaining_amount=0.006,
        average_price=44699.9,
    )
    bot._exchange = ex
    _open_long(bot)
    ex.bills = _bills_with_close_fill(int(time.time() * 1000))

    spy = MagicMock()
    bot.position_manager._persistence.record_trade = spy

    with caplog.at_level(logging.WARNING, logger="alpha_trading_bot.core.bot"):
        await bot._close_position(44700.0)

    assert "平仓未确认" in caplog.text
    spy.assert_called_once()
    kwargs = spy.call_args.kwargs
    assert "manual_close_confirmed" not in kwargs["reason"]


@pytest.mark.asyncio
async def test_manual_close_ignores_other_order_fills(tmp_path, monkeypatch) -> None:
    """账单含其他订单的平仓成交时, ordId 过滤保证只按本笔订单落库。"""
    bot = _make_bot(tmp_path, monkeypatch)
    ex = _FakeExchange()
    bot._exchange = ex
    _open_long(bot)
    # 干扰单成交在前 (ts 早于本笔), 若未过滤会污染加权价/数量
    now_ms = int(time.time() * 1000)
    ex.bills = _bills_with_close_fill(now_ms, distractor_ord_id="ORD-OLD")
    ex.bills[2]["ts"] = str(now_ms - 2_000)

    spy = MagicMock()
    bot.position_manager._persistence.record_trade = spy

    await bot._close_position(44700.0)

    spy.assert_called_once()
    kwargs = spy.call_args.kwargs
    assert kwargs["price"] == pytest.approx(44699.9)
    assert kwargs["pnl"] == pytest.approx(-2.733)


# ---------------------------------------------------------------------------
# position_manager: record_close=False 跳过估算记账
# ---------------------------------------------------------------------------


def test_clear_position_record_close_false_skips_estimate(tmp_path: Any) -> None:
    from alpha_trading_bot.core.position_manager import PositionManager

    from alpha_trading_bot.config.models import Config

    pm = PositionManager(Config())
    pm.update_position(0.01, 44963.2, "BTC/USDT:USDT", side="long")
    pm.set_stop_order("STOP-1", 44000.0)

    spy = MagicMock()
    pm._persistence.record_trade = spy

    pm.clear_position(record_close=False)

    spy.assert_not_called()
    assert not pm.has_position()


def test_clear_position_default_still_records_estimate(tmp_path: Any) -> None:
    """默认行为不变: 其他调用方 (审计/兜底清理) 仍走估算记账。"""
    from alpha_trading_bot.core.position_manager import PositionManager

    from alpha_trading_bot.config.models import Config

    pm = PositionManager(Config())
    pm.update_position(0.01, 44963.2, "BTC/USDT:USDT", side="long")

    spy = MagicMock()
    pm._persistence.record_trade = spy

    pm.clear_position()

    spy.assert_called_once()
    assert spy.call_args.kwargs["reason"].startswith("manual_close")
    assert not pm.has_position()
