"""
市场数据服务 - K线和技术指标
"""

import asyncio
import logging
import math
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .okx_raw import (
    ensure_okx_success,
    get_callable,
    okx_inst_id_from_symbol,
    require_float,
    to_float,
)

logger = logging.getLogger(__name__)


class MarketDataService:
    """市场数据服务"""

    def __init__(self, exchange, symbol: str):
        self.exchange = exchange
        self.symbol = symbol
        self._last_valid_ticker: Dict[str, Any] = {}

    def validate_price_data(self, price: float, source: str = "unknown") -> bool:
        if price <= 0:
            logger.warning(f"无效价格数据: {price}, 来源: {source}")
            return False
        if price > 1000000:
            logger.warning(f"异常价格数据: {price}, 来源: {source}")
            return False
        return True

    def _get_okx_ticker_method(self):
        return get_callable(
            self.exchange, "public_get_market_ticker", "publicGetMarketTicker"
        )

    def _get_okx_candles_method(self):
        return get_callable(
            self.exchange, "public_get_market_candles", "publicGetMarketCandles"
        )

    @staticmethod
    def _okx_bar_from_timeframe(timeframe: str) -> str:
        """将 ccxt timeframe 转换为 OKX candle bar。"""
        timeframe_map = {
            "1h": "1H",
            "2h": "2H",
            "4h": "4H",
            "6h": "6H",
            "12h": "12H",
            "1d": "1D",
            "1w": "1W",
            "1M": "1M",
        }
        return timeframe_map.get(timeframe, timeframe)

    def _parse_okx_ohlcv(self, response: Dict[str, Any]) -> List[List[float]]:
        ensure_okx_success(response, "candles")

        candles = []
        for raw in response.get("data") or []:
            if len(raw) < 6:
                continue
            # AQ-015 D1: K线字段坏数/非有限显式抛错, 不再静默归零;
            # 异常由 get_ohlcv 统一记录并降级为空列表 (后续链路 fail-closed)
            candles.append(
                [
                    int(require_float(raw[0], "ts", "candles")),
                    require_float(raw[1], "open", "candles"),
                    require_float(raw[2], "high", "candles"),
                    require_float(raw[3], "low", "candles"),
                    require_float(raw[4], "close", "candles"),
                    require_float(raw[5], "vol", "candles"),
                ]
            )
        candles.sort(key=lambda candle: candle[0])
        return candles

    def _parse_okx_ticker(self, response: Dict[str, Any]) -> Dict[str, Any]:
        ensure_okx_success(response, "ticker")

        data = response.get("data") or []
        if not data:
            return {}

        raw = data[0]
        # AQ-015 D1: ticker 关键字段坏数/非有限显式抛错 (由 get_ticker 降级处理)
        last = require_float(raw.get("last"), "last", "ticker")
        open_24h = require_float(
            raw.get("open24h"), "open24h", "ticker", default=0.0
        )
        percentage = ((last - open_24h) / open_24h * 100) if open_24h > 0 else 0.0

        return {
            "symbol": self.symbol,
            "last": last,
            "high": require_float(
                raw.get("high24h"), "high24h", "ticker", default=0.0
            ),
            "low": require_float(raw.get("low24h"), "low24h", "ticker", default=0.0),
            "baseVolume": require_float(
                raw.get("volCcy24h"), "volCcy24h", "ticker", default=0.0
            ),
            "percentage": percentage,
            "info": raw,
        }

    async def get_ohlcv(
        self, timeframe: str = "1h", limit: int = 100
    ) -> List[List[float]]:
        """获取K线数据"""
        try:
            method = self._get_okx_candles_method()
            if method is not None:
                params = {
                    "instId": okx_inst_id_from_symbol(self.symbol),
                    "bar": self._okx_bar_from_timeframe(timeframe),
                    "limit": str(limit),
                }
                ohlcv = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self._parse_okx_ohlcv(method(params))
                )
            else:
                raise RuntimeError("OKX raw candles endpoint is unavailable")
            return ohlcv
        except Exception as e:
            logger.error(f"获取K线数据失败: {e}")
            return []

    async def get_ticker(self) -> Dict[str, Any]:
        """获取 ticker 数据"""
        try:
            method = self._get_okx_ticker_method()
            if method is not None:
                ticker = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: self._parse_okx_ticker(
                        method({"instId": okx_inst_id_from_symbol(self.symbol)})
                    ),
                )
            else:
                raise RuntimeError("OKX raw ticker endpoint is unavailable")
            if ticker and ticker.get("last", 0) > 0:
                self._last_valid_ticker = ticker
            return ticker
        except Exception as e:
            logger.error(f"获取ticker失败: {e}")
            return self._last_valid_ticker if self._last_valid_ticker else {}

    async def get_market_data(self) -> Dict[str, Any]:
        """获取市场数据 - 包含技术指标"""
        ticker = await self.get_ticker()
        current_price = ticker.get("last", 0) if ticker else 0

        if not self.validate_price_data(current_price, "ticker"):
            current_price = self._last_valid_ticker.get("last", 0)
            if not self.validate_price_data(current_price, "last_valid_ticker"):
                logger.warning("价格数据无效，使用 0")

        ohlcv = await self.get_ohlcv(limit=100)

        closes = [c[4] for c in ohlcv] if ohlcv else []
        highs = [c[2] for c in ohlcv] if ohlcv else []
        lows = [c[3] for c in ohlcv] if ohlcv else []

        from ..utils.technical import calculate_all_indicators

        technical_data = {}
        if len(closes) >= 50:
            technical_data = calculate_all_indicators(closes, highs, lows, closes)

        recent_drop = self._calculate_recent_drop(closes)
        short_term_drop = self._calculate_short_term_drop(closes)
        short_term_rise = self._calculate_short_term_rise(closes)
        hourly_changes = self._calculate_hourly_changes(closes)

        # 2026-11 底部捕获: 15m 双窗口 (24h 粒度)。
        # 100×1H 上下文对急跌/急涨太慢 (11-21 底部在几根 1H 内成形),
        # 给 AI 提供 24h 15m 窗口的低价位置/近 4h 动量, 提升底部识别。
        recent_15m_summary = await self._build_recent_15m_summary(current_price)

        return {
            "symbol": self.symbol,
            "price": ticker.get("last", 0),
            "high": ticker.get("high", 0),
            "low": ticker.get("low", 0),
            "volume": ticker.get("baseVolume", 0),
            "change_percent": ticker.get("percentage", 0),
            "technical": technical_data,
            # 趋势跟踪通道 24h 摆动止损用 (2026-11-25): 1h 高低点, 与 price_history 对齐
            "high_history": highs,
            "low_history": lows,
            "recent_drop_percent": recent_drop,
            "short_term_drop_percent": short_term_drop,
            "short_term_rise_percent": short_term_rise,
            "price_history": closes,
            "hourly_changes": hourly_changes,
            "recent_15m_summary": recent_15m_summary,
        }

    async def _build_recent_15m_summary(
        self, current_price: float
    ) -> Optional[Dict[str, float]]:
        """构建 24h 15m K线摘要 (失败返回 None, 不影响主流程)。

        Returns:
            {low_24h_15m, high_24h_15m, position_pct (当前价在区间位置 0-100),
            change_4h_pct (近 4h 涨跌幅%)} 或 None
        """
        try:
            ohlcv_15m = await self.get_ohlcv(timeframe="15m", limit=96)
            if len(ohlcv_15m) < 16:
                return None
            closes = [c[4] for c in ohlcv_15m]
            lows = [c[3] for c in ohlcv_15m]
            highs = [c[2] for c in ohlcv_15m]
            low_24h = min(lows)
            high_24h = max(highs)
            if high_24h <= 0 or low_24h <= 0 or high_24h == low_24h:
                return None
            ref_price = current_price or closes[-1]
            position_pct = (ref_price - low_24h) / (high_24h - low_24h) * 100
            # 近 4h = 最近 16 根 15m K线
            change_4h_pct = (
                (closes[-1] - closes[-17]) / closes[-17] * 100
                if len(closes) >= 17 and closes[-17] > 0
                else 0.0
            )
            return {
                "low_24h_15m": low_24h,
                "high_24h_15m": high_24h,
                "position_pct": max(0.0, min(100.0, position_pct)),
                "change_4h_pct": change_4h_pct,
            }
        except Exception as e:
            logger.warning(f"获取15m K线摘要失败（不影响主流程）: {e}")
            return None

    def _calculate_recent_drop(self, closes: List[float]) -> float:
        if len(closes) < 2:
            return 0.0

        recent_prices = closes[-2:]
        if len(recent_prices) >= 2:
            start_price = recent_prices[0]
            end_price = recent_prices[-1]
            if start_price > 0:
                drop_percent = (end_price - start_price) / start_price
                return drop_percent

        return 0.0

    def _calculate_short_term_drop(self, closes: List[float]) -> float:
        if len(closes) < 4:
            return 0.0

        start_price = closes[-4]
        end_price = closes[-1]

        if start_price > 0:
            drop_percent = (end_price - start_price) / start_price
            return drop_percent

        return 0.0

    def _calculate_short_term_rise(self, closes: List[float]) -> float:
        if len(closes) < 4:
            return 0.0

        start_price = closes[-4]
        end_price = closes[-1]

        if start_price > 0:
            rise_percent = (end_price - start_price) / start_price
            return rise_percent

        return 0.0

    def _calculate_hourly_changes(self, closes: List[float]) -> List[float]:
        if len(closes) < 2:
            return []
        changes = []
        for i in range(1, len(closes)):
            if closes[i - 1] > 0:
                change = (closes[i] - closes[i - 1]) / closes[i - 1]
                changes.append(change)
        return changes

    def calculate_1h_drop(self, ohlcv: List[List[float]]) -> float:
        if not ohlcv or len(ohlcv) < 2:
            return 0.0

        latest_candle = ohlcv[-1]
        open_price = latest_candle[1]
        close_price = latest_candle[4]

        if open_price > 0:
            return (close_price - open_price) / open_price

        return 0.0

    async def calculate_max_contracts(
        self,
        price: float,
        leverage: int,
        get_balance_func: Callable[[], Awaitable[float]],
        max_position_usage: float = 0.30,
    ) -> float:
        """根据余额和杠杆计算最大可交易 BTC 数量（非 OKX 张数）

        返回值量纲为 BTC 数量 = 余额 × max_position_usage × leverage ÷ price；
        张数（OKX sz，1 张 = ctVal BTC）换算与最小张数检查由 ExchangeClient 层负责，
        本层不做张数截断，也不按最小张数拒绝小数值。

        Args:
            price: 当前价格
            leverage: 杠杆倍数
            get_balance_func: 获取余额的异步函数
            max_position_usage: 最大使用余额比例 (默认30%)

        Returns:
            最大可交易 BTC 数量（全精度公式值）；余额非正或余额未知时返回 0.0

        Raises:
            无 —— 但失败与"真空"分口径留审计 (AQ-015 D4):
            查询失败/余额非有限 → "余额未知"拒绝容量; 余额为 0 → "无法开仓"。
        """
        try:
            # AQ-015 D4: 余额查询失败 (get_balance 已改为显式抛错) 与
            # "余额为 0" 严格区分, 两者都拒绝给出可下单容量, 但审计日志
            # 口径不同, 不得把查询失败伪装成余额为 0。
            balance = await get_balance_func()
        except Exception as e:
            logger.error(f"[容量] 余额查询失败, 拒绝给出可下单容量: {e}")
            return 0.0

        if balance is None or not math.isfinite(balance):
            logger.warning(f"[容量] 余额未知/非有限 ({balance!r}), 拒绝给出可下单容量")
            return 0.0
        if balance <= 0:
            logger.warning("余额为0，无法开仓")
            return 0.0

        safe_balance = balance * max_position_usage
        btc_amount = (safe_balance * leverage) / price

        logger.info(
            f"最大可交易 BTC 数量: {btc_amount:.8f} "
            f"(余额:{balance} USDT, 使用比例:{max_position_usage * 100:.0f}%, "
            f"杠杆:{leverage}x, 价格:{price})"
        )
        return btc_amount


def create_market_data_service(exchange, symbol: str) -> MarketDataService:
    """创建市场数据服务实例"""
    return MarketDataService(exchange, symbol)
