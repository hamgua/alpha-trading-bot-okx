"""OKX 原始接口辅助函数，避免 ccxt unified API 隐式 load_markets。"""

import logging
import math
from typing import Any, Dict, List, Optional

from .models.orders import OrderStatus

logger = logging.getLogger(__name__)


def okx_inst_id_from_symbol(symbol: str) -> str:
    """将 ccxt symbol 转换为 OKX instId。"""
    normalized = symbol.strip()
    if "/" not in normalized:
        return normalized.replace("/", "-").replace(":", "-")

    pair, _, contract_suffix = normalized.partition(":")
    base, quote = pair.split("/", 1)
    if contract_suffix:
        return f"{base}-{quote}-SWAP"
    return f"{base}-{quote}"


def get_callable(exchange: Any, snake_name: str, camel_name: str):
    """按 ccxt 新旧命名风格获取 OKX raw 方法。"""
    method = getattr(exchange, snake_name, None)
    if method is None:
        method = getattr(exchange, camel_name, None)
    return method if callable(method) else None


def to_float(value: Any, default: float = 0.0) -> Optional[float]:
    """安全转 float (AQ-015 D1 修复: 坏数不再静默归零/穿透)。

    AQ-009#2 缺陷: 旧实现对坏数静默返回 default=0.0 (坏数归零)、
    对 NaN/inf 原样穿透。新口径 (D1 断言基准):
    - 缺字段 (None / 空串) → 返回 default (缺字段语义保持不变)
    - 无法解析的坏数 → 返回 None (可判别失败), 调用方必须按失败处理
      (跳过本轮/显式报错), 不得静默归零为 0.0 当有效值
    - NaN/inf 非有限值 → 不得原样穿透, 归为无效回退 default
    """
    if value is None:
        return default
    if isinstance(value, str) and not value.strip():
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        logger.warning(f"[okx_raw] 坏数无法解析为 float, 判为无效: {value!r}")
        return None
    if not math.isfinite(result):
        logger.warning(f"[okx_raw] 非有限数值穿透拦截, 回退无效值: {value!r}")
        return default
    return result


def require_float(
    value: Any, field: str, context: str, default: Optional[float] = None
) -> float:
    """解析必须为有限 float 的字段; 坏数/非有限显式抛错 (AQ-015 D1)。

    Args:
        value: 原始字段值
        field: 字段名 (报错上下文用)
        context: 操作上下文 (报错上下文用)
        default: 缺字段 (None/空串) 时的回退值; None 表示缺字段也抛错

    Returns:
        有限 float 值

    Raises:
        ValueError: 字段为坏数、非有限值, 或缺字段且未提供 default
    """
    parsed = to_float(value)
    if parsed is None:
        raise ValueError(
            f"OKX {context} 字段 {field} 无效 (坏数/非有限/缺失): {value!r}"
        )
    return parsed


def ensure_okx_success(response: Dict[str, Any], operation: str) -> None:
    """检查 OKX raw 响应顶层 code (AQ-015 D1 修复: 缺 code 不再默认成功)。

    AQ-009#2 缺陷: 旧实现 response.get('code', '0') 对缺 code 响应
    默认按成功放行。新口径: 缺 code / code 非 '0' / 条目级 sCode 非 0
    一律显式抛错, 调用方按失败处理。
    """
    if not isinstance(response, dict):
        raise RuntimeError(f"OKX {operation} 响应不是 dict, 不可信: {response!r}")
    if "code" not in response:
        raise RuntimeError(f"OKX {operation} 响应缺少 code 字段, 不可信: {response!r}")
    if str(response.get("code")) != "0":
        raise RuntimeError(f"OKX {operation} failed: {response}")
    # 条目级 sCode (子账号/分笔错误码): 存在且非 0 时视为失败
    for item in response.get("data") or []:
        if isinstance(item, dict) and item.get("sCode") is not None:
            if str(item.get("sCode")) not in ("0", ""):
                raise RuntimeError(
                    f"OKX {operation} 条目 sCode 非 0: {response!r}"
                )


def first_data(response: Dict[str, Any]) -> Dict[str, Any]:
    """取 OKX raw 响应第一条 data。"""
    data = response.get("data") or []
    return data[0] if data else {}


def format_okx_number(value: float) -> str:
    """格式化 OKX 请求里的数字，避免 0.100000 这类尾零。"""
    return f"{value:.12g}"


def okx_order_status(state: Optional[str]) -> OrderStatus:
    """将 OKX 订单状态转换为项目订单状态。"""
    status_map = {
        "live": OrderStatus.OPEN,
        "partially_filled": OrderStatus.OPEN,
        "filled": OrderStatus.CLOSED,
        "effective": OrderStatus.CLOSED,
        "canceled": OrderStatus.CANCELED,
        "cancelled": OrderStatus.CANCELED,
        "mmp_canceled": OrderStatus.CANCELED,
        "rejected": OrderStatus.REJECTED,
    }
    return status_map.get((state or "").lower(), OrderStatus.UNKNOWN)


def parse_okx_order(
    raw: Dict[str, Any],
    symbol: str,
    requested_amount: float = 0.0,
) -> Dict[str, Any]:
    """解析 OKX 普通订单为 OrderService 可消费的 dict。

    AQ-015 D1 修复: 数量/成交价字段为坏数或非有限值时显式抛错
    (require_float), 不再静默归零穿透。
    """
    order_id = raw.get("ordId") or raw.get("id") or ""
    state = raw.get("state") or raw.get("status")
    amount = require_float(
        raw.get("sz", requested_amount), "sz", "order", default=requested_amount
    )
    filled_src = raw.get("accFillSz")
    if filled_src is None:
        filled_src = raw.get("fillSz", 0.0)
    filled = require_float(filled_src, "accFillSz", "order", default=0.0)
    remaining = max(amount - filled, 0.0) if amount else 0.0

    return {
        "id": str(order_id),
        "status": okx_order_status(state).value,
        "symbol": symbol,
        "side": raw.get("side", ""),
        "type": raw.get("ordType", ""),
        "amount": amount,
        "filled": filled,
        "remaining": remaining,
        "average": require_float(raw.get("avgPx"), "avgPx", "order", default=0.0),
        "info": raw,
    }


def parse_okx_orders(response: Dict[str, Any], symbol: str) -> List[Dict[str, Any]]:
    """解析 OKX 普通订单列表。"""
    ensure_okx_success(response, "orders")
    return [parse_okx_order(raw, symbol) for raw in response.get("data") or []]


def parse_okx_algo_orders(
    response: Dict[str, Any], symbol: str
) -> List[Dict[str, Any]]:
    """解析 OKX 算法单列表。"""
    ensure_okx_success(response, "algo orders")
    orders = []
    for raw in response.get("data") or []:
        algo_id = raw.get("algoId") or raw.get("id") or ""
        orders.append(
            {
                "id": str(algo_id),
                "status": okx_order_status(raw.get("state")).value,
                "symbol": symbol,
                "type": raw.get("ordType", "conditional"),
                "info": raw,
            }
        )
    return orders
