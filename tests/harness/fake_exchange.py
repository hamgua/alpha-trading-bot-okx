"""ExchangeClient 的内存状态机替身 (AQ-014 W1 harness)。

实现 ExchangeClient 被 TradingBot/StopLossManager 调用的完整接口面
(以 0698e9c 实际签名为准逐一核对):

    initialize / cleanup / symbol / test_mode
    set_leverage / get_balance / get_equity
    get_position / get_position_with_retry / last_query_failed
    get_market_data / get_ohlcv / calculate_max_contracts
    normalize_order_size / normalize_trigger_price / calculate_notional_usdt
    instrument_spec
    create_order / create_order_with_status / create_confirmed_market_order
    get_order_status
    create_stop_loss / create_take_profit
    cancel_order / cancel_algo_order
    get_open_orders / get_algo_orders / get_algo_order_history
    get_trade_bills

内部状态机:
- 余额 (availEq) + 权益 (eq = 余额 + 未实现盈亏)
- 仓位: net (带符号净仓位) / dual (多空分腿) 两种持仓模式, 原始响应
  按对应 posSide 口径输出, 由真实 AccountService 解析
- 订单簿: open / partial / filled / canceled / rejected, 支持 limit
  挂单价触达成交、postOnly 穿越拒单、market 即时成交
- 条件单 (止损/止盈 algo 单): 按触发价穿越方向判定 (多头止损=下穿
  触发、多头止盈=上穿触发, 空头对称), 触发即吃单并生成成交/账单
  流水; 触发价方向校验复刻 OKX 报错文案 (bot 重试逻辑依赖)
- 成交/账单流水: /trade/fills-history 口径 (fillPx/fillSz/fillPnl/fee),
  get_trade_bills 返回生产规范化字段 (realizedPnl/ts)
- 全部写操作进 write log (WriteOp 列表), 供"零未授权写"断言

保真度取舍 (刻意为之, 均在注释标注):
- 撮合在 K线推进 (advance) 时批量结算: 同根内先结算 limit 触达, 再结算
  条件单触发; 缺口越过触发价时按开盘价成交 (模拟滑点方向), 其余按
  触发价/挂单价成交。不做部分成交拆分 (整单成交), partial 状态仅在
  外部注入时使用。
- 读路径 (持仓/余额/行情) 复用生产真实服务 AccountService /
  MarketDataService: FakeExchange 只实现它们依赖的 OKX raw 端点
  (private_get_account_positions 等), 因此 get_position_with_retry 的
  "首查空+验证" 语义、market_data schema 与生产完全同源 —— D5 场景
  能暴露 AQ-009#2 缺陷正是因为这段逻辑是真实代码。
- 权益 = 余额 + 未实现盈亏 (忽略维持保证金占用), 仅供回撤总闸量级参考。
"""

import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from alpha_trading_bot.exchange.account_service import AccountService
from alpha_trading_bot.exchange.market_data import MarketDataService
from alpha_trading_bot.exchange.models.instruments import InstrumentSpec
from alpha_trading_bot.exchange.models.orders import (
    OrderIntent,
    OrderResult,
    OrderStatus,
)
from alpha_trading_bot.exchange.okx_raw import okx_inst_id_from_symbol

from .synthetic_market import SyntheticMarket

logger = logging.getLogger(__name__)

# 生产 ExchangeClient 的同款测试默认 (与 client.py __init__ 对齐)
DEFAULT_CONFIRM_TIMEOUT = 5.0
DEFAULT_CONFIRM_POLL_INTERVAL = 0.25

