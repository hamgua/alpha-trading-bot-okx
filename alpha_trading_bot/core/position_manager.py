"""
仓位管理器
处理开仓、平仓、止损止盈、仓位计算
支持状态持久化和崩溃恢复
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config.models import Config
from .state_persistence import StatePersistence, create_state_persistence
from .trading_state_machine import derive_lifecycle_state

logger = logging.getLogger(__name__)


@dataclass
class Position:
    """持仓信息"""

    symbol: str
    side: str
    amount: float
    entry_price: float
    unrealized_pnl: float = 0.0
    entry_time: Optional[str] = None  # 入场时间ISO格式，向后兼容
    # 2026-11-26 P0-2: 开仓来源 (trend/oversold/climax/ai), 反手保护用
    origin: str = ""


def _to_float(value: Any, default: float = 0.0) -> float:
    """安全转 float (交易所字段可能为 str/None)。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class PositionManager:
    """仓位管理器（支持持久化）"""

    def __init__(
        self,
        config: Optional[Config] = None,
        data_dir: Optional[Path] = None,
    ):
        self.config = config or Config.from_env()
        self._position: Optional[Position] = None
        self._entry_price: float = 0.0
        self._stop_order_id: Optional[str] = None
        self._last_stop_price: float = 0.0  # 上次设置的止损价，用于容错比较
        self._take_profit_order_id: Optional[str] = None  # 止盈单ID
        self._last_take_profit_price: float = 0.0  # 上次设置的止盈价
        # 最近平仓时间戳（ISO；P0-2 平仓后冷却门禁）
        self._last_close_at: str = ""

        self._entry_time: Optional[str] = None  # 入场时间ISO格式
        # 追踪持仓期间的最高价/最低价（真正的追踪止损）
        self._highest_price_since_entry: float = 0.0  # 做多时追踪最高价
        self._lowest_price_since_entry: float = 0.0  # 做空时追踪最低价
        # 开仓时锁定的初始止损价 (2026-11-25 追踪止损 R 基准, 重启可恢复)
        self._initial_stop_price: float = 0.0
        # 开仓时锁定的动态止损百分比（来自规则引擎），None=未锁定，使用全局默认
        self._entry_dynamic_stop_loss_percent: Optional[float] = None
        # 2026-11-26 P0-2: 开仓来源 (update_from_exchange 重建 Position 时保留)
        self._position_origin: str = ""

        # 初始化持久化管理器
        self._persistence = create_state_persistence(data_dir)

        # 从持久化存储恢复状态
        self._restore_from_persistence()

    def _restore_from_persistence(self) -> None:
        """从持久化存储恢复状态"""
        try:
            state = self._persistence.load_state()

            if state.position:
                self._position = Position(
                    symbol=state.position.symbol,
                    side=state.position.side,
                    amount=state.position.amount,
                    entry_price=state.position.entry_price,
                    unrealized_pnl=state.position.unrealized_pnl,
                )
                self._entry_price = state.position.entry_price
                self._stop_order_id = state.position.stop_order_id
                self._last_stop_price = state.position.last_stop_price  # 恢复上次止损价
                self._take_profit_order_id = state.position.take_profit_order_id
                self._last_take_profit_price = state.position.last_take_profit_price
                self._highest_price_since_entry = (
                    state.position.highest_price_since_entry
                )  # 恢复做多最高价
                self._lowest_price_since_entry = (
                    state.position.lowest_price_since_entry
                )  # 恢复做空最低价
                self._initial_stop_price = (
                    state.position.initial_stop_price
                )  # 恢复初始止损价
                # 2026-11-26 P0-2: 恢复开仓来源 (反手保护跨重启生效)
                self._position_origin = state.position.origin or ""

                logger.info(
                    f"[持久化恢复] 已恢复持仓: {self._position.symbol} "
                    f"{self._position.side} {self._position.amount}@{self._position.entry_price}, "
                    f"止损单: {self._stop_order_id}, 上次止损价: {self._last_stop_price}, "
                    f"止盈单: {self._take_profit_order_id}, "
                    f"上次止盈价: {self._last_take_profit_price}, "
                    f"做多最高价: {self._highest_price_since_entry}, 做空最低价: {self._lowest_price_since_entry}"
                    f", 初始止损价: {self._initial_stop_price}"
                    f", 来源: {self._position_origin or 'ai'}"
                )
        except Exception as e:
            logger.warning(f"[持久化恢复] 恢复状态失败: {e}")
        finally:
            # 平仓时间戳独立于持仓存在与否（平仓后本地已无持仓，
            # 冷却状态必须跨重启保留 —— P0-2；load_state 有内存缓存）
            try:
                self._last_close_at = self._persistence.load_state().last_close_at
            except Exception:
                self._last_close_at = ""

    @property
    def last_close_at(self) -> str:
        """最近平仓时间戳（ISO，无则空串）。"""
        return self._last_close_at

    def mark_last_close(self) -> None:
        """标记平仓时间并持久化（P0-2 平仓后冷却门禁）。"""
        self._persistence.mark_last_close()
        try:
            self._last_close_at = self._persistence.load_state().last_close_at
        except Exception:
            self._last_close_at = ""
        logger.info(f"[平仓冷却] 已标记平仓时间: {self._last_close_at or 'N/A'}")

    def is_in_post_close_cooldown(self, minutes: int) -> bool:
        """是否处于平仓后冷却窗口内（P0-2）。

        无记录 / 冷却时长 ≤ 0 / 时间戳解析失败 → False（fail-open：
        冷却是成本优化，不是安全门）。
        """
        if minutes <= 0 or not self._last_close_at:
            return False
        try:
            last_close = datetime.fromisoformat(self._last_close_at)
        except ValueError:
            return False
        return (datetime.now() - last_close).total_seconds() < minutes * 60

    # ------------------------------------------------------------------
    # 2026-11-26 P0-3 / P2-10: 每日计数与信号连续确认 (持久化跨重启)
    # ------------------------------------------------------------------

    def save_daily_counts(
        self,
        daily_open_counts: Dict[str, int],
        trend_follow_counts: Dict[str, int],
        oversold_buy_counts: Dict[str, int],
        climax_short_counts: Dict[str, int],
    ) -> None:
        """持久化每日计数 (P0-3, 重启不再清零)。"""
        self._persistence.save_daily_counts(
            daily_open_counts,
            trend_follow_counts,
            oversold_buy_counts,
            climax_short_counts,
        )

    def load_daily_counts(self) -> tuple:
        """恢复每日计数 (P0-3)。失败返回四个空 dict。"""
        return self._persistence.load_daily_counts()

    def save_signal_streak(self, last_signal: str, streak: int) -> None:
        """持久化信号连续确认状态 (P2-10)。"""
        self._persistence.save_signal_streak(last_signal, streak)

    def load_signal_streak(self) -> tuple:
        """恢复信号连续确认状态 (P2-10)。失败返回 ("", 0)。"""
        return self._persistence.get_signal_streak()

    @property
    def position(self) -> Optional[Position]:
        """获取当前持仓"""
        return self._position

    @property
    def position_side(self) -> str:
        """获取持仓方向 (long/short/none)"""
        if self._position is None:
            return "none"
        return self._position.side

    @property
    def entry_price(self) -> float:
        """获取入场价"""
        return self._entry_price

    @property
    def entry_time(self) -> Optional[str]:
        """获取入场时间 (ISO, 无则 None)。2026-11-26 P0-2 反手保护用。"""
        return self._entry_time

    @property
    def stop_order_id(self) -> Optional[str]:
        """获取止损单ID"""
        return self._stop_order_id

    @property
    def last_stop_price(self) -> float:
        """获取上次设置的止损价"""
        return self._last_stop_price

    @property
    def last_take_profit_price(self) -> float:
        """获取上次设置的止盈价"""
        return self._last_take_profit_price

    @property
    def entry_dynamic_stop_loss_percent(self) -> Optional[float]:
        """开仓时锁定的动态止损百分比，None=未锁定"""
        return self._entry_dynamic_stop_loss_percent

    def set_entry_dynamic_stop_loss_percent(self, pct: Optional[float]) -> None:
        """在开仓成功后由 adaptive_bot 调用，锁定当次开仓使用的动态止损百分比。

        合理范围 [0.0005, 0.05]，超出该范围或 None 时清空锁定
        """
        if pct is None or not (0.0005 <= pct <= 0.05):
            self._entry_dynamic_stop_loss_percent = None
        else:
            self._entry_dynamic_stop_loss_percent = float(pct)

    @property
    def take_profit_order_id(self) -> Optional[str]:
        """获取止盈单ID"""
        return self._take_profit_order_id

    @property
    def last_take_profit_price(self) -> float:
        """获取上次设置的止盈价"""
        return self._last_take_profit_price

    @property
    def highest_price_since_entry(self) -> float:
        """获取做多时追踪的最高价"""
        return self._highest_price_since_entry

    @property
    def lowest_price_since_entry(self) -> float:
        """获取做空时追踪的最低价"""
        return self._lowest_price_since_entry

    @property
    def initial_stop_price(self) -> float:
        """获取开仓时锁定的初始止损价 (追踪止损 R 基准, 未设置=0)"""
        return self._initial_stop_price

    def set_initial_stop(self, stop_price: float) -> None:
        """锁定开仓初始止损价 (2026-11-25 追踪止损 R 基准)。

        幂等: 已设置过 (>0) 则忽略——R = |entry - initial_stop| 必须在开仓时
        锁定, 后续止损上移 (保本/追踪) 不改变 R 基准, 否则 R 会随止损漂移,
        保本/激活阈值语义失真。开仓路径调用; 平仓时随 clear_position 清零。
        """
        if self._initial_stop_price > 0:
            return
        if stop_price <= 0:
            return
        self._initial_stop_price = float(stop_price)
        logger.info(f"[追踪止损] 锁定初始止损价: {self._initial_stop_price}")
        # 持久化 (重启后追踪口径可恢复)
        if self._position:
            self._persistence.save_position(
                symbol=self._position.symbol,
                side=self._position.side,
                amount=self._position.amount,
                entry_price=self._entry_price,
                stop_order_id=self._stop_order_id,
                last_stop_price=self._last_stop_price,
                take_profit_order_id=self._take_profit_order_id,
                last_take_profit_price=self._last_take_profit_price,
                highest_price_since_entry=self._highest_price_since_entry,
                lowest_price_since_entry=self._lowest_price_since_entry,
                initial_stop_price=self._initial_stop_price,
                origin=self._position_origin,
            )

    def calculate_trailing_stop(
        self, current_price: float, atr_percent: float = 0.0
    ) -> Optional[float]:
        """计算追踪止损候选价 (2026-11-25 / 模块 1, 只收紧不放松)。

        语义 (多空对称, R = |entry - initial_stop|, 开仓时锁定):
        - 浮盈 ≥ trailing_breakeven_at_r (1R): 候选保本价 entry×(1∓0.001)
          (0.1% 缓冲防平价往返扫损)
        - 浮盈 ≥ trailing_activate_at_r (2R): 候选 = 2R 后极值 ∓ trailing_atr_mult
          × ATR(1h) (多: 最高价 - 3×ATR; 空: 最低价 + 3×ATR), 与保本候选取更紧者
        - 只收紧: 多仓候选 ≤ last_stop_price (或无历史止损) 才返回; 空仓镜像。
        - initial_stop_price ≤ 0 / R ≤ 0 / trailing_stop_enabled=False → None
          (旧状态 JSON 无 initial_stop 时优雅降级, 不抛异常)。
        atr_percent 为 0~1 比率 (与 technical 口径一致), 0 → 仅保本段可用。
        """
        cfg = self.config.trading
        if not cfg.trailing_stop_enabled:
            return None
        if self._position is None or self._entry_price <= 0:
            return None
        if self._initial_stop_price <= 0 or current_price <= 0:
            return None
        entry = self._entry_price
        risk = abs(entry - self._initial_stop_price)
        if risk <= 0:
            return None

        # 浮盈 R 数 (多: 价涨为盈; 空: 价跌为盈)
        if self._position.side == "long":
            r_profit = (current_price - entry) / risk
        elif self._position.side == "short":
            r_profit = (entry - current_price) / risk
        else:
            return None

        candidates: List[float] = []
        if r_profit >= cfg.trailing_breakeven_at_r:
            # 保本段: 入场价 ±0.1% 缓冲 (多在上方, 空在下方)
            if self._position.side == "long":
                candidates.append(entry * 1.001)
            else:
                candidates.append(entry * 0.999)
        if r_profit >= cfg.trailing_activate_at_r:
            # 追踪段: 2R 后极值 ∓ 3×ATR(1h); 极值未初始化时用当前价兜底
            atr_abs = (
                atr_percent * current_price if atr_percent and atr_percent > 0 else 0.0
            )
            if self._position.side == "long":
                extreme = self._highest_price_since_entry or current_price
                candidates.append(extreme - cfg.trailing_atr_mult * atr_abs)
            else:
                extreme = self._lowest_price_since_entry or current_price
                candidates.append(extreme + cfg.trailing_atr_mult * atr_abs)
        if not candidates:
            return None

        # 只收紧不放松: 多取更紧 (更高) 者且须高于当前止损; 空镜像 (更低)
        last_stop = self._last_stop_price
        if self._position.side == "long":
            candidate = max(candidates)
            if last_stop > 0 and candidate <= last_stop:
                return None
            return candidate
        candidate = min(candidates)
        if last_stop > 0 and candidate >= last_stop:
            return None
        return candidate

    def update_price_tracking(self, current_price: float, position_side: str) -> None:
        """更新价格追踪（追踪持仓期间的最高/最低价）"""
        if position_side == "long":
            if current_price > self._highest_price_since_entry:
                self._highest_price_since_entry = current_price
                logger.info(
                    f"[价格追踪] 更新做多最高价: {self._highest_price_since_entry}"
                )
        elif position_side == "short":
            if (
                current_price < self._lowest_price_since_entry
                or self._lowest_price_since_entry == 0
            ):
                self._lowest_price_since_entry = current_price
                logger.info(
                    f"[价格追踪] 更新做空最低价: {self._lowest_price_since_entry}"
                )

    def reset_price_tracking(self) -> None:
        """重置价格追踪（新开仓时调用）"""
        self._highest_price_since_entry = 0.0
        self._lowest_price_since_entry = 0.0
        # 新仓重新锁定初始止损 (旧仓的 R 基准不得残留)
        self._initial_stop_price = 0.0

    def has_position(self) -> bool:
        """是否有持仓"""
        return self._position is not None and self._entry_price > 0

    def get_position_duration_hours(self) -> float:
        """获取持仓时长（小时），无持仓返回0"""
        if not self._entry_time:
            return 0.0
        try:
            entry_dt = datetime.fromisoformat(self._entry_time)
            delta = datetime.now() - entry_dt
            return max(0.0, delta.total_seconds() / 3600.0)
        except (ValueError, TypeError):
            return 0.0

    def get_position_health(self, current_price: float = 0.0) -> str:
        """评估持仓健康度

        业务逻辑:
        - fresh: 新开仓(<1小时)
        - healthy: 持仓中且浮盈
        - warning: 持仓中且浮亏
        - profitable: 持仓较久且显著盈利
        - stale: 持仓过久且亏损
        """
        if not self.has_position():
            return "none"
        duration = self.get_position_duration_hours()
        if duration < 1.0:
            return "fresh"
        pnl_pct = 0.0
        if current_price > 0 and self._entry_price > 0:
            if self._position and self._position.side == "long":
                pnl_pct = (current_price - self._entry_price) / self._entry_price * 100
            elif self._position and self._position.side == "short":
                pnl_pct = (self._entry_price - current_price) / self._entry_price * 100
        if duration > 4.0:
            if pnl_pct > 2.0:
                return "profitable"
            if pnl_pct < 0:
                return "stale"
            return "healthy"
        if pnl_pct >= 0:
            return "healthy"
        return "warning"

    def get_position_context(self, current_price: float = 0.0) -> Dict[str, Any]:
        """获取持仓上下文信息（供AI Prompt使用）"""
        if not self.has_position() or not self._position:
            return {}
        return {
            "side": self._position.side,
            "amount": self._position.amount,
            "entry_price": self._entry_price,
            "unrealized_pnl": self._position.unrealized_pnl,
            # 2026-12-07 修复: 盈亏百分比区分方向 —— 旧实现对 short 恒为
            # (现价-入场)/入场, 12-05 空单浮盈时日志/AI prompt 显示 -3.5%~-12.5%
            # (账户实际浮盈 +0.18~+0.64 USDT), 符号反向误导 AI 平仓决策。
            # 与 get_position_health 同口径。
            "pnl_percent": (
                (
                    (self._entry_price - current_price) / self._entry_price * 100
                    if self._position.side == "short"
                    else (current_price - self._entry_price) / self._entry_price * 100
                )
                if self._entry_price > 0 and current_price > 0
                else 0.0
            ),
            "duration_hours": round(self.get_position_duration_hours(), 2),
            "health": self.get_position_health(current_price),
            "lifecycle_state": derive_lifecycle_state(
                self.has_position(),
                self._stop_order_id,
                self._take_profit_order_id,
            ).value,
            "highest_price": self._highest_price_since_entry,
            "lowest_price": self._lowest_price_since_entry,
        }

    def update_from_exchange(self, position_data: dict) -> None:
        """从交易所数据更新持仓信息（并持久化）

        当 allow_short_selling=False 时，AccountService 返回 side="short_to_close"，
        表示需要平仓的做空仓位，此处归一化为 "short" 以确保止损计算正常工作。
        """
        if position_data:
            previous_amount = self._position.amount if self._position else 0.0
            side = position_data["side"]
            # short_to_close 归一化为 short，确保止损/止盈计算能正确处理
            if side == "short_to_close":
                side = "short"
                logger.info("[仓位更新] short_to_close 归一化为 short，用于止损计算")

            live_amount = float(position_data["amount"])
            if (
                previous_amount > 0
                and live_amount > 0
                and live_amount < previous_amount
                and self._take_profit_order_id
            ):
                logger.info(
                    f"[仓位更新] 检测到仓位减少: {previous_amount} -> {live_amount}，"
                    "清理已触发/失效的止盈单状态"
                )
                self._take_profit_order_id = None
                self._last_take_profit_price = 0.0

            self._position = Position(
                symbol=position_data["symbol"],
                side=side,
                amount=live_amount,
                entry_price=position_data["entry_price"],
                # 2026-12-07 修复: 回填交易所未实现盈亏 —— 旧实现丢弃
                # account_service 返回的 unrealized_pnl, [持仓状态] 日志恒显
                # "0.00 USDT" 且 AI prompt 拿到假值 (12-05~12-07 日志实例)。
                unrealized_pnl=_to_float(position_data.get("unrealized_pnl")),
                # 2026-11-26 P0-2: 保留开仓来源 (交易所侧不感知 origin)
                origin=self._position_origin,
            )
            self._entry_price = position_data["entry_price"]

            # 初始化价格追踪（如果还未追踪过）
            # 当从交易所恢复持仓时，用入场价初始化最高/最低价
            if self._position.side == "long" and self._highest_price_since_entry == 0:
                self._highest_price_since_entry = self._entry_price
                logger.info(
                    f"[仓位更新] 初始化做多最高价: {self._highest_price_since_entry}"
                )
            elif self._position.side == "short" and self._lowest_price_since_entry == 0:
                self._lowest_price_since_entry = self._entry_price
                logger.info(
                    f"[仓位更新] 初始化做空最低价: {self._lowest_price_since_entry}"
                )

            # 持久化保存
            self._persistence.save_position(
                symbol=position_data["symbol"],
                side=side,
                amount=position_data["amount"],
                entry_price=position_data["entry_price"],
                stop_order_id=self._stop_order_id,
                last_stop_price=self._last_stop_price,
                take_profit_order_id=self._take_profit_order_id,
                last_take_profit_price=self._last_take_profit_price,
                highest_price_since_entry=self._highest_price_since_entry,
                lowest_price_since_entry=self._lowest_price_since_entry,
                initial_stop_price=self._initial_stop_price,
                origin=self._position_origin,
            )

            logger.info(
                f"[仓位更新] 从交易所更新持仓: {self._position.symbol}, "
                f"方向:{self._position.side}, 数量:{self._position.amount}, 入场价:{self._position.entry_price}"
            )
        else:
            self._position = None
            # 2026-12-03 日志分析 (P1 修复): 同步清空持久化持仓状态。
            # 旧实现只清内存, 磁盘状态文件残留旧持仓 → 进程重启后
            # _restore_from_persistence 恢复幽灵仓位 (12-01 18:33 实例:
            # 16:14 已确认平掉的空单被重启恢复并重复归因/重打冷却)。
            # clear_position 对空状态是幂等无副作用的。
            try:
                self._persistence.clear_position()
            except Exception as e:
                logger.warning(
                    f"[仓位更新] 交易所无持仓, 持久化清空失败 " f"(下轮对账重试): {e}"
                )
            logger.info("[仓位更新] 交易所返回无持仓信息")

    def calculate_stop_price(
        self,
        current_price: float,
        dynamic_atr_percent: Optional[float] = None,
    ) -> float:
        """
        计算止损价 (做多仓位)

        止损逻辑:
        当 stop_loss_entry_based=True (智能止损模式):
        1. 首次建仓/亏损状态(当前价 <= 建仓价): 止损价 = 建仓价 × 99.95%
        2. 盈利状态(当前价 > 建仓价):
           - 价差 >= 容错且浮盈 >= 收紧门槛: 止损价 = 建仓价 × 99.98% (收紧止损)
           - 价差未达门槛: 止损价 = 建仓价 × 99.95% (不更新)

        当 stop_loss_entry_based=False (传统模式):
        1. 新建仓/亏损状态: 止损价 = 当前价格 × (1 - stop_loss_percent)
        2. 盈利状态(当前价 > 入场价): 止损价 = 当前价格 × (1 - stop_loss_profit_percent)

        Args:
            current_price: 当前价格
            dynamic_atr_percent: 可选 ATR 百分比 (0~1)。梦 2026-08-24-profit-tp-sl-optimize
                引入：当传入时，临时覆盖 _entry_dynamic_stop_loss_percent；用于避免被
                ±5-min wick 刷掉；下限 0.003 (0.30%) / 上限 0.05 (5%) 兜底防护。

        Returns:
            止损价 (做多) 或 0.0 (无效)
        """
        if self._position is None or self._entry_price == 0:
            return 0.0

        # 只处理做多仓位
        if self._position.side != "long":
            return 0.0

        # 备份原 dynamic_stop_loss_percent 防止污染 (梦 2026-08-24-profit-tp-sl-optimize P1-ATR-SL)
        backup_dynamic = self._entry_dynamic_stop_loss_percent

        # 梦 2026-08-24-profit-tp-sl-optimize / P1 (ATR-SL)：当显式传入 dynamic_atr_percent
        # 且其值为有限数时，临时覆盖 _entry_dynamic_stop_loss_percent，避免被 ±5-min wick
        # 刷掉。下限 0.003 (0.30%) 防止 ATR 极低时止损过近；上限 0.05 (5%) 防止意外
        # 远离市价导致开仓即被止损。
        try:
            atr_value = (
                float(dynamic_atr_percent) if dynamic_atr_percent is not None else None
            )
        except (TypeError, ValueError):
            atr_value = None
        if atr_value is not None and atr_value > 0:
            clamped = max(0.003, min(atr_value, 0.05))
            self._entry_dynamic_stop_loss_percent = clamped

        try:
            if self.config.stop_loss.stop_loss_entry_based:
                return self._calculate_entry_based_stop_loss(
                    current_price,
                    dynamic_atr_percent=dynamic_atr_percent,
                )
            else:
                return self._calculate_current_price_based_stop_loss(current_price)
        finally:
            # 还原原 dynamic_stop_loss_percent，避免污染下一次调用
            self._entry_dynamic_stop_loss_percent = backup_dynamic

    def _calculate_entry_based_stop_loss(
        self,
        current_price: float,
        dynamic_atr_percent: Optional[float] = None,
    ) -> float:
        """
        基于建仓价的智能止损计算 (做多)

        业务逻辑:
        - 亏损/首次建仓(当前价 <= 建仓价): 止损 = 建仓价 × (1 - 止损百分比)
            注 (梦 2026-08-31-profit-long-impl / OC-NEW-3): 当显式传入
            dynamic_atr_percent 时,使用 max(默认止损比率, clamp(atr, 0.003, 0.05))
            作为停损距离,以缓解 4 笔 long 硬止损被 ±5min wick 反复刷掉的问题.
            下限 0.003 (0.30%) 防止 ATR 极低时止损过近;上限 0.05 (5%) 防止意外
            远离市价导致开仓即被止损. 若调用方未传 dynamic_atr_percent,
            则行为完全保持原样 (向后兼容,e2eb35f P1-ATR-SL 暴露位+OC-NEW-3 落地).
        - 盈利且价差 >= 容错且浮盈 >= 收紧门槛:
            - 若最高价 > 建仓价: 止损 = max(建仓价×99.98%, 最高价×99.98%) 实现追踪止损
            - 否则: 止损 = 建仓价 × (1 - 0.02%) = 建仓价 × 99.98%
        - 盈利但价差未达门槛: 止损 = 建仓价 × 99.95% (视为未明显盈利)
        """
        entry_price = self._entry_price
        default_stop_percent = (
            self._entry_dynamic_stop_loss_percent
            if self._entry_dynamic_stop_loss_percent is not None
            else self.config.stop_loss.stop_loss_percent
        )

        # 梦 2026-08-31-profit-long-impl / OC-NEW-3: ATR-scaled fallback (long)
        # 仅当显式传入 dynamic_atr_percent 时生效. e2eb35f P1-ATR-SL 已暴露
        # 入参位, 本次配合 OC-NEW-3 在 long 路径真正生效:
        #   effective_stop_percent = max(default_stop_percent, clamp(atr, 0.003, 0.05))
        effective_stop_percent = default_stop_percent
        if dynamic_atr_percent is not None:
            try:
                atr_value = float(dynamic_atr_percent)
            except (TypeError, ValueError):
                atr_value = 0.0
            if atr_value > 0:
                clamped_atr = max(0.003, min(atr_value, 0.05))
                effective_stop_percent = max(default_stop_percent, clamped_atr)

        tolerance = self.config.stop_loss.price_vs_entry_tolerance_percent
        min_profit_to_tighten = self.config.stop_loss.min_profit_to_tighten_stop_percent

        # 计算当前价与建仓价的偏差
        price_vs_entry_percent = (
            (current_price - entry_price) / entry_price if entry_price > 0 else 0
        )
        tighten_threshold = max(tolerance, min_profit_to_tighten)

        if current_price <= entry_price:
            # 亏损/首次建仓: 止损 = 建仓价 × (1 - 止损百分比)
            # 梦 2026-08-31-profit-long-impl / OC-NEW-3: effective_stop_percent
            stop_price = entry_price * (1 - effective_stop_percent)
            return stop_price
        elif price_vs_entry_percent >= tighten_threshold:
            # 盈利且价差 >= 容错: 使用最高价追踪止损
            stop_percent = self.config.stop_loss.stop_loss_profit_percent
            base_stop = entry_price * (1 - stop_percent)
            stop_price = base_stop
            # 若最高价高于建仓价，基于最高价计算追踪止损
            if self._highest_price_since_entry > entry_price:
                max_profit_percent = (
                    self._highest_price_since_entry - entry_price
                ) / entry_price
                trail_stop = self._highest_price_since_entry * (1 - stop_percent)
                stop_price = max(stop_price, trail_stop)
                if max_profit_percent >= tighten_threshold:
                    lock_percent = min(
                        stop_percent,
                        max(tighten_threshold / 2, 0.0002),
                    )
                    profit_lock_stop = entry_price * (1 + lock_percent)
                    if profit_lock_stop < current_price:
                        stop_price = max(stop_price, profit_lock_stop)

            # 噪声过滤: 若计算所得止损价对应的"假定退出收益"低于 min_net_profit_to_close，
            # 视为虚假浮盈，退回基础止损（不更新追踪），让仓位继续吃到真实波动
            min_net = getattr(
                self.config.stop_loss, "min_net_profit_to_close_percent", 0.0
            )
            if min_net > 0 and entry_price > 0 and stop_price > entry_price:
                implied_profit = (stop_price - entry_price) / entry_price
                if implied_profit < min_net:
                    fallback_percent = (
                        self._entry_dynamic_stop_loss_percent
                        if self._entry_dynamic_stop_loss_percent is not None
                        else self.config.stop_loss.stop_loss_percent
                    )
                    return entry_price * (1 - fallback_percent)
            return stop_price
        else:
            # 盈利但价差 < 容错: 视为未明显盈利，使用亏损止损
            # 梦 2026-08-31-profit-long-impl / OC-NEW-3: effective_stop_percent
            stop_price = entry_price * (1 - effective_stop_percent)
            return stop_price

    def _calculate_current_price_based_stop_loss(self, current_price: float) -> float:
        """
        基于当前价的传统止损计算 (做多，兼容旧逻辑)
        """
        if current_price <= self._entry_price:
            stop_percent = self.config.stop_loss.stop_loss_percent
            stop_price = current_price * (1 - stop_percent)
            logger.debug(
                f"[止损计算-做多-传统] 亏损/新建仓: 当前价({current_price}) <= 入场价({self._entry_price}), "
                f"止损比例:{stop_percent * 100}%, 止损价:{stop_price}"
            )
            return stop_price
        else:
            profit_percent = (
                (current_price - self._entry_price) / self._entry_price
                if self._entry_price > 0
                else 0.0
            )
            min_profit_to_tighten = (
                self.config.stop_loss.min_profit_to_tighten_stop_percent
            )
            if profit_percent < min_profit_to_tighten:
                stop_percent = self.config.stop_loss.stop_loss_percent
                logger.debug(
                    f"[止损计算-做多-传统] 浮盈({profit_percent * 100:.4f}%) < "
                    f"收紧门槛({min_profit_to_tighten * 100}%)，"
                    f"使用基础止损比例:{stop_percent * 100}%"
                )
            else:
                stop_percent = self.config.stop_loss.stop_loss_profit_percent
            stop_price = current_price * (1 - stop_percent)
            logger.debug(
                f"[止损计算-做多-传统] 盈利状态: 当前价({current_price}) > 入场价({self._entry_price}), "
                f"止损比例:{stop_percent * 100}%, 止损价:{stop_price}"
            )
            return stop_price

    def calculate_short_stop_price(
        self, current_price: float, dynamic_atr_percent: Optional[float] = None
    ) -> float:
        """
        计算做空仓位的止损价 (做空仓位)

        做空止损逻辑:
        - 显式传入 dynamic_atr_percent 时（开仓时刻 ATR 止损, 与做多
          calculate_stop_price 的 ATR 路径对称, 2026-11-24 新增）:
          止损距离 = max(默认止损比例, clamp(ATR%, 0.3%, 5%)), 基于入场价。
          避免 0.5% 固定止损被 15m wick 瞬间扫掉 (11-24 11:03 抄底回放)。
        - 否则传统逻辑: 止损价 = 当前价格 × (1 + 止损比例)

        Args:
            current_price: 当前价格
            dynamic_atr_percent: 可选 ATR 百分比 (0~1)。仅开仓时刻传入；
                止损更新路径不传 (保持原当前价口径)。

        Returns:
            止损价 (做空) 或 0.0 (无效)
        """
        if self._position is None or self._entry_price == 0:
            return 0.0

        # 只处理做空仓位
        if self._position.side != "short":
            return 0.0

        # 开仓时刻 ATR 止损 (与做多 OC-NEW-3 对称: max(default, clamp(atr)))
        try:
            atr_value = (
                float(dynamic_atr_percent) if dynamic_atr_percent is not None else None
            )
        except (TypeError, ValueError):
            atr_value = None
        if atr_value is not None and atr_value > 0:
            clamped = max(0.003, min(atr_value, 0.05))
            effective_stop_percent = max(
                self.config.stop_loss.stop_loss_percent, clamped
            )
            stop_price = self._entry_price * (1 + effective_stop_percent)
            logger.debug(
                f"[止损计算-做空-ATR] 入场价:{self._entry_price:.2f}, "
                f"ATR止损比例:{effective_stop_percent * 100:.2f}%, "
                f"止损价:{stop_price:.2f}"
            )
            return stop_price

        # 做空赚钱时(价格下跌): 止损价 = 当前价格 × 100.5%
        if current_price >= self._entry_price:
            stop_percent = self.config.stop_loss.stop_loss_percent
            stop_price = current_price * (1 + stop_percent)
            logger.debug(
                f"[止损计算-做空] 盈利(价格下跌): 当前价({current_price}) >= 入场价({self._entry_price}), "
                f"止损比例:{stop_percent * 100}%, 止损价:{stop_price}"
            )
            return stop_price
        else:
            # 做空亏钱时(价格上涨): 使用亏损止损比例（与做多亏损一致）
            stop_percent = self.config.stop_loss.stop_loss_percent
            stop_price = current_price * (1 + stop_percent)
            logger.debug(
                f"[止损计算-做空] 亏损(价格上涨): 当前价({current_price}) < 入场价({self._entry_price}), "
                f"止损比例:{stop_percent * 100}%, 止损价:{stop_price}"
            )
            return stop_price

    def calculate_take_profit_price(self, current_price: float) -> float:
        """
        计算止盈价 (做多仓位)

        止盈逻辑:
        - 盈利达到目标时自动平仓

        Args:
            current_price: 当前价格

        Returns:
            止盈价 (做多)
        """
        if self._position is None or self._entry_price == 0:
            return 0.0

        # 只处理做多仓位
        if self._position.side != "long":
            return 0.0

        # 止盈价 = 入场价 × 1.06 (6% 止盈)
        take_profit_percent = self.config.stop_loss.take_profit_percent
        take_profit_price = self._entry_price * (1 + take_profit_percent)
        logger.debug(
            f"[止盈计算-做多] 入场价:{self._entry_price}, 止盈比例:{take_profit_percent * 100}%, 止盈价:{take_profit_price}"
        )
        return take_profit_price

    def calculate_short_take_profit_price(self, current_price: float) -> float:
        """计算做空仓位的止盈价 (做空仓位)"""

        if self._position is None or self._entry_price == 0:
            return 0.0

        if self._position.side != "short":
            return 0.0

        take_profit_percent = self.config.stop_loss.take_profit_percent
        take_profit_price = self._entry_price * (1 - take_profit_percent)
        logger.debug(
            f"[止盈计算-做空] 入场价:{self._entry_price}, 止盈比例:{take_profit_percent * 100}%, 止盈价:{take_profit_price}"
        )
        return take_profit_price

    def calculate_stop_price_unified(self, current_price: float) -> float:
        """统一的止损价计算入口（自动判断做多/做空）"""
        if self._position is None or self._entry_price == 0:
            return 0.0

        side = self._position.side
        if side == "long":
            return self.calculate_stop_price(current_price)
        elif side in ("short", "short_to_close"):
            return self.calculate_short_stop_price(current_price)
        else:
            logger.warning(f"[止损计算] 未知持仓方向: {side}")
            return 0.0

    def log_stop_loss_info(self, current_price: float, new_stop: float) -> None:
        """记录止损信息（支持做多和做空）"""
        if self._position is None:
            return

        side = self._position.side

        if side == "long":
            # 做多仓位的盈亏计算
            if current_price < self._entry_price:
                pnl = (current_price - self._entry_price) / self._entry_price * 100
                logger.info(
                    f"[止损监控-做多] 亏损持仓: 当前价={current_price}, 入场价={self._entry_price}, "
                    f"亏损={pnl:.2f}%, 止损价={new_stop}"
                )
            else:
                pnl = (current_price - self._entry_price) / self._entry_price * 100
                logger.info(
                    f"[止损监控-做多] 盈利持仓: 当前价={current_price}, 入场价={self._entry_price}, "
                    f"盈利={pnl:.2f}%, 止损价={new_stop}"
                )
        elif side == "short":
            # 做空仓位的盈亏计算 (与做多相反)
            if current_price > self._entry_price:
                pnl = (self._entry_price - current_price) / self._entry_price * 100
                logger.info(
                    f"[止损监控-做空] 亏损持仓: 当前价={current_price}, 入场价={self._entry_price}, "
                    f"亏损={pnl:.2f}%, 止损价={new_stop}"
                )
            else:
                pnl = (self._entry_price - current_price) / self._entry_price * 100
                logger.info(
                    f"[止损监控-做空] 盈利持仓: 当前价={current_price}, 入场价={self._entry_price}, "
                    f"盈利={pnl:.2f}%, 止损价={new_stop}"
                )

    def set_stop_order(
        self, stop_order_id: Optional[str], stop_price: float = 0.0
    ) -> None:
        """设置止损单ID（并持久化）"""
        self._stop_order_id = stop_order_id
        if stop_price > 0:
            self._last_stop_price = stop_price

        # 持久化更新（同时保存 last_stop_price）
        if self._position:
            self._persistence.save_position(
                symbol=self._position.symbol,
                side=self._position.side,
                amount=self._position.amount,
                entry_price=self._entry_price,
                stop_order_id=stop_order_id,
                last_stop_price=self._last_stop_price,
                take_profit_order_id=self._take_profit_order_id,
                last_take_profit_price=self._last_take_profit_price,
                highest_price_since_entry=self._highest_price_since_entry,
                lowest_price_since_entry=self._lowest_price_since_entry,
                initial_stop_price=self._initial_stop_price,
                origin=self._position_origin,
            )

        logger.debug(f"[止损单] 设置止损单ID: {stop_order_id}, 止损价: {stop_price}")

    def set_take_profit_order(
        self, take_profit_order_id: Optional[str], take_profit_price: float = 0.0
    ) -> None:
        """设置止盈单ID（并持久化）"""
        self._take_profit_order_id = take_profit_order_id
        if take_profit_price > 0:
            self._last_take_profit_price = take_profit_price

        # 持久化更新
        if self._position:
            self._persistence.save_position(
                symbol=self._position.symbol,
                side=self._position.side,
                amount=self._position.amount,
                entry_price=self._entry_price,
                stop_order_id=self._stop_order_id,
                last_stop_price=self._last_stop_price,
                take_profit_order_id=self._take_profit_order_id,
                last_take_profit_price=self._last_take_profit_price,
                highest_price_since_entry=self._highest_price_since_entry,
                lowest_price_since_entry=self._lowest_price_since_entry,
                initial_stop_price=self._initial_stop_price,
                origin=self._position_origin,
            )

        logger.debug(
            f"[止盈单] 设置止盈单ID: {take_profit_order_id}, 止盈价: {take_profit_price}"
        )

    def clear_protection_orders(self) -> None:
        """清理本地止损/止盈保护单状态。"""
        self._stop_order_id = None
        self._last_stop_price = 0.0
        self._take_profit_order_id = None
        self._last_take_profit_price = 0.0

        if self._position:
            self._persistence.save_position(
                symbol=self._position.symbol,
                side=self._position.side,
                amount=self._position.amount,
                entry_price=self._entry_price,
                stop_order_id=self._stop_order_id,
                last_stop_price=self._last_stop_price,
                take_profit_order_id=self._take_profit_order_id,
                last_take_profit_price=self._last_take_profit_price,
                highest_price_since_entry=self._highest_price_since_entry,
                lowest_price_since_entry=self._lowest_price_since_entry,
                initial_stop_price=self._initial_stop_price,
                origin=self._position_origin,
            )

        logger.debug("[保护单] 已清理本地止损/止盈状态")

    def needs_stop_order_recovery(self) -> bool:
        """检查是否需要恢复止损单（有持仓但无止损单ID）"""
        return self.has_position() and self._stop_order_id is None

    def get_stop_order_recovery_info(self) -> dict:
        """获取止损单恢复所需信息"""
        if not self.has_position():
            return {}
        return {
            "symbol": self._position.symbol if self._position else "",
            "side": self._position.side if self._position else "",
            "amount": self._position.amount if self._position else 0,
            "entry_price": self._entry_price,
            "stop_order_id": self._stop_order_id,
        }

    def record_realized_close(
        self,
        exit_price: float,
        pnl: float,
        reason: str,
        extra: str = "",
    ) -> None:
        """记录一笔平仓交易, PnL 为交易所账单真实值 (2026-12-03 P1 修复)。

        对账平仓路径 (仓位在交易所侧被保护单平掉) 专用; 与 clear_position
        的估算口径区分, reason 以 reconcile_bills 开头。任何异常不中断主流程。
        """
        if self._position is None:
            return
        try:
            self._persistence.record_trade(
                trade_type="close",
                symbol=self._position.symbol,
                side=self._position.side,
                amount=self._position.amount,
                price=exit_price,
                pnl=pnl,
                reason=f"{reason} {extra}".strip(),
            )
            logger.info(
                f"[真实PnL] 已落库: {self._position.symbol} {self._position.side} "
                f"exit={exit_price:.1f}, pnl={pnl:+.6f} USDT ({extra})"
            )
        except Exception as e:
            logger.warning(f"[真实PnL] 落库失败 (不影响主流程): {e}")

    def clear_position(self, record_close: bool = True) -> None:
        """清空持仓信息（并持久化）。

        Args:
            record_close: 是否按估算口径记录平仓台账。2026-12-22 AQ-012B:
                主动平仓成交确认成功后调用方已经 record_realized_close
                落库真实口径, 此时传 False 跳过估算记账, 避免双记与
                用入场价虚构成交价。默认 True 保持既有调用方行为不变。
        """
        logger.info(f"[清仓] 清空持仓信息，原止损单: {self._stop_order_id}")

        # 记录平仓交易
        if self._position and record_close:
            # 梦 2026-08-31-profit-long-impl / OC-NEW-4:
            # 显式估算本笔平仓 pnl 百分比并传入, 而不是用默认值 0.0.
            # 适用于 clear_position 的兜底清理(本地持仓与 API 失同步)场景.
            # 注意: 若已有 _persistence.record_trade 来自仓位消失审计的 pnl, 应优先使用;
            # 此处仅在 manual_close 的兜底路径上启动估算.
            # 梦 2026-09-09-okx-trading-loss-analysis / OC-NEW-4 修复:
            # 原公式 side_sign * abs(entry - last_stop) / entry 使 pnl 符号与实际结果无关
            # (空头止损亏损被记为正、多头利润锁定止损被记为负), 系统性污染
            # trade_history → ML 自适应反馈. 现改为按 last_stop 视为退出价的带符号
            # 估算 (口径与 position_close_audit.calculate_close_pnl_percent 一致):
            #   long:  (last_stop - entry) / entry
            #   short: (entry - last_stop) / entry
            try:
                if self._last_stop_price > 0 and self._entry_price > 0:
                    if self._position.side == "short":
                        estimated_pnl_percent = (
                            self._entry_price - self._last_stop_price
                        ) / self._entry_price
                    else:
                        estimated_pnl_percent = (
                            self._last_stop_price - self._entry_price
                        ) / self._entry_price
                    estimated_pnl_amount = (
                        estimated_pnl_percent
                        * self._entry_price
                        * self._position.amount
                    )
                else:
                    estimated_pnl_amount = 0.0
            except (ZeroDivisionError, AttributeError, TypeError):
                estimated_pnl_amount = 0.0

            self._persistence.record_trade(
                trade_type="close",
                symbol=self._position.symbol,
                side=self._position.side,
                amount=self._position.amount,
                price=self._entry_price,
                pnl=estimated_pnl_amount,
                reason="manual_close",
            )

        self._position = None
        self._entry_price = 0.0
        self._entry_time = None
        self.clear_protection_orders()
        self._highest_price_since_entry = 0.0
        self._lowest_price_since_entry = 0.0
        self._entry_dynamic_stop_loss_percent = None
        self._initial_stop_price = 0.0  # 平仓清零 (下一仓重新锁定)
        self._position_origin = ""  # 2026-11-26 P0-2: 来源随平仓清零

        # 持久化清空
        self._persistence.clear_position()

    def update_position(
        self,
        amount: float,
        entry_price: float,
        symbol: str,
        side: str = "long",
        origin: str = "ai",
    ) -> None:
        """
        更新持仓信息（开仓后调用，并持久化）

        Args:
            amount: 持仓数量
            entry_price: 入场价格
            symbol: 交易对
            side: 持仓方向 (long=做多, short=做空)
            origin: 开仓来源 (trend/oversold/climax/ai), 反手保护用
        """
        # 验证 side 参数
        if side not in ["long", "short"]:
            logger.warning(f"[持仓更新] 无效的持仓方向: {side}, 默认为做多")
            side = "long"

        # 重置价格追踪（新开仓时）
        self.reset_price_tracking()

        # 重置开仓动态止损锁定（防止上次残留；开仓成功后由外部 setter 重新写入）
        self._entry_dynamic_stop_loss_percent = None

        self._entry_price = entry_price
        self._entry_time = datetime.now().isoformat()
        # 2026-11-26 P0-2: 记录开仓来源 (反手保护/归因用)
        self._position_origin = str(origin or "ai")
        self._position = Position(
            symbol=symbol,
            side=side,
            amount=amount,
            entry_price=entry_price,
            origin=self._position_origin,
        )

        # 持久化保存
        self._persistence.save_position(
            symbol=symbol,
            side=side,
            amount=amount,
            entry_price=entry_price,
            stop_order_id=self._stop_order_id,
            last_stop_price=self._last_stop_price,
            take_profit_order_id=self._take_profit_order_id,
            last_take_profit_price=self._last_take_profit_price,
            highest_price_since_entry=self._highest_price_since_entry,
            lowest_price_since_entry=self._lowest_price_since_entry,
            initial_stop_price=self._initial_stop_price,
            origin=self._position_origin,
        )

        # 记录开仓交易
        self._persistence.record_trade(
            trade_type="open",
            symbol=symbol,
            side=side,
            amount=amount,
            price=entry_price,
            reason="signal_open",
        )

        logger.info(
            f"[持仓更新] 开仓成功: {symbol}, 方向:{side}, 数量:{amount}, 入场价:{entry_price}"
        )


def create_position_manager(
    config: Optional[Config] = None,
    data_dir: Optional[Path] = None,
) -> PositionManager:
    """创建仓位管理器实例"""
    return PositionManager(config, data_dir)
