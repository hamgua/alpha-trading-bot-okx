"""
自适应买入条件模块

功能：
- 支持多种买入模式（常规/超卖反弹/强势支撑/趋势确认）
- 根据市场环境动态调整条件
- 计算各模式的置信度
- 支持中和交易风格

作者：AI Trading System
日期：2026-02-04
"""

import logging
from typing import Dict, Any, Optional
from dataclasses import dataclass
from datetime import datetime

logger = logging.getLogger(__name__)


@dataclass
class BuyConditionResult:
    """买入条件判断结果"""

    can_buy: bool
    mode: str  # regular | oversold_rebound | strong_support | trend_confirmation
    confidence: float  # 0-1
    reason: str
    details: Dict[str, Any]
    timestamp: str


from alpha_trading_bot.config.thresholds import (
    RSI_BUY_REGULAR_MAX,
    RSI_BUY_OVERSOLD_MAX,
    RSI_BUY_SUPPORT_MAX,
    RSI_BUY_CONFIRM_MAX,
    BUY_REGULAR_TREND_STRENGTH_MIN,
    BUY_REGULAR_BB_POSITION_MAX,
    BUY_REGULAR_ADX_MIN,
    BUY_REGULAR_MOMENTUM_MIN,
    BUY_OVERSOLD_MOMENTUM_MIN,
    BUY_OVERSOLD_TREND_STRENGTH_MIN,
    BUY_OVERSOLD_BB_POSITION_MAX,
    BUY_OVERSOLD_POSITION_FACTOR,
    BUY_SUPPORT_PRICE_POSITION_MAX,
    BUY_SUPPORT_MOMENTUM_MIN,
    BUY_SUPPORT_POSITION_FACTOR,
    BUY_CONFIRMATION_CONSECUTIVE_UP,
    TREND_CONFIRM_FLIP_MIN_TREND_STRENGTH,
    BUY_CONFIRMATION_POSITION_FACTOR,
)


@dataclass
class BuyConditions:
    """买入条件配置"""

    # 常规模式参数
    regular_trend_strength_min: float = BUY_REGULAR_TREND_STRENGTH_MIN
    regular_rsi_max: float = RSI_BUY_REGULAR_MAX
    regular_bb_position_max: float = BUY_REGULAR_BB_POSITION_MAX
    regular_adx_min: float = BUY_REGULAR_ADX_MIN
    regular_momentum_min: float = BUY_REGULAR_MOMENTUM_MIN

    # 超卖反弹模式参数
    oversold_enabled: bool = True
    oversold_rsi_max: float = RSI_BUY_OVERSOLD_MAX
    oversold_momentum_min: float = BUY_OVERSOLD_MOMENTUM_MIN
    oversold_trend_strength_min: float = BUY_OVERSOLD_TREND_STRENGTH_MIN
    oversold_bb_position_max: float = BUY_OVERSOLD_BB_POSITION_MAX
    oversold_position_factor: float = BUY_OVERSOLD_POSITION_FACTOR

    # 强势支撑模式参数
    support_enabled: bool = True
    support_price_position_max: float = BUY_SUPPORT_PRICE_POSITION_MAX
    support_rsi_max: float = RSI_BUY_SUPPORT_MAX
    support_momentum_min: float = BUY_SUPPORT_MOMENTUM_MIN
    support_position_factor: float = BUY_SUPPORT_POSITION_FACTOR

    # 趋势确认模式参数
    confirmation_enabled: bool = True
    confirmation_consecutive_up: int = BUY_CONFIRMATION_CONSECUTIVE_UP
    confirmation_rsi_max: float = RSI_BUY_CONFIRM_MAX
    confirmation_position_factor: float = BUY_CONFIRMATION_POSITION_FACTOR
    # 2026-12-21 亏损归因: 无趋势环境门槛——趋势强度低于此值时
    # trend_confirmation 模式强制不通过 ("连续N根15m上涨"属噪声级信号)。
    confirmation_trend_strength_min: float = TREND_CONFIRM_FLIP_MIN_TREND_STRENGTH

    # 突破确认买入模式参数（新增）
    breakout_enabled: bool = True
    breakout_trend_strength_min: float = 0.18
    breakout_rsi_max: float = 65
    breakout_bb_position_min: float = 0.55
    breakout_position_factor: float = 0.7

    # 强势回调买入模式参数（新增）
    pullback_enabled: bool = True
    pullback_rsi_min: float = 40
    pullback_rsi_max: float = 58
    pullback_bb_position_max: float = 0.55
    pullback_position_factor: float = 0.8