# OKX BTC-USDT-SWAP 代表性规格 (ctVal=0.01 BTC/张, lotSz=minSz=0.01, tick 0.1)
DEFAULT_INSTRUMENT = {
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


@dataclass
class WriteOp:
    """一次写操作记录 (供"零未授权写"断言)。"""

    seq: int
    op: str
    args: Dict[str, Any]
    ts_ms: int = 0

    def describe(self) -> str:
        brief = {k: v for k, v in self.args.items() if k != "intent"}
        return f"#{self.seq} {self.op} {brief}"


@dataclass
class _Order:
    id: str
    side: str  # buy / sell
    amount: float
    kind: str  # "order" | "stop_loss" | "take_profit"
    state: str  # open/partial/filled/canceled/rejected
    price: Optional[float] = None  # limit 挂单价
    post_only: bool = False
    trigger_price: Optional[float] = None
    filled: float = 0.0
    avg_px: float = 0.0
    created_seq: int = 0
    ts_ms: int = 0
    intent: str = "open"


class FakeExchange:
    """ExchangeClient 接口面的内存替身 (详见模块 docstring)。"""

    SIMULATED_PREFIX = "SIMULATED_"

    def __init__(
        self,
        market: SyntheticMarket,
        symbol: str = "BTC/USDT:USDT",
        balance: float = 1000.0,
        leverage: int = 5,
        position_mode: str = "net",  # net | dual
        test_mode: bool = False,
        fee_rate: float = 0.0005,
        tick_on_order_poll: bool = True,
        advance_on_market_data: bool = True,
        enforce_trigger_side: bool = True,
        max_position_usage: float = 0.30,
        instrument: Optional[Dict[str, Any]] = None,
    ) -> None:
        if position_mode not in ("net", "dual"):
            raise ValueError("position_mode 必须是 net 或 dual")
        self.market = market
        self.symbol = symbol
        self.test_mode = test_mode
        self.leverage = leverage
        self._position_mode = position_mode
        self._fee_rate = fee_rate
        self._max_position_usage = max_position_usage
        self.tick_on_order_poll = tick_on_order_poll
        self.advance_on_market_data = advance_on_market_data
        self.enforce_trigger_side = enforce_trigger_side
        self._order_confirm_timeout_seconds = DEFAULT_CONFIRM_TIMEOUT
        self._order_confirm_poll_interval_seconds = DEFAULT_CONFIRM_POLL_INTERVAL

        # 合约规格 (真实 InstrumentSpec, 归一化/名义价值逻辑与生产同源)
        self._instrument_spec = InstrumentSpec.from_okx(
            instrument or DEFAULT_INSTRUMENT
        )

        # 账户状态
        self._balance = float(balance)  # 可用 USDT (availEq)
        self._pos_side: Optional[str] = None  # long / short
        self._pos_amount = 0.0  # 张数 (正数)
        self._pos_entry = 0.0

        # 订单簿 / 流水
        self._orders: Dict[str, _Order] = {}
        self._bills: List[Dict[str, Any]] = []  # fills-history 原始口径
        self.writes: List[WriteOp] = []

        # 丢回执模拟: >0 时接下来的 N 笔市价单只登记不成交
        self.withhold_next_market_fills = 0

        self._seq = 0
        self._bill_seq = 0

        # 读路径复用生产真实服务 (self 充当 ccxt exchange 角色)
        self._account_service = AccountService(
            self, symbol, allow_short_selling=True
        )
        self._market_data_service = MarketDataService(self, symbol)

    # ==================================================================
    # 写操作日志
    # ==================================================================

    def _log_write(self, op: str, **args: Any) -> WriteOp:
        self._seq += 1
        write = WriteOp(seq=self._seq, op=op, args=args, ts_ms=self._now_ms())
        self.writes.append(write)
        return write

    def writes_for(self, op: str) -> List[WriteOp]:
        return [w for w in self.writes if w.op == op]

    def unauthorized_writes(self, allowed_ops: Tuple[str, ...]) -> List[WriteOp]:
        """返回 allowed 之外的全部写操作 ("零未授权写"断言用)。"""
        return [w for w in self.writes if w.op not in allowed_ops]

    def _now_ms(self) -> int:
        released = self.market.ohlcv("1h", limit=1)
        return int(released[0][0]) if released else 0

    # ==================================================================
    # 生命周期 / 规格
    # ==================================================================

    async def initialize(self) -> None:  # 对齐真实 initialize 签名
        """替身无外部连接, 空实现。"""

    async def cleanup(self) -> None:
        """空实现。"""

    @property
    def instrument_spec(self) -> InstrumentSpec:
        return self._instrument_spec

    def normalize_order_size(self, amount: float) -> float:
        return self._instrument_spec.normalize_size(amount)

    def normalize_trigger_price(self, price: float, position_side: str) -> float:
        rounding = "up" if position_side == "short" else "down"
        return self._instrument_spec.normalize_price(price, rounding)

    def calculate_notional_usdt(self, amount: float, price: float) -> float:
        return self._instrument_spec.notional_usdt(amount, price)

    async def set_leverage(
        self, leverage: int, symbol: Optional[str] = None
    ) -> None:
        # 校验口径与生产 ExchangeClient.set_leverage 一致
        if leverage is None or not isinstance(leverage, int) or leverage < 1:
            raise ValueError(
                f"Invalid leverage: {leverage}. Must be a positive integer."
            )
        target = symbol or self.symbol
        if not target or not isinstance(target, str):
            raise ValueError(
                f"Invalid symbol: {target}. Must be a non-empty string."
            )
        self.leverage = leverage
        self._log_write("set_leverage", leverage=leverage, symbol=target)

    # ==================================================================
    # OKX raw 端点 (供真实 AccountService / MarketDataService 消费)
    # ==================================================================

    def private_get_account_positions(self, params: Dict[str, Any]) -> Dict[str, Any]:
        upl = self._unrealized_pnl()
        inst_id = okx_inst_id_from_symbol(self.symbol)
        data: List[Dict[str, Any]] = []
        if self._pos_amount > 0:
            signed = (
                self._pos_amount if self._pos_side == "long" else -self._pos_amount
            )
            if self._position_mode == "net":
                data.append(
                    {
                        "instId": inst_id,
                        "posSide": "net",
                        "pos": f"{signed:.8f}",
                        "avgPx": f"{self._pos_entry:.1f}",
                        "upl": f"{upl:.8f}",
                    }
                )
            elif self._pos_side == "long":
                data.append(
                    {
                        "instId": inst_id,
                        "posSide": "long",
                        "pos": f"{self._pos_amount:.8f}",
                        "avgPx": f"{self._pos_entry:.1f}",
                        "upl": f"{upl:.8f}",
                    }
                )
            else:
                data.append(
                    {
                        "instId": inst_id,
                        "posSide": "short",
                        "pos": f"{-self._pos_amount:.8f}",
                        "avgPx": f"{self._pos_entry:.1f}",
                        "upl": f"{upl:.8f}",
                    }
                )
        return {"code": "0", "data": data}

    def private_get_account_balance(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "code": "0",
            "data": [
                {
                    "totalEq": f"{self._equity():.8f}",
                    "details": [
                        {
                            "ccy": "USDT",
                            "availEq": f"{self._balance:.8f}",
                            "availBal": f"{self._balance:.8f}",
                            "cashBal": f"{self._balance:.8f}",
                            "eq": f"{self._equity():.8f}",
                            "upl": f"{self._unrealized_pnl():.8f}",
                        }
                    ],
                }
            ],
        }

    def private_get_account_config(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """OKX GET /api/v5/account/config — posMode 端点 (AQ-015 B3 附加保真)。

        真实 OKX 暴露此端点, 生产 OrderService._detect_pos_mode 依赖它识别
        持仓模式。替身按 position_mode 输出: net → net_mode, dual →
        long_short_mode。纯附加端点, 不改变既有读路径语义。
        """
        return {
            "code": "0",
            "data": [
                {
                    "posMode": (
                        "long_short_mode"
                        if self._position_mode == "dual"
                        else "net_mode"
                    )
                }
            ],
        }

    def public_get_market_ticker(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return {"code": "0", "data": [self.market.ticker()]}

    def public_get_market_candles(self, params: Dict[str, Any]) -> Dict[str, Any]:
        bar = str(params.get("bar", "1H"))
        limit = int(str(params.get("limit", "100")))
        timeframe = "15m" if bar.upper() == "15M" else "1h"
        rows = self.market.ohlcv(timeframe, limit=limit)
        # OKX 约定最新在前; _parse_okx_ohlcv 会重排序, 这里照实模拟
        return {"code": "0", "data": list(reversed(rows))}

    # ==================================================================
    # 账户/行情读路径 (委托真实服务)
    # ==================================================================

    async def get_balance(self) -> float:
        return await self._account_service.get_balance()

    async def get_equity(self) -> float:
        return await self._account_service.get_equity()

    async def get_position(self) -> Optional[Dict[str, Any]]:
        return await self._account_service.get_position()

    async def get_position_with_retry(
        self, max_retries: int = 3, retry_delay: float = 1.0
    ) -> Optional[Dict[str, Any]]:
        # 直接复用生产 AccountService 实现 (含首查空+二次验证+失败标记语义,
        # AQ-009#2 缺陷所在 —— 替身不得"修正"它)
        return await self._account_service.get_position_with_retry(
            max_retries, retry_delay
        )

    @property
    def last_query_failed(self) -> bool:
        return self._account_service._last_query_failed

    async def get_ohlcv(
        self, timeframe: str = "1h", limit: int = 100
    ) -> List[List[float]]:
        return await self._market_data_service.get_ohlcv(timeframe, limit)

    async def get_market_data(self) -> Dict[str, Any]:
        # 每次行情快照推进一根 K线并结算撮合 (周期驱动点)
        if self.advance_on_market_data:
            self._settle_bar(self.market.advance())
        return await self._market_data_service.get_market_data()

    async def calculate_max_contracts(self, price: float, leverage: int) -> float:
        """复刻 ExchangeClient.calculate_max_contracts 的张数换算口径。"""
        btc_amount = await self._market_data_service.calculate_max_contracts(
            price, leverage, self.get_balance, self._max_position_usage
        )
        spec = self._instrument_spec
        contracts = float(f"{btc_amount / float(spec.contract_value):.4f}")
        if contracts < float(spec.minimum_size):
            return 0.0
        return self.normalize_order_size(contracts)

    # ==================================================================
    # 普通订单
    # ==================================================================

    def _new_order_id(self, prefix: str = "FAKE") -> str:
        return f"{prefix}-{self._seq + 1:06d}"

    async def create_order(
        self,
        symbol: str,
        side: str,
        amount: float,
        price: Optional[float] = None,
        order_type: str = "market",
        intent: OrderIntent = OrderIntent.OPEN,
        position_side: str = "",
        post_only: bool = False,
    ) -> str:
        self._log_write(
            "create_order",
            symbol=symbol,
            side=side,
            amount=amount,
            price=price,
            order_type=order_type,
            intent=str(getattr(intent, "value", intent)),
            position_side=position_side,
            post_only=post_only,
        )
        if amount <= 0:
            return ""
        order_id = self._new_order_id()
        order = _Order(
            id=order_id,
            side=side,
            amount=amount,
            kind="order",
            state="open",
            price=price if order_type == "limit" else None,
            post_only=post_only,
            created_seq=self._seq,
            ts_ms=self._now_ms(),
            intent=str(getattr(intent, "value", intent)),
        )
        self._orders[order_id] = order

        last = self.market.price
        if order_type == "market":
            if self.withhold_next_market_fills > 0:
                # 丢回执模拟: 订单登记但不成交 (回执永远等不到)
                self.withhold_next_market_fills -= 1
                return order_id
            self._fill(order, last)
            return order_id
        if order_type == "limit":
            if post_only:
                # postOnly 穿越拒单: 下单瞬间会与对手价成交 → 拒
                crossed = (
                    side == "buy"
                    and order.price is not None
                    and order.price <= last
                ) or (side == "sell" and order.price is not None and order.price >= last)
                if crossed:
                    order.state = "rejected"
                    self._log_write(
                        "reject_post_only",
                        order_id=order_id,
                        side=side,
                        price=order.price,
                    )
                    return ""
            return order_id
        order.state = "rejected"
        return ""

    async def create_order_with_status(
        self,
        symbol: str,
        side: str,
        amount: float,
        price: Optional[float] = None,
        order_type: str = "market",
        intent: OrderIntent = OrderIntent.OPEN,
        position_side: str = "",
        post_only: bool = False,
    ) -> OrderResult:
        order_id = await self.create_order(
            symbol, side, amount, price, order_type, intent, position_side, post_only
        )
        if not order_id:
            return OrderResult(
                order_id="",
                status=OrderStatus.REJECTED,
                symbol=symbol,
                side=side,
                order_type=order_type,
                requested_amount=amount,
                filled_amount=0.0,
                remaining_amount=amount,
                average_price=0.0,
                error_message="post_only_crossed" if post_only else "rejected",
            )
        return await self.get_order_status(order_id, symbol)

    async def create_confirmed_market_order(
        self,
        symbol: str,
        side: str,
        amount: float,
        intent: OrderIntent,
        position_side: str,
    ) -> OrderResult:
        # 替身市价单即时成交, 无需确认轮询
        order_id = await self.create_order(
            symbol, side, amount, None, "market", intent, position_side
        )
        return await self.get_order_status(order_id, symbol)

    async def get_order_status(self, order_id: str, symbol: str) -> OrderResult:
        order = self._orders.get(order_id)
        if order is None:
            raise KeyError(f"order not found: {order_id}")
        if (
            self.tick_on_order_poll
            and order.kind == "order"
            and order.state in ("open", "partial")
        ):
            # 轮询即行情推进 (让挂单在轮询窗口内有触达机会)
            self._settle_bar(self.market.advance())
        return self._order_result(order)

    def _order_result(self, order: _Order) -> OrderResult:
        status_map = {
            "open": OrderStatus.OPEN,
            "partial": OrderStatus.OPEN,
            "filled": OrderStatus.CLOSED,
            "canceled": OrderStatus.CANCELED,
            "rejected": OrderStatus.REJECTED,
        }
        remaining = max(order.amount - order.filled, 0.0)
        return OrderResult(
            order_id=order.id,
            status=status_map.get(order.state, OrderStatus.UNKNOWN),
            symbol=self.symbol,
            side=order.side,
            order_type="limit" if order.price is not None else "market",
            requested_amount=order.amount,
            filled_amount=order.filled,
            remaining_amount=remaining,
            average_price=order.avg_px,
        )

    async def cancel_order(self, order_id: str, symbol: str) -> Tuple[bool, str]:
        self._log_write("cancel_order", order_id=order_id)
        order = self._orders.get(order_id)
        if order is None:
            return False, "order_not_found"
        if order.state in ("filled", "canceled", "rejected"):
            # 已终态单撤单失败; already_gone 语义 = 单已不在册 (bot 视为成功)
            return False, "already_gone"
        order.state = "canceled"
        return True, ""

    async def get_open_orders(self, symbol: str) -> list:
        return [
            {"id": o.id, "side": o.side, "info": {"ordId": o.id, "state": o.state}}
            for o in self._orders.values()
            if o.kind == "order" and o.state in ("open", "partial")
        ]

    # ==================================================================
    # 条件单 (止损/止盈 algo 单)
    # ==================================================================

    async def create_stop_loss(
        self, symbol: str, side: str, amount: float, stop_price: float
    ) -> str:
        self._log_write(
            "create_stop_loss",
            symbol=symbol,
            side=side,
            amount=amount,
            stop_price=stop_price,
        )
        if self.enforce_trigger_side:
            last = self.market.price
            # 报错文案与生产重试逻辑 (stop_loss_manager) 匹配的字符串一致
            if side == "sell" and stop_price >= last:
                raise ValueError("SL trigger price must be less than the last price")
            if side == "buy" and stop_price <= last:
                raise ValueError("SL trigger price must be greater than the last price")
        return self._create_algo("stop_loss", side, amount, stop_price)

    async def create_take_profit(
        self, symbol: str, side: str, amount: float, take_profit_price: float
    ) -> str:
        self._log_write(
            "create_take_profit",
            symbol=symbol,
            side=side,
            amount=amount,
            take_profit_price=take_profit_price,
        )
        if self.enforce_trigger_side:
            last = self.market.price
            if side == "sell" and take_profit_price <= last:
                raise ValueError("TP trigger price must be greater than the last price")
            if side == "buy" and take_profit_price >= last:
                raise ValueError("TP trigger price must be less than the last price")
        return self._create_algo("take_profit", side, amount, take_profit_price)

    def _create_algo(
        self, kind: str, side: str, amount: float, trigger_price: float
    ) -> str:
        algo_id = self._new_order_id("FAKE-ALGO")
        self._orders[algo_id] = _Order(
            id=algo_id,
            side=side,
            amount=amount,
            kind=kind,
            state="open",
            trigger_price=trigger_price,
            created_seq=self._seq,
            ts_ms=self._now_ms(),
        )
        return algo_id

    async def cancel_algo_order(self, algo_id: str, symbol: str) -> Tuple[bool, str]:
        self._log_write("cancel_algo_order", algo_id=algo_id)
        order = self._orders.get(algo_id)
        if order is None or order.state in ("filled", "canceled", "rejected"):
            return False, "already_gone"
        order.state = "canceled"
        return True, ""

    async def get_algo_orders(self, symbol: str) -> list:
        result = []
        for o in self._orders.values():
            if o.kind not in ("stop_loss", "take_profit") or o.state != "open":
                continue
            info: Dict[str, Any] = {
                "algoId": o.id,
                "ordType": "conditional",
                "state": "live",
            }
            if o.kind == "stop_loss":
                info["slTriggerPx"] = f"{o.trigger_price:.1f}"
            else:
                info["tpTriggerPx"] = f"{o.trigger_price:.1f}"
            result.append({"id": o.id, "info": info})
        return result

    async def get_algo_order_history(
        self,
        symbol: str,
        algo_id: str = "",
        limit: int = 20,
        ord_types: Optional[list] = None,
        state: str = "",
    ) -> list:
        # 复刻生产守卫: OKX 50015 要求 algoId/state 必填其一
        if not algo_id and not state:
            return []
        wanted_state = (state or "").lower()
        result = []
        for o in self._orders.values():
            if o.kind not in ("stop_loss", "take_profit"):
                continue
            if algo_id and o.id != algo_id:
                continue
            okx_state = {
                "open": "live",
                "filled": "filled",
                "canceled": "canceled",
                "rejected": "order_failed",
            }.get(o.state, o.state)
            if wanted_state and okx_state != wanted_state:
                continue
            info: Dict[str, Any] = {
                "algoId": o.id,
                "ordType": "conditional",
                "state": okx_state,
            }
            if o.kind == "stop_loss":
                info["slTriggerPx"] = f"{o.trigger_price:.1f}"
            else:
                info["tpTriggerPx"] = f"{o.trigger_price:.1f}"
            if o.state == "filled":
                info["avgPx"] = f"{o.avg_px:.1f}"
            result.append({"id": o.id, "info": info})
            if len(result) >= limit:
                break
        return result

    # ==================================================================
    # 成交账单
    # ==================================================================

    async def get_trade_bills(self, symbol: str, limit: int = 20) -> list:
        # 与生产 ExchangeClient.get_trade_bills 相同的规范化字段
        rows = [
            {
                **bill,
                "realizedPnl": bill.get("fillPnl", ""),
                "ts": bill.get("fillTime") or bill.get("ts") or "",
            }
            for bill in reversed(self._bills)  # OKX 最新在前
        ]
        return rows[: max(min(limit, 100), 1)]

    # ==================================================================
    # 撮合引擎 (K线推进时结算)
    # ==================================================================

    def _settle_bar(self, bar: Any) -> None:
        """单根 K线撮合: 先 limit 触达, 再条件单触发 (文档化顺序)。"""
        # 1) limit 挂单触达
        for order in list(self._orders.values()):
            if order.kind != "order" or order.state not in ("open", "partial"):
                continue
            if order.price is None:
                continue
            if order.side == "buy" and bar.low <= order.price:
                # 缺口低于挂单价时按开盘价成交 (买方更有利)
                px = min(order.price, bar.open)
                self._fill(order, px, ts_ms=bar.ts)
            elif order.side == "sell" and bar.high >= order.price:
                px = max(order.price, bar.open)
                self._fill(order, px, ts_ms=bar.ts)
        # 2) 条件单按高低价触发 (AQ-014 W1-r2 修复: 按"触发价相对现价的
        #    穿越方向"判定, 而非仅按 side)。
        #    多头保护 (side=sell): 止损触发价在下方 → 下穿触发 (low<=trigger);
        #      止盈触发价在上方 → 上穿触发 (high>=trigger)。
        #    空头保护 (side=buy) 对称。旧逻辑只看 side, 多头止盈单 (side=sell,
        #    触发价高于现价) 因 low<=trigger 恒成立而在下一根 bar 立即误触发。
        for order in list(self._orders.values()):
            if order.kind not in ("stop_loss", "take_profit"):
                continue
            if order.state != "open" or order.trigger_price is None:
                continue
            trigger = order.trigger_price
            downside_trigger = (
                (order.side == "sell" and order.kind == "stop_loss")
                or (order.side == "buy" and order.kind == "take_profit")
            )
            if downside_trigger:
                if bar.low <= trigger:
                    # 开盘已下穿触发价 → 按开盘价成交 (止损滑点方向)
                    px = min(trigger, bar.open)
                    self._fill(order, px, ts_ms=bar.ts)
            else:
                if bar.high >= trigger:
                    # 开盘已上穿触发价 → 按开盘价成交 (止盈跳空方向)
                    px = max(trigger, bar.open)
                    self._fill(order, px, ts_ms=bar.ts)

    def _fill(self, order: _Order, price: float, ts_ms: Optional[int] = None) -> None:
        """整单成交 (不做部分成交拆分, 见模块 docstring 取舍说明)。"""
        ts = ts_ms if ts_ms is not None else self._now_ms()
        qty = order.amount - order.filled
        ct_val = float(self._instrument_spec.contract_value)
        signed_delta = qty if order.side == "buy" else -qty

        realized = 0.0
        if self._pos_amount > 0 and self._pos_side is not None:
            same_direction = (
                (self._pos_side == "long" and signed_delta > 0)
                or (self._pos_side == "short" and signed_delta < 0)
            )
            if not same_direction:
                # 减仓/翻转: 按平仓数量结算已实现盈亏
                closed = min(qty, self._pos_amount)
                direction = 1.0 if self._pos_side == "long" else -1.0
                realized = (price - self._pos_entry) * direction * ct_val * closed
        signed_pos = self._signed_pos() + signed_delta
        if self._pos_amount == 0 or (
            self._pos_side is not None
            and (self._pos_side == "long") != (signed_pos > 0)
        ):
            # 新开仓或方向翻转 → 重置入场价
            self._pos_entry = price
        self._signed_pos_set(signed_pos)

        fee = abs(price) * qty * ct_val * self._fee_rate
        self._balance += realized - fee

        order.filled = order.amount
        order.avg_px = price
        order.state = "filled"

        self._bill_seq += 1
        self._bills.append(
            {
                "billId": f"FAKE-BILL-{self._bill_seq:06d}",
                "tradeId": f"FAKE-TRADE-{self._bill_seq:06d}",
                "ordId": order.id,
                "instId": okx_inst_id_from_symbol(self.symbol),
                "side": order.side,
                "posSide": "net"
                if self._position_mode == "net"
                else self._pos_hint(),
                "fillPx": f"{price:.12g}",
                "fillSz": f"{qty:.12g}",
                "fillPnl": f"{realized:.12g}",
                "fee": f"{-fee:.12g}",
                "feeCcy": "USDT",
                "fillTime": str(ts),
                "state": "filled",
            }
        )

    def _pos_hint(self) -> str:
        return self._pos_side or "net"

    def _signed_pos(self) -> float:
        if self._pos_amount <= 0 or self._pos_side is None:
            return 0.0
        return self._pos_amount if self._pos_side == "long" else -self._pos_amount

    def _signed_pos_set(self, signed: float) -> None:
        if math.isclose(signed, 0.0, abs_tol=1e-12):
            self._pos_side = None
            self._pos_amount = 0.0
            self._pos_entry = 0.0
            return
        self._pos_side = "long" if signed > 0 else "short"
        self._pos_amount = abs(signed)

    def _unrealized_pnl(self) -> float:
        if self._pos_amount <= 0 or self._pos_side is None:
            return 0.0
        last = self.market.price
        ct_val = float(self._instrument_spec.contract_value)
        direction = 1.0 if self._pos_side == "long" else -1.0
        return (last - self._pos_entry) * direction * ct_val * self._pos_amount

    def _equity(self) -> float:
        return self._balance + self._unrealized_pnl()

    # ==================================================================
    # 状态查询辅助 (测试断言用, 非生产接口)
    # ==================================================================

    @property
    def balance(self) -> float:
        return self._balance

    @property
    def position_snapshot(self) -> Dict[str, Any]:
        return {
            "side": self._pos_side,
            "amount": self._pos_amount,
            "entry_price": self._pos_entry,
            "unrealized_pnl": self._unrealized_pnl(),
        }

    def order_state(self, order_id: str) -> str:
        order = self._orders.get(order_id)
        return order.state if order else "missing"

    def live_algos(self) -> List[str]:
        return [
            o.id
            for o in self._orders.values()
            if o.kind in ("stop_loss", "take_profit") and o.state == "open"
        ]

    def orders_of_kind(self, kind: str) -> List["_Order"]:
        """按类型导出订单 (kind: order/stop_loss/take_profit), 测试断言用。"""
        return [o for o in self._orders.values() if o.kind == kind]

    def last_order_of_kind(self, kind: str) -> Optional["_Order"]:
        orders = self.orders_of_kind(kind)
        return orders[-1] if orders else None
