"""
订单服务 - 下单、撤单、止损止盈
增强版：订单状态确认、部分成交处理
"""

import asyncio
import logging
from dataclasses import replace
from typing import Any, Dict, Optional

from .models.orders import OrderIntent, OrderResult, OrderStatus, StopOrderResult
from .okx_raw import (
    ensure_okx_success,
    first_data,
    format_okx_number,
    get_callable,
    okx_inst_id_from_symbol,
    parse_okx_order,
)

logger = logging.getLogger(__name__)


class OrderService:
    """订单服务（带状态确认）"""

    POS_MODE_ONEWAY = "net_mode"
    POS_MODE_HEDGE = "long_short_mode"
    POS_MODE_UNKNOWN = "unknown"

    def __init__(self, exchange, symbol: str):
        self.exchange = exchange
        self.symbol = symbol
        self._stop_orders: Dict[str, str] = {}
        self._pos_mode: str = self.POS_MODE_UNKNOWN
        self._pos_mode_detected: bool = False
        # 2026-12 AQ-015 B3 ②a: posMode 检测失败标记 (查询异常/错误码/空数据)。
        # 检测失败时仍按 one-way 兼容口径继续 (登记绿测钉住该口径, 见
        # test_stop_loss_posside_fix.py / test_zero_behavior_golden.py), 但必须
        # 留 critical 审计痕并置位本标记, 供对账/审计链路识别"模式不明"订单。
        self._pos_mode_uncertain: bool = False

    def _detect_pos_mode(self) -> str:
        """查询 OKX 账户配置，识别持仓模式（one-way / hedge）。

        OKX API: GET /api/v5/account/config
        返回字段: posMode (long_short_mode | net_mode)

        检测失败时 fallback 到 one-way（posSide="net"），原因是 OKX 账户默认是
        单向持仓，且 "net" 是兼容性最强的取值。

        2026-12 AQ-015 B3 ②a: 检测"失败"(接口异常/非零码/空数据) 与"接口
        不可用"(ccxt 未暴露) 分开留痕 —— 失败路径置 ``_pos_mode_uncertain``
        并记 critical 审计 (方向: 宁可不撤不平, 不可错单; 模式不明订单必须
        可追溯)。返回值口径保持不变 (登记绿测钉住 fallback 行为)。
        """
        if self._pos_mode_detected:
            return self._pos_mode
        try:
            method = get_callable(
                self.exchange,
                "private_get_account_config",
                "privateGetAccountConfig",
            )
            if method is None:
                logger.warning(
                    "[posMode] OKX 账户配置接口不可用，默认 one-way (posSide=net)"
                )
                self._pos_mode = self.POS_MODE_ONEWAY
            else:
                response = method()
                ensure_okx_success(response, "account config")
                raw = first_data(response) or {}
                if not raw:
                    # 成功码但无数据 = 无法确认模式, 按检测失败留痕
                    raise ValueError("empty account config data")
                pos_mode = raw.get("posMode", self.POS_MODE_ONEWAY)
                if pos_mode not in (self.POS_MODE_ONEWAY, self.POS_MODE_HEDGE):
                    raise ValueError(f"unrecognized posMode: {pos_mode!r}")
                self._pos_mode = pos_mode
                self._pos_mode_uncertain = False
                logger.info(f"[posMode] OKX 账户持仓模式: {pos_mode}")
        except Exception as e:
            logger.critical(
                "[posMode][审计] 持仓模式检测失败，按 one-way 兼容口径继续 "
                "(posSide=net)，本服务后续订单标记为模式不明: %s",
                e,
                exc_info=True,
            )
            self._pos_mode = self.POS_MODE_ONEWAY
            self._pos_mode_uncertain = True
        finally:
            self._pos_mode_detected = True
        return self._pos_mode

    def _resolve_pos_side(self, side: str) -> str:
        """根据持仓模式生成正确的 posSide。

        Args:
            side: 订单方向（buy/sell）

        Returns:
            OKX 接受的 posSide:
              - one-way 模式: "net"
              - hedge 模式:   "long"（平多仓）或 "short"（平空仓）
        """
        pos_mode = self._detect_pos_mode()
        if pos_mode == self.POS_MODE_HEDGE:
            return "long" if side == "sell" else "short"
        return "net"

    def reset_pos_mode_cache(self) -> None:
        """重置 posMode 缓存（用于测试或模式切换后）。"""
        self._pos_mode = self.POS_MODE_UNKNOWN
        self._pos_mode_detected = False
        self._pos_mode_uncertain = False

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
        """创建订单（向后兼容，返回order_id）"""
        result = await self.create_order_with_status(
            symbol, side, amount, price, order_type, intent, position_side, post_only
        )
        return result.order_id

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
        """
        创建订单并返回完整状态

        Args:
            symbol: 交易对
            side: 方向 (buy/sell)
            amount: 数量
            price: 价格（限价单）
            order_type: 订单类型 (market/limit)

        Returns:
            OrderResult: 订单执行结果
        """
        logger.info(
            f"[订单创建] 提交订单: symbol={symbol}, side={side}, "
            f"type={order_type}, amount={amount}, price={price}"
        )

        try:
            method = get_callable(
                self.exchange, "private_post_trade_order", "privatePostTradeOrder"
            )
            if method is not None:
                order = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: self._create_order_direct(
                        method,
                        symbol,
                        side,
                        amount,
                        price,
                        order_type,
                        intent,
                        position_side,
                        post_only,
                    ),
                )
            else:
                raise RuntimeError("OKX raw order endpoint is unavailable")

            result = self._parse_order_response(order, amount)

            if result.is_rejected:
                logger.error(
                    f"[订单创建] 订单被拒绝: ID={result.order_id}, "
                    f"原因={result.error_message}"
                )
            elif result.is_partially_filled:
                logger.warning(
                    f"[订单创建] 部分成交: ID={result.order_id}, "
                    f"已成交={result.filled_amount}, 剩余={result.remaining_amount}"
                )
            else:
                logger.info(
                    f"[订单创建] 订单成功: ID={result.order_id}, "
                    f"状态={result.status.value}, 成交={result.filled_amount}"
                )

            return result

        except Exception as e:
            logger.error(f"[订单创建] 订单异常: {e}")
            return OrderResult(
                order_id="",
                status=OrderStatus.REJECTED,
                symbol=symbol,
                side=side,
                order_type=order_type,
                requested_amount=amount,
                filled_amount=0,
                remaining_amount=amount,
                average_price=0,
                error_message=str(e),
            )

    @staticmethod
    def _preserve_observed_fill(
        previous: OrderResult, observed: OrderResult
    ) -> OrderResult:
        """在后续查询缺少成交字段时保留已确认成交。"""
        if not observed.order_id:
            return previous

        requested_amount = observed.requested_amount or previous.requested_amount
        if observed.filled_amount >= previous.filled_amount:
            average_price = observed.average_price or previous.average_price
            return replace(
                observed,
                requested_amount=requested_amount,
                average_price=average_price,
            )

        return replace(
            observed,
            requested_amount=requested_amount,
            filled_amount=previous.filled_amount,
            remaining_amount=max(observed.remaining_amount, previous.remaining_amount),
            average_price=previous.average_price,
        )

    async def create_confirmed_market_order(
        self,
        symbol: str,
        side: str,
        amount: float,
        intent: OrderIntent,
        position_side: str,
        timeout_seconds: float,
        poll_interval_seconds: float,
    ) -> OrderResult:
        """提交一次市价单，并轮询到终态或撤销超时剩余数量。"""
        result = await self.create_order_with_status(
            symbol=symbol,
            side=side,
            amount=amount,
            order_type="market",
            intent=intent,
            position_side=position_side,
        )
        if not result.order_id or result.is_rejected or result.is_terminal:
            return result

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        latest = result

        # 市价单只能提交一次；确认阶段仅查询同一订单，超时后尝试撤销剩余数量。
        while True:
            observed = await self.get_order_status(result.order_id, symbol)
            latest = self._preserve_observed_fill(latest, observed)
            if latest.is_terminal:
                return latest

            remaining_seconds = deadline - loop.time()
            if remaining_seconds <= 0:
                break
            await asyncio.sleep(min(poll_interval_seconds, remaining_seconds))

        try:
            await self.cancel_order(result.order_id, symbol)
        except Exception as e:
            logger.error(f"[订单确认] 超时撤单失败: ID={result.order_id}, 错误={e}")

        try:
            final = await self.get_order_status(result.order_id, symbol)
        except Exception as e:
            logger.error(f"[订单确认] 撤单后查询失败: ID={result.order_id}, 错误={e}")
            return latest

        return self._preserve_observed_fill(latest, final)

    def _create_order_direct(
        self,
        method,
        symbol: str,
        side: str,
        amount: float,
        price: Optional[float],
        order_type: str,
        intent: OrderIntent = OrderIntent.OPEN,
        position_side: str = "",
        post_only: bool = False,
    ) -> Dict[str, Any]:
        """绕过 ccxt load_markets，直接调用 OKX 普通下单接口。"""
        params = {
            "instId": okx_inst_id_from_symbol(symbol),
            "tdMode": "cross",
            "side": side,
            "ordType": order_type,
            "sz": format_okx_number(amount),
        }
        if order_type != "market" and price is not None:
            params["px"] = format_okx_number(price)
        # 2026-12-03 P2 修复 (日志滑点分析): postOnly 限价开仓。
        # 价格已穿越点差时交易所直接拒单 (本周期放弃开仓),
        # 成交时只付 maker 费, 不付 taker 滑点。
        if post_only and order_type != "market":
            params["postOnly"] = "true"

        pos_mode = self._detect_pos_mode()
        is_reduce_intent = intent in {OrderIntent.CLOSE, OrderIntent.REDUCE}
        if pos_mode == self.POS_MODE_HEDGE:
            # 2026-12 AQ-015 B3 ②a: hedge 模式 posSide 与订单意图/方向对齐。
            # 平仓/只减单缺 posSide 不再直接拒单 —— 按方向确定性推导
            # (sell 只可能减多腿, buy 只可能减空腿); 开仓单缺 posSide 仍拒单
            # (无法区分新开与误标的平仓, 宁可不单不可错单)。
            params["posSide"] = self._resolve_hedge_pos_side(
                side, intent, position_side
            )
        if is_reduce_intent:
            params["reduceOnly"] = "true"
            if pos_mode != self.POS_MODE_HEDGE:
                params["posSide"] = "net"

        response = method(params)
        self._ensure_okx_order_item_success(response, "place order")
        raw = first_data(response)
        raw.setdefault("state", "live")
        raw.setdefault("side", side)
        raw.setdefault("ordType", order_type)
        raw.setdefault("sz", params["sz"])
        if price is not None:
            raw.setdefault("avgPx", format_okx_number(price))
        return parse_okx_order(raw, symbol, amount)

    @staticmethod
    def _resolve_hedge_pos_side(
        side: str, intent: OrderIntent, position_side: str
    ) -> str:
        """hedge 模式下解析并校验 posSide 腿字段 (AQ-009#3 显式校验)。

        平仓/只减语义 (CLOSE/REDUCE): sell 只能减多腿 (posSide=long),
        buy 只能减空腿 (posSide=short) —— 方向唯一确定, 调用方缺省时按
        此推导; 调用方显式传值但与方向矛盾时拒单 (防撤错侧/反手错单)。

        开仓语义 (OPEN): buy 开多腿, sell 开空腿; 缺 position_side 时拒单
        —— 开仓方向无法从 reduceOnly 缺失反推调用方是否误把平仓标成开仓,
        宁可不单不可错单 (fail-closed + 审计)。

        Args:
            side: 订单方向 (buy/sell)
            intent: 订单意图 (OPEN/CLOSE/REDUCE)
            position_side: 调用方传入的腿字段 (可空)

        Returns:
            校验/推导后的 posSide ("long"/"short")

        Raises:
            ValueError: 方向与腿矛盾, 或开仓单缺腿字段 (拒单并留审计)
        """
        is_reduce_intent = intent in {OrderIntent.CLOSE, OrderIntent.REDUCE}
        if is_reduce_intent:
            # 平仓/只减: 方向唯一确定腿归属
            expected = "long" if side == "sell" else "short"
            if position_side and position_side != expected:
                raise ValueError(
                    "hedge mode posSide mismatch: side="
                    f"{side} intent={intent.value} requires posSide="
                    f"{expected}, got {position_side!r} (拒单, 防错侧单)"
                )
            return expected
        # 开仓: buy→long / sell→short; 缺腿字段拒单 (fail-closed)
        expected = "long" if side == "buy" else "short"
        if not position_side:
            raise ValueError(
                "position_side is required in hedge mode "
                f"(side={side}, intent={intent.value}; 开仓单缺腿字段拒单, "
                "宁可不单不可错单)"
            )
        if position_side != expected:
            raise ValueError(
                "hedge mode posSide mismatch: side="
                f"{side} intent={intent.value} requires posSide="
                f"{expected}, got {position_side!r} (拒单, 防错向开仓)"
            )
        return position_side

    @staticmethod
    def _ensure_okx_order_item_success(
        response: Dict[str, Any], operation: str
    ) -> None:
        ensure_okx_success(response, operation)
        raw = first_data(response)
        if raw and str(raw.get("sCode", "0")) != "0":
            raise RuntimeError(f"OKX {operation} failed: {response}")

    def _parse_order_response(
        self, order: Dict, requested_amount: float
    ) -> OrderResult:
        """解析交易所订单响应"""
        if order is None:
            logger.warning("[订单解析] 订单响应为None，可能已执行")
            # 返回一个待确认的状态，让上层处理
            return OrderResult(
                order_id="",
                status=OrderStatus.OPEN,  # 假设订单已提交，等待确认
                symbol="",
                side="",
                order_type="market",
                requested_amount=requested_amount,
                filled_amount=0,
                remaining_amount=requested_amount,
                average_price=0,
                error_message="订单响应为None，可能已执行",
            )

        order_id = order.get("id", "") or ""
        status_str = (order.get("status") or "unknown").lower()
        symbol = order.get("symbol", "")
        side = order.get("side", "")
        order_type = order.get("type", "market")

        filled = float(order.get("filled", 0) or 0)
        remaining = float(order.get("remaining", 0) or 0)
        avg_price = float(order.get("average", 0) or 0)

        status_map = {
            "open": OrderStatus.OPEN,
            "closed": OrderStatus.CLOSED,
            "canceled": OrderStatus.CANCELED,
            "cancelled": OrderStatus.CANCELED,
            "rejected": OrderStatus.REJECTED,
            "expired": OrderStatus.EXPIRED,
        }
        status = status_map.get(status_str, OrderStatus.UNKNOWN)

        error_message = None
        error_code = None
        if status == OrderStatus.REJECTED:
            info = order.get("info", {})
            error_message = info.get("sMsg", "订单被拒绝")
            error_code = info.get("sCode", "")

        return OrderResult(
            order_id=str(order_id),
            status=status,
            symbol=symbol,
            side=side,
            order_type=order_type,
            requested_amount=requested_amount,
            filled_amount=filled,
            remaining_amount=remaining,
            average_price=avg_price,
            error_message=error_message,
            error_code=error_code,
        )

    async def create_stop_loss(
        self,
        symbol: str,
        side: str,
        amount: float,
        stop_price: float,
    ) -> str:
        """创建止损单（向后兼容）"""
        result = await self.create_stop_loss_with_status(
            symbol, side, amount, stop_price
        )
        return result.order_id

    async def create_stop_loss_with_status(
        self,
        symbol: str,
        side: str,
        amount: float,
        stop_price: float,
    ) -> StopOrderResult:
        """
        创建止损单并返回状态

        Args:
            symbol: 交易对
            side: 方向
            amount: 数量
            stop_price: 止损价

        Returns:
            StopOrderResult: 止损单执行结果
        """
        logger.info(
            f"[止损单创建] 提交止损单: symbol={symbol}, side={side}, "
            f"amount={amount}, stop_price={stop_price}"
        )

        try:
            method = get_callable(
                self.exchange,
                "private_post_trade_order_algo",
                "privatePostTradeOrderAlgo",
            )
            if method is not None:
                order = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: self._create_algo_order_direct(
                        method,
                        symbol,
                        side,
                        amount,
                        {"slTriggerPx": stop_price, "slOrdPx": -1},
                    ),
                )
            else:
                raise RuntimeError("OKX raw algo order endpoint is unavailable")

            algo_id = order.get("info", {}).get("algoId", order.get("id", ""))
            self._stop_orders[str(stop_price)] = str(algo_id)

            logger.info(
                f"[止损单创建] 止损单成功: ID={algo_id}, 止损价={stop_price}, 数量={amount}"
            )

            return StopOrderResult(
                order_id=str(algo_id),
                stop_price=stop_price,
                amount=amount,
                status=OrderStatus.OPEN,
            )

        except Exception as e:
            logger.error(f"[止损单创建] 止损单失败: {e}")
            return StopOrderResult(
                order_id="",
                stop_price=stop_price,
                amount=amount,
                status=OrderStatus.REJECTED,
            )

    def _create_algo_order_direct(
        self,
        method,
        symbol: str,
        side: str,
        amount: float,
        trigger_params: Dict[str, float],
    ) -> Dict[str, Any]:
        """绕过 ccxt load_markets，直接调用 OKX 算法单接口。"""
        pos_side = self._resolve_pos_side(side)
        params = {
            "instId": okx_inst_id_from_symbol(symbol),
            "tdMode": "cross",
            "side": side,
            "ordType": "conditional",
            "sz": format_okx_number(amount),
            "reduceOnly": "true",
            "posSide": pos_side,
        }
        for key, value in trigger_params.items():
            params[key] = "-1" if value == -1 else format_okx_number(value)

        response = method(params)
        self._ensure_okx_order_item_success(response, "place algo order")
        raw = first_data(response)
        algo_id = raw.get("algoId") or raw.get("id") or ""
        return {"id": str(algo_id), "info": raw}

    async def create_take_profit(
        self,
        symbol: str,
        side: str,
        amount: float,
        take_profit_price: float,
    ) -> StopOrderResult:
        """
        创建止盈单

        Args:
            symbol: 交易对
            side: 方向
            amount: 数量
            take_profit_price: 止盈价

        Returns:
            StopOrderResult: 止盈单执行结果
        """
        logger.info(
            f"[止盈单创建] 提交止盈单: symbol={symbol}, side={side}, "
            f"amount={amount}, take_profit_price={take_profit_price}"
        )

        try:
            method = get_callable(
                self.exchange,
                "private_post_trade_order_algo",
                "privatePostTradeOrderAlgo",
            )
            if method is not None:
                order = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: self._create_algo_order_direct(
                        method,
                        symbol,
                        side,
                        amount,
                        {"tpTriggerPx": take_profit_price, "tpOrdPx": -1},
                    ),
                )
            else:
                raise RuntimeError("OKX raw algo order endpoint is unavailable")

            algo_id = order.get("info", {}).get("algoId", order.get("id", ""))
            self._stop_orders[str(take_profit_price)] = str(algo_id)

            logger.info(
                f"[止盈单创建] 止盈单成功: ID={algo_id}, 止盈价={take_profit_price}, 数量={amount}"
            )

            return StopOrderResult(
                order_id=str(algo_id),
                stop_price=take_profit_price,
                amount=amount,
                status=OrderStatus.OPEN,
            )

        except Exception as e:
            logger.error(f"[止盈单创建] 止盈单失败: {e}")
            return StopOrderResult(
                order_id="",
                stop_price=take_profit_price,
                amount=amount,
                status=OrderStatus.REJECTED,
                error_message=str(e),
            )

    async def cancel_order(self, order_id: str, symbol: str) -> tuple[bool, str]:
        """取消订单

        Returns:
            tuple: (success: bool, reason: str)
                - (True, "success") - 取消成功
                - (False, "already_gone") - 订单已成交/取消/不存在
                - (False, "failed") - 取消失败
        """
        try:
            logger.info(f"[订单取消] 取消订单: ID={order_id}, symbol={symbol}")
            method = get_callable(
                self.exchange,
                "private_post_trade_cancel_order",
                "privatePostTradeCancelOrder",
            )
            if method is not None:
                params = {
                    "instId": okx_inst_id_from_symbol(symbol),
                    "ordId": order_id,
                }
                await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self._cancel_order_direct(method, params)
                )
            else:
                raise RuntimeError("OKX raw cancel-order endpoint is unavailable")
            logger.info(f"[订单取消] 订单取消成功: {order_id}")
            return (True, "success")
        except Exception as e:
            error_msg = str(e)
            # 订单已成交/取消/不存在时，取消失败是正常的，降低日志级别
            if (
                "51400" in error_msg
                or "does not exist" in error_msg
                or "filled" in error_msg
            ):
                logger.warning(f"[订单取消] 订单已不存在: {order_id}, 错误={error_msg}")
                return (False, "already_gone")
            else:
                logger.error(f"[订单取消] 取消订单失败: {order_id}, 错误={error_msg}")
                return (False, "failed")

    def _cancel_order_direct(self, method, params: Dict[str, str]) -> None:
        """绕过 ccxt load_markets，直接调用 OKX 普通撤单接口。"""
        response = method(params)
        self._ensure_okx_order_item_success(response, "cancel order")

    async def cancel_algo_order(self, algo_id: str, symbol: str) -> tuple[bool, str]:
        """取消算法单（止损单、止盈单等）

        Args:
            algo_id: 算法单ID (algoId)
            symbol: 交易对，如 BTC/USDT:USDT

        Returns:
            tuple: (success: bool, reason: str)
                - (True, "success") - 取消成功
                - (False, "already_gone") - 订单已成交/取消/不存在
                - (False, "failed") - 取消失败
        """
        try:
            # 转换交易对格式: BTC/USDT:USDT -> BTC-USDT-SWAP (期货合约格式)
            inst_id = okx_inst_id_from_symbol(symbol)

            logger.info(f"[算法单取消] 取消算法单: ID={algo_id}, instId={inst_id}")
            method = get_callable(
                self.exchange,
                "private_post_trade_cancel_algos",
                "privatePostTradeCancelAlgos",
            )
            if method is None:
                raise RuntimeError("OKX raw cancel-algos endpoint is unavailable")
            response = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: method([{"instId": inst_id, "algoId": algo_id}]),
            )
            self._ensure_okx_order_item_success(response, "cancel algo order")
            logger.info(f"[算法单取消] 算法单取消成功: {algo_id}")
            return (True, "success")
        except Exception as e:
            error_msg = str(e)
            # 订单已成交/取消/不存在时，取消失败是正常的
            if (
                "51400" in error_msg
                or "does not exist" in error_msg
                or "filled" in error_msg
            ):
                logger.warning(
                    f"[算法单取消] 算法单已不存在: {algo_id}, 错误={error_msg}"
                )
                return (False, "already_gone")
            else:
                logger.error(
                    f"[算法单取消] 取消算法单失败: {algo_id}, 错误={error_msg}"
                )
                return (False, "failed")

    async def get_order_status(self, order_id: str, symbol: str) -> OrderResult:
        """
        查询订单状态

        Args:
            order_id: 订单ID
            symbol: 交易对

        Returns:
            OrderResult: 订单状态
        """
        try:
            method = get_callable(
                self.exchange, "private_get_trade_order", "privateGetTradeOrder"
            )
            if method is not None:
                params = {
                    "instId": okx_inst_id_from_symbol(symbol),
                    "ordId": order_id,
                }
                order = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self._get_order_status_direct(method, params, symbol)
                )
            else:
                raise RuntimeError("OKX raw order-status endpoint is unavailable")
            return self._parse_order_response(order, order.get("amount", 0))
        except Exception as e:
            logger.error(f"[订单查询] 查询订单状态失败: {order_id}, 错误={e}")
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.UNKNOWN,
                symbol=symbol,
                side="",
                order_type="",
                requested_amount=0,
                filled_amount=0,
                remaining_amount=0,
                average_price=0,
                error_message=str(e),
            )

    def _get_order_status_direct(
        self, method, params: Dict[str, str], symbol: str
    ) -> Dict[str, Any]:
        """绕过 ccxt load_markets，直接调用 OKX 订单详情接口。"""
        response = method(params)
        ensure_okx_success(response, "fetch order")
        raw = first_data(response)
        return parse_okx_order(raw, symbol)

    def get_stop_order_id(self, stop_price: float) -> Optional[str]:
        """获取止损单ID"""
        return self._stop_orders.get(str(stop_price))


def create_order_service(exchange, symbol: str) -> OrderService:
    """创建订单服务实例"""
    return OrderService(exchange, symbol)