class AdaptiveBuyCondition:
    """
    自适应买入条件判断

    支持四种买入模式：
    1. 常规模式：趋势向上 + RSI健康 + MACD正向
    2. 超卖反弹模式：RSI超卖 + 动量反转
    3. 强势支撑模式：价格低位 + RSI偏低
    4. 趋势确认模式：连续上涨 + 趋势明确

    中和风格设计：
    - 不过于激进：限制单次仓位
    - 不过于保守：识别明确的买入机会
    """

    def __init__(self, conditions: Optional[BuyConditions] = None):
        """
        初始化自适应买入条件模块

        Args:
            conditions: 买入条件配置，如果为None则使用默认配置
        """
        self.conditions = conditions or BuyConditions()
        self._validate_conditions()

        logger.info(
            f"[自适应买入条件] 初始化完成: "
            f"超卖反弹={self.conditions.oversold_enabled}, "
            f"强势支撑={self.conditions.support_enabled}, "
            f"趋势确认={self.conditions.confirmation_enabled}"
        )

    def should_buy(self, market_data: Dict[str, Any]) -> BuyConditionResult:
        """
        判断是否应该买入

        Args:
            market_data: 市场数据字典，包含：
                - price: 当前价格
                - recent_change_percent: 1小时涨跌幅
                - daily_change_percent: 24h涨跌幅
                - technical: 技术指标字典
                    - rsi: RSI值
                    - macd_hist: MACD柱状图
                    - bb_position: 布林带位置
                    - trend_direction: 趋势方向
                    - trend_strength: 趋势强度
                    - adx: ADX值
                - price_history: 历史价格列表
                - hourly_changes: 小时变化列表

        Returns:
            BuyConditionResult: 买入条件判断结果
        """
        technical = market_data.get("technical", {})
        recent_change = market_data.get("recent_change_percent", 0)
        trend_direction = technical.get("trend_direction", "sideways")
        trend_strength = technical.get("trend_strength", 0.3)
        rsi = technical.get("rsi", 50)
        macd_hist = technical.get("macd_hist", 0)
        bb_position = technical.get("bb_position", 0.5)
        # 从technical中获取adx
        adx = technical.get("adx", 20)
        # 确保数值类型正确，防止字符串比较错误
        # 使用更安全的转换方式
        try:
            ts = float(str(trend_strength))
            trend_strength = ts if -1 < ts < 2 else 0.3
        except (ValueError, TypeError):
            trend_strength = 0.3
        try:
            rs = float(str(rsi))
            rsi = rs if 0 < rs < 100 else 50
        except (ValueError, TypeError):
            rsi = 50
        try:
            macd_hist = float(str(macd_hist))
        except (ValueError, TypeError):
            macd_hist = 0
        try:
            bp = float(str(bb_position))
            bb_position = bp if 0 <= bp <= 1 else 0.5
        except (ValueError, TypeError):
            bb_position = 0.5
        try:
            adx = float(str(adx))
            adx = adx if adx > 0 else 20
        except (ValueError, TypeError):
            adx = 20
        try:
            recent_change = float(str(recent_change))
        except (ValueError, TypeError):
            recent_change = 0

        # 确保趋势方向是字符串
        if not isinstance(trend_direction, str):
            trend_direction = "sideways"

        results: Dict[str, Dict[str, Any]] = {}

        # 1. 常规模式检查
        regular_result = self._check_regular_mode(
            trend_direction,
            trend_strength,
            rsi,
            macd_hist,
            bb_position,
            adx,
            recent_change,
        )
        results["regular"] = regular_result

        # 2. 超卖反弹模式检查
        if self.conditions.oversold_enabled:
            oversold_result = self._check_oversold_rebound_mode(
                rsi, recent_change, trend_strength, trend_direction, bb_position
            )
            results["oversold_rebound"] = oversold_result

        # 3. 强势支撑模式检查
        if self.conditions.support_enabled:
            support_result = self._check_strong_support_mode(
                market_data, rsi, recent_change
            )
            results["strong_support"] = support_result

        # 4. 趋势确认模式检查
        if self.conditions.confirmation_enabled:
            confirmation_result = self._check_trend_confirmation_mode(market_data, rsi)
            results["trend_confirmation"] = confirmation_result

        # 5. 突破确认买入模式检查（新增）
        if self.conditions.breakout_enabled:
            breakout_result = self._check_breakout_confirmation_mode(
                market_data, rsi, trend_strength, trend_direction, bb_position
            )
            results["breakout_confirmation"] = breakout_result

        # 6. 强势回调买入模式检查（新增）
        if self.conditions.pullback_enabled:
            pullback_result = self._check_pullback_buy_mode(
                market_data, rsi, trend_strength, trend_direction, bb_position
            )
            results["pullback_buy"] = pullback_result

        # 选择最佳模式
        best_mode, best_result = self._select_best_mode(results)

        # 综合判断
        can_buy = best_result["passed"]
        final_confidence = best_result["confidence"]

        # 如果多个模式都通过，增加置信度
        passed_modes = sum(1 for r in results.values() if r["passed"])
        if passed_modes >= 2:
            final_confidence = min(final_confidence + 0.1, 0.92)

        result = BuyConditionResult(
            can_buy=can_buy,
            mode=best_mode,
            confidence=final_confidence,
            reason=best_result["reason"],
            details={
                "mode_results": results,
                "passed_modes": passed_modes,
                "confidence_bonus": passed_modes - 1 if passed_modes >= 2 else 0,
            },
            timestamp=datetime.now().isoformat(),
        )

        logger.info(
            f"[自适应买入条件] 结果: can_buy={can_buy}, mode={best_mode}, "
            f"confidence={final_confidence:.2%}, reason={best_result['reason']}"
        )

        return result

    def _check_regular_mode(
        self,
        trend_direction: str,
        trend_strength: float,
        rsi: float,
        macd_hist: float,
        bb_position: float,
        adx: float,
        recent_change: float,
    ) -> Dict[str, Any]:
        """
        检查常规买入模式

        条件：
        - 趋势不为down，且趋势强度足够
        - RSI在合理范围内
        - MACD柱状图为正
        - 布林带位置不太高
        """
        c = self.conditions

        # 检查各项条件
        checks = {
            "trend": trend_direction != "down"
            and trend_strength >= c.regular_trend_strength_min,
            "rsi": rsi < c.regular_rsi_max,
            "macd": macd_hist > 0,
            "bb": bb_position < c.regular_bb_position_max,
            "momentum": recent_change >= c.regular_momentum_min,
        }

        passed = sum(1 for v in checks.values() if v)
        pass_rate = passed / len(checks)

        # 基础置信度
        base_confidence = 0.55

        # 加分项
        if checks["trend"] and trend_strength > 0.35:
            base_confidence += 0.10
        if checks["rsi"] and rsi < 55:
            base_confidence += 0.08
        if checks["macd"]:
            base_confidence += 0.07
        if checks["bb"] and bb_position < 0.50:
            base_confidence += 0.05
        if checks["momentum"] and recent_change > 0.01:
            base_confidence += 0.08

        # 减分项
        if trend_direction == "down":
            base_confidence -= 0.20
        if rsi > 60:
            base_confidence -= 0.10
        if adx < 15:
            base_confidence -= 0.05

        final_confidence = max(min(base_confidence + pass_rate * 0.1, 0.90), 0.40)

        return {
            "passed": passed >= 4,
            "confidence": final_confidence,
            "checks": checks,
            "pass_rate": pass_rate,
            "reason": f"常规模式: {passed}/{len(checks)}条件通过",
        }

    def _check_oversold_rebound_mode(
        self,
        rsi: float,
        recent_change: float,
        trend_strength: float,
        trend_direction: str,
        bb_position: float,
    ) -> Dict[str, Any]:
        """
        检查超卖反弹模式

        条件：
        - RSI超卖（<30）
        - 有一定的动量反转迹象
        - 趋势不是特别强劲的下跌

        设计思路：
        - 超卖反弹是保守->激进的过渡
        - 允许试探性买入，但仓位减半
        """
        c = self.conditions

        # 趋势向下时的超卖反弹：严重超卖(RSI<25)允许抄底但大幅降仓
        if trend_direction == "down":
            # 极端超卖时允许逆势抄底（资深交易员的"接飞刀"策略）
            severe_oversold = rsi < 25
            if severe_oversold:
                base_confidence = 0.40
                if rsi < 20:
                    base_confidence += 0.08
                if bb_position < 0.25:
                    base_confidence += 0.05
                return {
                    "passed": True,
                    "confidence": base_confidence,
                    "checks": {
                        "rsi": rsi < c.oversold_rsi_max,
                        "momentum": recent_change > c.oversold_momentum_min,
                        "trend": trend_strength > c.oversold_trend_strength_min,
                        "bb": bb_position < c.oversold_bb_position_max,
                        "trend_direction": False,
                    },
                    "pass_rate": 0.6,
                    "position_factor": 0.3,
                    "reason": f"超卖反弹: 严重超卖RSI={rsi:.0f}，逆势抄底(降仓30%)",
                }
            return {
                "passed": False,
                "confidence": 0.35,
                "checks": {
                    "rsi": rsi < c.oversold_rsi_max,
                    "momentum": recent_change > c.oversold_momentum_min,
                    "trend": trend_strength > c.oversold_trend_strength_min,
                    "bb": bb_position < c.oversold_bb_position_max,
                    "trend_direction": False,
                },
                "pass_rate": 0.8,
                "position_factor": c.oversold_position_factor,
                "reason": f"超卖反弹: 趋势向下，禁止买入",
            }

        checks = {
            "rsi": rsi < c.oversold_rsi_max,
            "momentum": recent_change > c.oversold_momentum_min,
            "trend": trend_strength > c.oversold_trend_strength_min,
            "bb": bb_position < c.oversold_bb_position_max,
        }

        passed = sum(1 for v in checks.values() if v)
        pass_rate = passed / len(checks)

        # 基础置信度（超卖反弹模式）
        base_confidence = 0.58

        # 严重超卖加分
        if rsi < 25:
            base_confidence += 0.15
        elif rsi < 28:
            base_confidence += 0.10

        # 动量明显反弹加分
        if recent_change > 0.01:
            base_confidence += 0.12
        elif recent_change > 0.005:
            base_confidence += 0.07

        # 布林带低位加分
        if bb_position < 0.35:
            base_confidence += 0.08

        final_confidence = max(min(base_confidence + pass_rate * 0.05, 0.88), 0.45)

        return {
            "passed": passed >= 4,  # 提高门槛：需要全部4个条件通过
            "confidence": final_confidence,
            "checks": checks,
            "pass_rate": pass_rate,
            "position_factor": c.oversold_position_factor,
            "reason": f"超卖反弹: {passed}/{len(checks)}条件通过, 仓位系数={c.oversold_position_factor}",
        }

    def _check_strong_support_mode(
        self, market_data: Dict[str, Any], rsi: float, recent_change: float
    ) -> Dict[str, Any]:
        """
        检查强势支撑模式

        条件：
        - 价格处于近期低位
        - RSI偏低
        - 有一定的支撑迹象

        设计思路：
        - 激进模式，认为是强势支撑位
        - 可以加大仓位
        """
        c = self.conditions

        technical = market_data.get("technical", {})
        bb_position = technical.get("bb_position", 0.5)
        price_position = technical.get("price_position", 0.5)
        trend_direction = technical.get("trend_direction", "sideways")

        # 类型转换，防止字符串比较错误
        try:
            bb_position = float(bb_position) if bb_position is not None else 0.5
        except (ValueError, TypeError):
            bb_position = 0.5
        try:
            price_position = (
                float(price_position) if price_position is not None else 0.5
            )
        except (ValueError, TypeError):
            price_position = 0.5

        # 趋势向下时的强势支撑：极低位(RSI<25+price_position<0.2)允许抄底但降仓
        if trend_direction == "down":
            extreme_oversold = rsi < 25 and price_position < 0.20
            if extreme_oversold:
                base_confidence = 0.40
                if rsi < 20:
                    base_confidence += 0.08
                return {
                    "passed": True,
                    "confidence": base_confidence,
                    "checks": {
                        "price_position": price_position < c.support_price_position_max,
                        "rsi": rsi < c.support_rsi_max,
                        "momentum": recent_change > c.support_momentum_min,
                        "trend_direction": False,
                    },
                    "pass_rate": 0.5,
                    "position_factor": 0.25,
                    "price_position": price_position,
                    "reason": f"强势支撑: 极端超卖RSI={rsi:.0f}+极低位，逆势抄底(降仓25%)",
                }
            logger.debug(f"[强势支撑] 趋势向下({trend_direction})，禁止触发买入")
            return {
                "passed": False,
                "confidence": 0.35,
                "checks": {
                    "price_position": price_position < c.support_price_position_max,
                    "rsi": rsi < c.support_rsi_max,
                    "momentum": recent_change > c.support_momentum_min,
                    "trend_direction": False,
                },
                "pass_rate": 0.75,
                "position_factor": c.support_position_factor,
                "price_position": price_position,
                "reason": f"强势支撑: 趋势向下，禁止买入",
            }

        checks = {
            "price_position": price_position < c.support_price_position_max,
            "rsi": rsi < c.support_rsi_max,
            "momentum": recent_change > c.support_momentum_min,
        }

        passed = sum(1 for v in checks.values() if v)
        pass_rate = passed / len(checks)

        # 基础置信度（强势支撑模式）
        base_confidence = 0.60

        # 极低位置加分
        if price_position < 0.15:
            base_confidence += 0.15
        elif price_position < 0.20:
            base_confidence += 0.10

        # RSI严重偏低加分
        if rsi < 30:
            base_confidence += 0.12
        elif rsi < 32:
            base_confidence += 0.08

        # 动量支持
        if recent_change > 0.005:
            base_confidence += 0.08

        final_confidence = max(min(base_confidence + pass_rate * 0.08, 0.92), 0.50)

        return {
            "passed": passed >= 2,
            "confidence": final_confidence,
            "checks": checks,
            "pass_rate": pass_rate,
            "position_factor": c.support_position_factor,
            "price_position": price_position,
            "reason": f"强势支撑: {passed}/{len(checks)}条件通过, 仓位系数={c.support_position_factor}",
        }

    def _check_trend_confirmation_mode(
        self, market_data: Dict[str, Any], rsi: float
    ) -> Dict[str, Any]:
        """
        检查趋势确认模式

        条件：
        - 连续N个周期上涨
        - RSI在健康范围内
        - 趋势明确向上

        设计思路：
        - 最激进的模式，趋势确认后追涨
        - 加大仓位
        """
        c = self.conditions

        technical = market_data.get("technical", {})
        trend_direction = technical.get("trend_direction", "sideways")
        trend_strength = technical.get("trend_strength", 0.3)
        hourly_changes = market_data.get("hourly_changes", [])

        # 类型转换，防止字符串比较错误
        try:
            trend_strength = float(str(trend_strength)) if trend_strength else 0.3
        except (ValueError, TypeError):
            trend_strength = 0.3
        if not isinstance(trend_direction, str):
            trend_direction = "sideways"
        # 确保hourly_changes是数值列表
        try:
            hourly_changes = [float(str(x)) for x in hourly_changes if x is not None]
        except (ValueError, TypeError):
            hourly_changes = []

        # 检查连续上涨周期数
        consecutive_up = 0
        for change in hourly_changes[: c.confirmation_consecutive_up]:
            if change > 0:
                consecutive_up += 1
            else:
                break

        checks = {
            "consecutive_up": consecutive_up >= c.confirmation_consecutive_up,
            "rsi": rsi < c.confirmation_rsi_max,
            "trend_up": trend_direction == "up",
        }

        passed = sum(1 for v in checks.values() if v)
        pass_rate = passed / len(checks)

        # 基础置信度（趋势确认模式）
        base_confidence = 0.62

        # 连续上涨越多越加分
        if consecutive_up >= 5:
            base_confidence += 0.15
        elif consecutive_up >= 4:
            base_confidence += 0.10

        # 趋势强度加分
        if trend_strength > 0.4:
            base_confidence += 0.10
        elif trend_strength > 0.3:
            base_confidence += 0.05

        # RSI健康加分
        if rsi < 50:
            base_confidence += 0.08

        # 减分项
        if rsi > 52:
            base_confidence -= 0.10

        mode_passed = passed >= 2 and consecutive_up >= 2

        # 2026-12-21 亏损归因修复: 无趋势环境门槛。趋势强度 < 门槛时
        # (如事故案例 0.08), "连续N攨15m上涨"只是噪声, 强制不通过,
        # 把 HOLD→BUY 翻转的裁决权交回 AI 与其余模式。
        trend_env_ok = trend_strength >= c.confirmation_trend_strength_min
        mode_passed = mode_passed and trend_env_ok

        final_confidence = max(min(base_confidence + pass_rate * 0.05, 0.95), 0.52)
        # 2026-12-04: 未通过检查时置信度打折——12-01/02 回放显示 trend_confirmation
        # 在 281 次评估中被选中 130 次, 失败原因集中在"连续0/1上涨"; 其未通过
        # 置信度 (base 0.62 + 加分项 ≈ 71.67%) 仍为全场最高, 持续霸占
        # _select_best_mode, 掩盖震荡/阴跌市更贴合的 pullback_buy/breakout 模式。
        # 该置信度仅被模式排序与审计日志消费 (integrator 翻转路径只使用
        # can_buy=True 的结果), 打折对开仓路径零回归。
        if not mode_passed:
            final_confidence *= 0.7

        return {
            "passed": mode_passed,
            "confidence": final_confidence,
            "checks": checks,
            "pass_rate": pass_rate,
            "consecutive_up": consecutive_up,
            "position_factor": c.confirmation_position_factor,
            "reason": (
                f"趋势确认: 连续{consecutive_up}上涨, "
                f"{passed}/{len(checks)}条件通过, "
                f"仓位系数={c.confirmation_position_factor}"
                + (
                    ""
                    if trend_env_ok
                    else f"; 趋势强度{trend_strength:.2f}<"
                    f"{c.confirmation_trend_strength_min:.2f}无趋势环境禁止翻转"
                )
            ),
        }

    def _check_breakout_confirmation_mode(
        self,
        market_data: Dict[str, Any],
        rsi: float,
        trend_strength: float,
        trend_direction: str,
        bb_position: float,
    ) -> Dict[str, Any]:
        """
        检查突破确认买入模式

        条件:
        - 趋势向上且强度足够
        - RSI在合理区间（不超买但有一定动量）
        - 布林带位置突破中轨
        - 价格突破近期高点

        设计思路:
        - 资深交易员最看重的入场方式之一
        - 突破后回踩确认是高胜率交易
        - 仓位保守，因为突破可能失败
        """
        c = self.conditions

        technical = market_data.get("technical", {})
        price_position = technical.get("price_position", 0.5)
        recent_change = market_data.get("recent_change_percent", 0)
        hourly_changes = market_data.get("hourly_changes", [])

        try:
            price_position = (
                float(price_position) if price_position is not None else 0.5
            )
        except (ValueError, TypeError):
            price_position = 0.5
        try:
            recent_change = float(str(recent_change))
        except (ValueError, TypeError):
            recent_change = 0
        try:
            hourly_changes = [float(str(x)) for x in hourly_changes if x is not None]
        except (ValueError, TypeError):
            hourly_changes = []

        # 下跌趋势禁止突破买入
        if trend_direction == "down":
            return {
                "passed": False,
                "confidence": 0.35,
                "checks": {
                    "trend_up": False,
                    "rsi": rsi < c.breakout_rsi_max,
                    "bb_breakout": bb_position > c.breakout_bb_position_min,
                    "momentum": recent_change > 0.005,
                },
                "pass_rate": 0.25,
                "position_factor": c.breakout_position_factor,
                "reason": "突破确认: 趋势向下，禁止买入",
            }

        checks = {
            "trend_up": trend_direction == "up"
            and trend_strength >= c.breakout_trend_strength_min,
            "rsi": rsi < c.breakout_rsi_max,
            "bb_breakout": bb_position > c.breakout_bb_position_min,
            "momentum": recent_change > 0.005,
        }

        passed = sum(1 for v in checks.values() if v)
        pass_rate = passed / len(checks)

        base_confidence = 0.60

        # 强趋势突破加分
        if trend_strength > 0.35:
            base_confidence += 0.12
        elif trend_strength > 0.25:
            base_confidence += 0.08

        # RSI在健康区间加分（50-60最佳，有动量但不超买）
        if 50 <= rsi <= 60:
            base_confidence += 0.10
        elif rsi < 50:
            base_confidence += 0.05

        # 价格位置较高但趋势强劲
        if price_position > 0.6 and trend_strength > 0.25:
            base_confidence += 0.05

        # 连续上涨确认突破
        consecutive_up = 0
        for change in hourly_changes[:3]:
            if change > 0:
                consecutive_up += 1
            else:
                break
        if consecutive_up >= 3:
            base_confidence += 0.08

        final_confidence = max(min(base_confidence + pass_rate * 0.05, 0.88), 0.45)

        return {
            "passed": passed >= 3,
            "confidence": final_confidence,
            "checks": checks,
            "pass_rate": pass_rate,
            "position_factor": c.breakout_position_factor,
            "reason": f"突破确认: {passed}/{len(checks)}条件通过, 仓位系数={c.breakout_position_factor}",
        }

    def _check_pullback_buy_mode(
        self,
        market_data: Dict[str, Any],
        rsi: float,
        trend_strength: float,
        trend_direction: str,
        bb_position: float,
    ) -> Dict[str, Any]:
        """
        检查强势回调买入模式

        条件:
        - 趋势向上（核心前提）
        - RSI从高位回调到45-58区间（回调但未破坏趋势）
        - 布林带位置在中轨附近或略低
        - 价格回调但趋势结构未破坏

        设计思路:
        - 资深交易员最爱的入场方式——趋势中的回调
        - 回调买入比追涨买入风险更低
        - 仓位较大，因为趋势已经确认
        """
        c = self.conditions

        technical = market_data.get("technical", {})
        price_position = technical.get("price_position", 0.5)
        recent_change = market_data.get("recent_change_percent", 0)
        hourly_changes = market_data.get("hourly_changes", [])

        try:
            price_position = (
                float(price_position) if price_position is not None else 0.5
            )
        except (ValueError, TypeError):
            price_position = 0.5
        try:
            recent_change = float(str(recent_change))
        except (ValueError, TypeError):
            recent_change = 0

        # 震荡市中弱趋势+超卖也允许回调买入
        if trend_direction != "up":
            if trend_direction == "sideways" and trend_strength < 0.08:
                # 震荡+超卖(RSI<30)允许低仓位买入
                if rsi < 30 and bb_position < 0.30:
                    return {
                        "passed": True,
                        "confidence": 0.42,
                        "checks": {
                            "trend_up": False,
                            "rsi_pullback": True,
                            "bb_position": True,
                            "structure_intact": True,
                        },
                        "pass_rate": 0.5,
                        "position_factor": 0.25,
                        "reason": f"回调买入: 震荡超卖RSI={rsi:.0f}，低仓位试探",
                    }
                reason = "回调买入: 弱震荡市不适用(需明确上涨趋势)"
            else:
                reason = "回调买入: 非上涨趋势，不适用"
            return {
                "passed": False,
                "confidence": 0.35,
                "checks": {
                    "trend_up": False,
                    "rsi_pullback": c.pullback_rsi_min <= rsi <= c.pullback_rsi_max,
                    "bb_position": bb_position < c.pullback_bb_position_max,
                    "structure_intact": True,
                },
                "pass_rate": 0.25,
                "position_factor": c.pullback_position_factor,
                "reason": reason,
            }

        # 检查RSI是否在回调区间（从高位回落但仍偏强）
        rsi_in_pullback = c.pullback_rsi_min <= rsi <= c.pullback_rsi_max

        # 检查价格是否回调（近期有小幅下跌或震荡）
        is_pulling_back = recent_change < 0.005  # 涨幅不大，可能在回调

        # 检查趋势结构是否完好（价格位置不在极低位置，说明是回调而非反转）
        structure_intact = price_position > 0.25

        checks = {
            "trend_up": trend_direction == "up" and trend_strength >= 0.15,
            "rsi_pullback": rsi_in_pullback,
            "bb_position": bb_position < c.pullback_bb_position_max,
            "structure_intact": structure_intact,
        }

        passed = sum(1 for v in checks.values() if v)
        pass_rate = passed / len(checks)

        base_confidence = 0.65

        # 强趋势回调加分（趋势越强，回调买入越安全）
        if trend_strength > 0.35:
            base_confidence += 0.12
        elif trend_strength > 0.25:
            base_confidence += 0.08

        # RSI在最佳回调区间
        if 45 <= rsi <= 52:
            base_confidence += 0.10

        # 价格位置中等偏上（说明是强势回调）
        if 0.35 <= price_position <= 0.65:
            base_confidence += 0.05

        # 有回调迹象但趋势未破坏
        if is_pulling_back and structure_intact:
            base_confidence += 0.05

        final_confidence = max(min(base_confidence + pass_rate * 0.08, 0.92), 0.50)

        # RSI必须在回调区间内才允许通过（核心条件）
        passed_with_rsi = passed >= 3 and checks["rsi_pullback"]

        return {
            "passed": passed_with_rsi,
            "confidence": final_confidence,
            "checks": checks,
            "pass_rate": pass_rate,
            "position_factor": c.pullback_position_factor,
            "reason": f"回调买入: {passed}/{len(checks)}条件通过, 仓位系数={c.pullback_position_factor}",
        }

    def _select_best_mode(self, results: Dict[str, Dict[str, Any]]) -> tuple:
        """
        选择最佳买入模式

        策略：
        1. 优先选择通过检查的模式
        2. 如果多个模式都通过，选择置信度最高的
        3. 如果都没有通过，选择置信度最高的hold模式
        """
        passed_modes = {k: v for k, v in results.items() if v["passed"]}

        if passed_modes:
            # 有通过的模式，选择置信度最高的
            best_mode = max(
                passed_modes.keys(), key=lambda k: passed_modes[k]["confidence"]
            )
            return best_mode, passed_modes[best_mode]
        else:
            # 没有通过的模式，选择置信度最高的hold
            best_mode = max(results.keys(), key=lambda k: results[k]["confidence"])
            return best_mode, results[best_mode]

    def _validate_conditions(self) -> None:
        """验证条件配置的合理性"""
        c = self.conditions

        # 验证RSI阈值
        if c.regular_rsi_max <= c.oversold_rsi_max:
            logger.warning(
                f"[自适应买入条件] 警告: regular_rsi_max({c.regular_rsi_max}) <= "
                f"oversold_rsi_max({c.oversold_rsi_max})，可能影响模式判断"
            )

        # 验证仓位系数
        for name, factor in [
            ("oversold", c.oversold_position_factor),
            ("support", c.support_position_factor),
            ("confirmation", c.confirmation_position_factor),
        ]:
            if factor > 1.0:
                logger.warning(
                    f"[自适应买入条件] 警告: {name}_position_factor({factor}) > 1.0，仓位可能超过100%"
                )
            elif factor <= 0:
                logger.warning(
                    f"[自适应买入条件] 警告: {name}_position_factor({factor}) <= 0，将无法建仓"
                )

    def get_position_factor(self, mode: str) -> float:
        """
        获取指定模式的仓位系数

        Args:
            mode: 模式名称

        Returns:
            float: 仓位系数（0-1）
        """
        c = self.conditions

        if mode == "oversold_rebound":
            return c.oversold_position_factor
        elif mode == "strong_support":
            return c.support_position_factor
        elif mode == "trend_confirmation":
            return c.confirmation_position_factor
        else:
            return 1.0  # 常规模式使用满仓
