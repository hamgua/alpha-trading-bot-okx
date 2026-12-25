"""
AI信号优化集成器

集成所有信号优化模块，提供统一的接口：
1. AdaptiveBuyCondition - 自适应买入条件
2. SignalOptimizer - 信号优化器
3. HighPriceBuyOptimizer - 高位买入优化器
4. BTCPriceLevelDetector - BTC价格水平检测
5. SustainedDeclineDetector - 持续下跌检测

使用方式：
from alpha_trading_bot.ai.integrator import AISignalIntegrator

integrator = AISignalIntegrator()
result = integrator.process(market_data)
"""

import json
import logging
import traceback
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from dataclasses import dataclass

from alpha_trading_bot.config.thresholds import (
    ADAPTIVE_BUY_HOLD_FLIP_MAX_HOLD_CONFIDENCE,
    ADAPTIVE_BUY_STRONG_MODE_MAX_HOLD_CONFIDENCE,
    ADAPTIVE_BUY_RELIEF_ENABLED,
    ADAPTIVE_BUY_RELIEF_MIN_BUY_CONFIDENCE,
    ADAPTIVE_BUY_RELIEF_MAX_HOLD_CONFIDENCE,
    EXTREME_OVERSOLD_RSI_MAX,
    ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED,
    ADAPTIVE_FLIP_MAX_DAILY_DECLINE,
    STANDARD_NATIVE_BUY_TREND_GATE_ENABLED,
    STANDARD_OPEN_ATR_GATE_ENABLED,
    MAX_TRADE_ATR_PERCENT,
    SIGNAL_DISCOUNT_FLOOR,
    TECHNICAL_FLIP_CONFIDENCE_CAP,
    SHADOW_TREND_DECAY_LOG,
    SHADOW_CAND_A_MIN_CHANGE_PCT,
    SHADOW_OPEN_GATE_CONFIDENCE,
)

from .adaptive_buy_condition import (
    AdaptiveBuyCondition,
    BuyConditions,
    BuyConditionResult,
)
from .signal_optimizer import SignalOptimizer, OptimizerConfig, OptimizedSignal
from .high_price_buy_optimizer import HighPriceBuyOptimizer, HighPriceBuyConfig
from .btc_price_detector import BTCPriceLevelDetector, BTCPriceLevelConfig
from .sustained_decline_detector import (
    SustainedDeclineDetector,
    SustainedDeclineConfig,
    DeclineDetectionResult,
)
from .integrator_config import IntegrationConfig, SignalThresholdsConfig
from .market_structure import MarketStructureAnalyzer, MarketStructureResult
from .risk_reward_calculator import RiskRewardCalculator, RiskRewardResult

logger = logging.getLogger(__name__)


@dataclass
class IntegratedSignalResult:
    """集成后的信号结果"""

    original_signal: str
    original_confidence: float

    # 各阶段结果
    buy_condition_result: Optional[BuyConditionResult] = None
    optimized_signal: Optional[OptimizedSignal] = None
    high_price_result: Optional[Dict] = None
    btc_level_result: Optional[Dict] = None
    sustained_decline_result: Optional[DeclineDetectionResult] = None
    market_structure_result: Optional[MarketStructureResult] = None  # 新增
    risk_reward_result: Optional[RiskRewardResult] = None  # 新增

    # 最终结果
    final_signal: str = "HOLD"
    final_confidence: float = 0.50

    # 元数据
    price_level: str = "mid"
    is_high_risk: bool = False
    is_low_opportunity: bool = False
    is_sustained_decline: bool = False
    adjustments_made: list = None


class AISignalIntegrator:
    """
    AI信号优化集成器

    信号处理流程：
    1. SustainedDeclineDetector → 检测持续下跌趋势（新增，最先执行）
    2. AdaptiveBuyCondition → 判断是否应该买入
    3. SignalOptimizer → 优化信号和置信度
    4. BTCPriceLevelDetector → 价格水平检测
    5. HighPriceBuyOptimizer → 高位信号过滤

    最终输出优化后的信号
    """

    _thresholds: SignalThresholdsConfig = SignalThresholdsConfig()

    def _t(self) -> SignalThresholdsConfig:
        """获取阈值配置"""
        return self._thresholds

    def __init__(
        self,
        config: Optional[IntegrationConfig] = None,
        thresholds: Optional[SignalThresholdsConfig] = None,
    ):
        self.config = config or IntegrationConfig()
        if thresholds is not None:
            self._thresholds = thresholds
        self._init_modules()

        logger.info("[AI信号集成器] 初始化完成")
        logger.info(f"  - 自适应买入: {self.config.enable_adaptive_buy}")
        logger.info(f"  - 信号优化: {self.config.enable_signal_optimizer}")
        logger.info(f"  - 高位过滤: {self.config.enable_high_price_filter}")
        logger.info(f"  - BTC检测: {self.config.enable_btc_detector}")
        logger.info(
            f"  - 持续下跌检测: {self.config.enable_sustained_decline_detector}"
        )

    def _init_modules(self):
        """初始化各模块"""
        # AdaptiveBuyCondition
        if self.config.enable_adaptive_buy:
            adaptive_config = self.config.adaptive_buy_config or BuyConditions()
            self.adaptive_buy = AdaptiveBuyCondition(adaptive_config)
        else:
            self.adaptive_buy = None

        # SignalOptimizer
        if self.config.enable_signal_optimizer:
            optimizer_config = self.config.signal_optimizer_config or OptimizerConfig()
            self.signal_optimizer = SignalOptimizer(optimizer_config)
        else:
            self.signal_optimizer = None

        # HighPriceBuyOptimizer
        if self.config.enable_high_price_filter:
            high_config = self.config.high_price_config or HighPriceBuyConfig()
            self.high_price_optimizer = HighPriceBuyOptimizer(high_config)
        else:
            self.high_price_optimizer = None

        # BTCPriceLevelDetector
        if self.config.enable_btc_detector:
            if self.config.btc_detector_config:
                btc_config = self.config.btc_detector_config
            else:
                btc_config = BTCPriceLevelConfig(
                    high_threshold=self._thresholds.btc_high_threshold,
                    low_threshold=self._thresholds.btc_low_threshold,
                )
            self.btc_detector = BTCPriceLevelDetector(btc_config)
        else:
            self.btc_detector = None

        # SustainedDeclineDetector - 持续下跌检测
        if self.config.enable_sustained_decline_detector:
            decline_config = (
                self.config.sustained_decline_config or SustainedDeclineConfig()
            )
            self.sustained_decline_detector = SustainedDeclineDetector(decline_config)
        else:
            self.sustained_decline_detector = None

        # MarketStructureAnalyzer - 市场结构分析
        self.market_structure_analyzer = MarketStructureAnalyzer()

        # RiskRewardCalculator - 风险收益比计算器
        self.risk_reward_calculator = RiskRewardCalculator()

    def _trend_alignment_block(
        self,
        market_data: Dict[str, Any],
        structure_result: Optional[MarketStructureResult],
        action: str,
    ) -> Optional[str]:
        """AQ-012A / AQ-015 B4④: 趋势对齐门禁共享判据。

        拦截条件 (任一命中 → 返回拦截原因):
        1. 24h 涨跌 < -ADAPTIVE_FLIP_MAX_DAILY_DECLINE (默认 0.0 →
           任何负涨跌拦截; change_percent 缺失/为 0 视为未知, 不拦截)
        2. 市场结构方向为 short (与开多直接冲突)
        3. 市场结构方向因 HTF/24h 冲突被降级为 none (htf_note 非空)

        Args:
            market_data: 当前周期市场数据 (需含 change_percent 才启用子门禁 1)。
                数据同源 (AQ-012A 评审要求): 直接读 market_data["change_percent"],
                与 AI prompt 内嵌值 (prompt_builder change_24h_pct)、结构分析
                24h 一致性门槛、bot 逆势门禁读同一字段, 无判定分裂。
            structure_result: 本周期市场结构分析结果 (步骤 0.8), 可为 None
            action: 拦截动作措辞 (AQ-012A 为 "禁止技术翻转为 BUY ...",
                AQ-015 B4④ 为 "禁止 AI 原生 BUY 开多 ..."), 两路径判据
                完全一致, 仅措辞区分拦截对象。

        Returns:
            Optional[str]: 拦截原因; None 表示趋势对齐、允许开多。
            数据缺失/异常时 fail-open (返回 None 并告警), 与本集成器
            其余阶段的容错思路一致。
        """
        try:
            try:
                change_percent = float(market_data.get("change_percent", 0.0) or 0.0)
            except (TypeError, ValueError):
                change_percent = 0.0

            # 子门禁 1: 24h 逆势拦截 (参照 short_entry_max_daily_change 设计)
            if change_percent != 0 and change_percent < -abs(
                ADAPTIVE_FLIP_MAX_DAILY_DECLINE
            ):
                return (
                    f"24h 涨跌 {change_percent:+.2f}% 与开多方向冲突, "
                    f"{action}"
                )

            # 子门禁 2/3: 市场结构方向冲突 (结构分析已在步骤 0.8 完成)
            if structure_result is not None:
                direction = structure_result.suggested_direction
                note = getattr(structure_result, "htf_note", "") or ""
                if direction == "short":
                    return (
                        "市场结构建议做空方向, 与开多冲突, "
                        f"{action}"
                        + (f": {note}" if note else "")
                    )
                if direction == "none" and note:
                    return (
                        f"市场结构方向因冲突降级为 none ({note}), "
                        f"{action}"
                    )
            return None
        except Exception as e:
            logger.warning(f"[趋势对齐门禁] 检查异常, 放行: {e}")
            return None

    def _flip_trend_alignment_block(
        self,
        market_data: Dict[str, Any],
        structure_result: Optional[MarketStructureResult],
    ) -> Optional[str]:
        """AQ-012A: 技术翻转 (HOLD→BUY) 的趋势对齐门禁。

        2026-12-21 19:33 事故: 24h -3.24% 下跌日, trend_confirmation 以
        2/3 条件通过 (失败项恰为 trend_up) 翻转出 BUY, 结构侧已降级方向
        为 none 仍全仓开多亏损。设计参照 short_entry_max_daily_change
        逆势门禁 (默认值 + 可调阈值 + 可关闭)。

        判据与措辞见 _trend_alignment_block (AQ-015 B4④ 与 AI 原生 BUY
        共用同一判据, 仅拦截动作措辞不同)。
        """
        return self._trend_alignment_block(
            market_data,
            structure_result,
            "禁止技术翻转为 BUY (趋势对齐门禁 AQ-012A)",
        )

    def _native_buy_trend_alignment_block(
        self,
        market_data: Dict[str, Any],
        structure_result: Optional[MarketStructureResult],
    ) -> Optional[str]:
        """AQ-015 B4④: AI 原生 BUY 的趋势对齐门禁 (AQ-012A 对称补全)。

        W6b 周期级实跑缺陷: 24h 单边下跌日 (结构 bearish 语境) AI 原生
        BUY 不经任何趋势/bearish 门禁直接开多; AQ-012A 只拦技术翻转。
        判据与 AQ-012A 完全一致 (见 _trend_alignment_block), 命中即
        由调用方降级 BUY→HOLD 并记录 adjustment。
        """
        return self._trend_alignment_block(
            market_data,
            structure_result,
            "禁止 AI 原生 BUY 开多 (趋势对齐门禁 AQ-015 B4④)",
        )

    def process(
        self,
        market_data: Dict[str, Any],
        original_signal: str = "HOLD",
        original_confidence: float = 0.50,
    ) -> IntegratedSignalResult:
        """
        处理信号

        Args:
            market_data: 市场数据
                {
                    "price": float,
                    "recent_change_percent": float,
                    "technical": {
                        "rsi": float,
                        "macd_hist": float,
                        "bb_position": float,
                        "trend_direction": str,
                        "trend_strength": float,
                        "adx": float,
                        "price_position": float,
                    },
                    "price_history": List[float],
                    "hourly_changes": List[float],
                    "cycle_start_price": float,  # 新增：周期开始价格
                }
            original_signal: 原始信号
            original_confidence: 原始置信度

        Returns:
            IntegratedSignalResult: 集成后的信号结果
        """
        result = IntegratedSignalResult(
            original_signal=original_signal,
            original_confidence=original_confidence,
            adjustments_made=[],
        )

        # 统一信号为大写，避免大小写不一致导致比较逻辑遗漏
        original_signal = original_signal.upper()

        # 置信度范围校验: 确保 confidence 在 0-1 范围内
        if original_confidence > 1:
            logger.warning(
                f"[信号集成] 置信度 {original_confidence} 超出 0-1 范围，自动归一化"
            )
            original_confidence = original_confidence / 100.0

        # ========== 诊断日志：记录每个阶段的置信度 ==========
        conf_history = [(0, "原始", original_confidence)]

        # AQ-017 A: 影子模式惩罚项采集 (纯日志, 零行为变化)。
        # 仅在 SHADOW_TREND_DECAY_LOG 启用时追加; 关闭时不产生任何
        # 采集开销路径之外的行为。元素: {"name": 惩罚项名, "deduction": 扣减值}
        shadow_penalties: List[Dict[str, Any]] = []

        # 2026-11 折扣下限追踪: 技术翻转 (HOLD→BUY) 后的基准置信度。
        # 后续 R/R 过滤 / 信号优化 / 高位过滤的累计折扣不得低于
        # SIGNAL_DISCOUNT_FLOOR 乘数 (防止门禁数学性不可达, 见 thresholds.py)。
        adaptive_flip_conf: Optional[float] = None

        # 2026-11-24 (P1-C): 技术翻转标记 (自适应买入 HOLD→BUY / 强下跌 HOLD→SHORT)。
        # 翻转产生的 BUY/SHORT 最终置信度封顶 TECHNICAL_FLIP_CONFIDENCE_CAP:
        # 规则加成 (如 high_price_buy_optimizer "+15% 严重超卖") 不应把技术
        # 翻转信号制造成高置信度。回放 11-24 13:43: AI HOLD 55% + 规则加成
        # → 61.8% 过放宽门禁 → 60685 抄底, 25 分钟 -0.42% (账户 -1.3%)。
        technically_flipped = False

        # 2026-11-24 (P0-3): 极端超卖标记 (RSI(1h) ≤ EXTREME_OVERSOLD_RSI_MAX)。
        # 提升到 process() 顶部: AdaptiveBuy 段 (翻转守卫豁免) 与 1.5 R/R 过滤段
        # 都需要引用, 且必须始终绑定 (adaptive_buy 未启用/异常时不可 NameError)。
        try:
            _extreme_rsi = float((market_data.get("technical") or {}).get("rsi"))
        except (TypeError, ValueError):
            _extreme_rsi = None
        extreme_oversold = (
            _extreme_rsi is not None and _extreme_rsi <= EXTREME_OVERSOLD_RSI_MAX
        )
        # 极端超卖 + oversold_rebound 模式命中 (翻转守卫豁免时置位,
        # R/R < 1.0 降级豁免复用同一标记)
        extreme_oversold_rebound = False

        # ===== 0. 持续下跌检测 (新增，最先执行) =====
        decline_result = None
        if (
            self.sustained_decline_detector
            and self.config.enable_sustained_decline_detector
        ):
            try:
                decline_result = self.sustained_decline_detector.detect(
                    market_data=market_data
                )
                result.sustained_decline_result = decline_result
                result.is_sustained_decline = decline_result.is_detected

                # 如果检测到持续下跌，根据结果调整信号
                if decline_result.is_detected:
                    # 2026-11 衰竭反转: severe 下跌 + 显著反弹 + RSI 超卖 →
                    # 底部窗口, BUY 惩罚已解除并反哺, 不再是风险警告
                    _cum_decline = decline_result.metrics.cumulative_decline_percent
                    if getattr(decline_result, "exhaustion_reversal", False):
                        _rebound = decline_result.metrics.max_rebound_percent
                        logger.info(
                            "[持续下跌检测] 🔄 衰竭反转: 累积跌幅%.2f%% + "
                            "反弹%.2f%% + RSI超卖 → 解除BUY惩罚并加成, 底部抄底窗口",
                            _cum_decline,
                            _rebound,
                        )
                    # 记录检测到的下跌级别
                    elif decline_result.decline_level == "severe":
                        logger.warning(
                            "[持续下跌检测] ⚠️ 检测到严重下跌趋势: "
                            "累积跌幅%.2f%% (严重级别)",
                            _cum_decline,
                        )
                    elif decline_result.decline_level == "moderate":
                        logger.warning(
                            "[持续下跌检测] ⚠️ 检测到中度下跌趋势: " "累积跌幅%.2f%%",
                            _cum_decline,
                        )
                    else:
                        logger.info(
                            "[持续下跌检测] ℹ️ 检测到轻度下跌趋势: " "累积跌幅%.2f%%",
                            _cum_decline,
                        )

                    # 根据下跌级别调整信号
                    if decline_result.should_block_buy:
                        # 严重下跌，完全阻断BUY信号
                        if original_signal == "BUY":
                            original_signal = "HOLD"
                            result.adjustments_made.append(
                                "持续下跌检测: 严重下跌趋势，完全阻断BUY信号"
                            )
                            logger.warning("[持续下跌检测] 🚫 完全阻断BUY信号")
                    else:
                        # 非完全阻断情况下，降低BUY置信度或增加SELL置信度
                        if original_signal == "BUY" and decline_result.buy_penalty > 0:
                            old_conf = original_confidence
                            original_confidence = max(
                                original_confidence - decline_result.buy_penalty,
                                self._t().confidence_floor,
                            )
                            # AQ-017 A: 影子采集——持续下跌 BUY 惩罚扣减值
                            if SHADOW_TREND_DECAY_LOG:
                                shadow_penalties.append(
                                    {
                                        "name": "持续下跌BUY惩罚",
                                        "deduction": round(
                                            old_conf - original_confidence, 6
                                        ),
                                    }
                                )
                            result.adjustments_made.append(
                                f"持续下跌检测: BUY信号置信度降低{decline_result.buy_penalty:.0%} "
                                f"({old_conf:.0%}→{original_confidence:.0%})"
                            )
                            conf_history.append(
                                (
                                    self._t().confidence_base,
                                    "下跌检测",
                                    original_confidence,
                                )
                            )

                        # 如果是SELL信号，增加置信度
                        if original_signal == "SELL" and decline_result.sell_boost > 0:
                            old_conf = original_confidence
                            original_confidence = min(
                                original_confidence + decline_result.sell_boost,
                                self._t().confidence_ceiling,
                            )
                            result.adjustments_made.append(
                                f"持续下跌检测: SELL信号置信度增加{decline_result.sell_boost:.0%} "
                                f"({old_conf:.0%}→{original_confidence:.0%})"
                            )
                            conf_history.append(
                                (
                                    self._t().confidence_base,
                                    "下跌检测",
                                    original_confidence,
                                )
                            )

            except Exception as e:
                logger.warning(
                    f"持续下跌检测处理失败: {e}, 位置: {traceback.format_exc(limit=3)}"
                )

        # ===== 0.5. SHORT信号专用处理 =====
        if original_signal.upper() == "SHORT":
            logger.info("[信号集成] 检测到 SHORT 信号（趋势下跌苗头），应用做空优化...")

            # 获取市场数据
            technical = market_data.get("technical", {})
            trend_direction = technical.get("trend_direction", "neutral")
            trend_strength = technical.get("trend_strength", 0)
            price_position = technical.get("price_position", 0.5)

            # SHORT 信号的风险检查
            # 1. 趋势检查：SHORT 信号需要趋势向下
            if trend_direction not in ["down", "neutral"]:
                logger.warning("[SHORT优化] 趋势向上时做空风险高，降低置信度")
                old_conf = original_confidence
                penalty = self._t().short_trend_up_penalty
                penalty_floor = self._t().short_trend_up_penalty_floor
                new_conf = old_conf * penalty
                # 防止折扣后被永久封印 (task-card R1 + change-summary §3.3)
                if new_conf < penalty_floor and old_conf >= penalty_floor:
                    new_conf = penalty_floor
                original_confidence = new_conf
                # AQ-017 A: 影子采集——SHORT 趋势非下跌惩罚
                if SHADOW_TREND_DECAY_LOG:
                    shadow_penalties.append(
                        {
                            "name": "SHORT趋势非下跌惩罚",
                            "deduction": round(old_conf - original_confidence, 6),
                        }
                    )
                result.adjustments_made.append(
                    f"SHORT优化: 趋势非下跌，置信度降低{int((1 - penalty) * 100)}% ({old_conf:.0%}→{original_confidence:.0%})"
                )

            # 2. 价格位置检查：价格太低时不建议做空（接近支撑位）
            if price_position < self._t().short_very_low_price_threshold:
                logger.warning(
                    f"[SHORT优化] 价格位置过低（<{int(self._t().short_very_low_price_threshold * 100)}%），做空风险高"
                )
                old_conf = original_confidence
                original_confidence *= self._t().short_very_low_price_penalty
                result.adjustments_made.append(
                    f"SHORT优化: 低价位做空风险高，置信度降低{int((1 - self._t().short_very_low_price_penalty) * 100)}% ({old_conf:.0%}→{original_confidence:.0%})"
                )
                # AQ-017 A: 影子采集——SHORT 低价位惩罚
                if SHADOW_TREND_DECAY_LOG:
                    shadow_penalties.append(
                        {
                            "name": "SHORT低价位惩罚",
                            "deduction": round(old_conf - original_confidence, 6),
                        }
                    )
            elif price_position < self._t().short_low_price_threshold:
                old_conf = original_confidence
                original_confidence *= self._t().short_low_price_penalty
                result.adjustments_made.append(
                    f"SHORT优化: 价格偏低（<{int(self._t().short_low_price_threshold * 100)}%），置信度降低{int((1 - self._t().short_low_price_penalty) * 100)}% ({old_conf:.0%}→{original_confidence:.0%})"
                )
                # AQ-017 A: 影子采集——SHORT 价格偏低惩罚
                if SHADOW_TREND_DECAY_LOG:
                    shadow_penalties.append(
                        {
                            "name": "SHORT价格偏低惩罚",
                            "deduction": round(old_conf - original_confidence, 6),
                        }
                    )

            # 3. 如果在持续下跌趋势中，SHORT 信号应该增强（这是顺势）
            if decline_result and decline_result.is_detected:
                old_conf = original_confidence
                original_confidence = min(
                    original_confidence * self._t().short_decline_boost,
                    self._t().short_decline_boost_ceiling,
                )
                result.adjustments_made.append(
                    f"SHORT优化: 持续下跌趋势中，置信度增加{int((self._t().short_decline_boost - 1) * 100)}% ({old_conf:.0%}→{original_confidence:.0%})"
                )

            conf_history.append(
                (self._t().confidence_base, "SHORT优化", original_confidence)
            )

            # ===== 0.6. 下跌趋势中 HOLD 转 SHORT =====
            # 只有在明确的下跌趋势中才转换 HOLD → SHORT
            # 条件：趋势强度 >= 0.30 + 显著跌幅 + 持续下跌确认 + RSI 确认
            if original_signal.upper() == "HOLD":
                technical = market_data.get("technical", {})
                trend_direction = technical.get("trend_direction", "neutral")
                trend_strength = technical.get("trend_strength", 0)
                price_position = technical.get("price_position", 0.5)

                # 获取短期跌幅（最近3根K线约15分钟）
                short_term_drop = market_data.get("short_term_drop_percent", 0)

                # RSI 条件：下跌趋势中 RSI 应该偏弱（<55）
                rsi = technical.get("rsi", 50)

                # 检查是否满足做空条件（严格条件）
                is_downtrend = trend_direction == "down"
                has_strong_strength = (
                    trend_strength >= self._t().strong_trend_strength
                )  # 必须有明显下跌趋势
                has_significant_drop = (
                    short_term_drop < self._t().short_term_drop
                )  # 短期跌幅 >= 1.5%
                not_too_low = (
                    price_position > self._t().price_position_too_low
                )  # 不在极低位（>30%）
                is_sustained_decline = decline_result and decline_result.is_detected
                rsi_confirms_down = rsi < self._t().strong_trend_rsi  # RSI 确认下跌

                # 严格条件：必须同时满足
                # 1. 明确下跌趋势（趋势强度 >= 0.30）
                # 2. 显著短期跌幅（>= 1.5%）或持续下跌确认
                # 3. 价格不在极低位（> 30%）
                # 4. RSI 确认下跌（< 55）
                should_convert = (
                    is_downtrend
                    and has_strong_strength
                    and (has_significant_drop or is_sustained_decline)
                    and not_too_low
                    and rsi_confirms_down
                )

                if should_convert:
                    logger.info(
                        f"[信号转换] HOLD→SHORT: 趋势向下(强度{trend_strength:.2f}), "
                        f"短期跌幅{short_term_drop:.2f}%, 价格位置{price_position * 100:.0f}%, "
                        f"RSI={rsi:.1f}, 持续下跌={is_sustained_decline}"
                    )
                    original_signal = "SHORT"
                    technically_flipped = True
                    # 设置置信度
                    if is_sustained_decline and has_significant_drop:
                        original_confidence = (
                            self._t().confidence_dual_confirm
                        )  # 双重确认
                    elif is_sustained_decline:
                        original_confidence = (
                            self._t().confidence_sustained
                        )  # 持续下跌确认
                    else:
                        original_confidence = self._t().confidence_general  # 一般情况
                    result.adjustments_made.append(f"信号转换: HOLD→SHORT (强下跌趋势)")
                    conf_history.append(
                        (
                            self._t().confidence_sustained,
                            "强下跌转换",
                            original_confidence,
                        )
                    )

            # ===== 下跌趋势中 HOLD 转 SHORT (价格位置检查) =====
            # 严格条件：趋势强度 >= 0.30 + RSI 确认
            if original_signal.upper() == "HOLD":
                technical = market_data.get("technical", {})
                trend_direction = technical.get("trend_direction", "neutral")
                trend_strength = technical.get("trend_strength", 0)
                price_position = technical.get("price_position", 0.5)
                rsi = technical.get("rsi", 50)

                is_downtrend = trend_direction == "down"
                has_strong_strength = trend_strength >= self._t().strong_trend_strength
                not_too_low = price_position > self._t().price_position_too_low
                is_sustained_decline = decline_result and decline_result.is_detected
                rsi_confirms_down = rsi < self._t().strong_trend_rsi

                should_convert = (
                    is_downtrend
                    and has_strong_strength
                    and is_sustained_decline
                    and not_too_low
                    and rsi_confirms_down
                )

                if should_convert:
                    logger.info(
                        f"[信号转换] HOLD→SHORT: 趋势向下(强度{trend_strength:.2f}), "
                        f"价格位置{price_position * 100:.0f}%, RSI={rsi:.1f}, 持续下跌={is_sustained_decline}"
                    )
                    original_signal = "SHORT"
                    technically_flipped = True
                    original_confidence = self._t().confidence_sustained
                    result.adjustments_made.append(f"信号转换: HOLD→SHORT (强下跌趋势)")
                    conf_history.append(
                        (
                            self._t().confidence_sustained,
                            "强下跌转换",
                            original_confidence,
                        )
                    )

        # ===== 0.8. 市场结构分析 (AQ-012A: 从原 1.5 提前) =====
        # 2026-12-21 19:33 亏损回放 (AQ-012A): 市场结构已识别 "long 建议与
        # 24h 趋势冲突" 并降级方向为 none / 仓位系数 0.00, 但结构分析
        # (原步骤 1.5) 在 AdaptiveBuy 翻转段 (步骤 1) 之后执行, 翻转决策
        # 看不到本周期结构方向, 仍逆势全仓开多。分析本身是 market_data
        # 的纯函数, 提前执行零行为变化; R/R 过滤仍在原位置消费
        # structure_result。
        structure_result: Optional[MarketStructureResult] = None
        try:
            price_history = market_data.get("price_history", [])
            current_price = market_data.get("price", 0)
            technical = market_data.get("technical", {})
            atr_percent = technical.get("atr_percent", 0)

            if price_history and current_price > 0:
                structure_result = self.market_structure_analyzer.analyze(
                    price_history=price_history,
                    current_price=current_price,
                    atr_percent=atr_percent,
                    # 2026-11-25: 24h/4h 一致性门槛 (防阴跌中逆势抄底);
                    # 0/缺失 → 门槛不启用 (零回归)
                    change_percent=float(market_data.get("change_percent", 0.0) or 0.0),
                )
                result.market_structure_result = structure_result

                # 将市场结构信息附加到 market_data 供决策引擎使用
                # （注意：必须操作原始 market_data 引用，确保外部可见）
                market_data["market_structure"] = structure_result.structure
                market_data["market_structure_htf"] = getattr(
                    structure_result, "htf_structure", "unknown"
                )
                market_data["market_structure_htf_note"] = getattr(
                    structure_result, "htf_note", ""
                )
                market_data["market_structure_direction"] = (
                    structure_result.suggested_direction
                )
                market_data["risk_reward_ratio"] = structure_result.risk_reward_ratio
                market_data["nearest_support"] = structure_result.nearest_support
                market_data["nearest_resistance"] = structure_result.nearest_resistance
                market_data["position_size_factor"] = (
                    structure_result.position_size_factor
                )
        except Exception as e:
            logger.warning(
                f"市场结构分析失败: {e}, 位置: {traceback.format_exc(limit=3)}"
            )

        # 1. AdaptiveBuyCondition
        # 1. AdaptiveBuyCondition
        if self.adaptive_buy and self.config.enable_adaptive_buy:
            try:
                buy_result = self.adaptive_buy.should_buy(market_data=market_data)
                result.buy_condition_result = buy_result

                # 2026-11-24 (P0-3): 极端超卖 + 抄底模式命中记录
                # (R/R < 1.0 降级豁免用; AI 直接 BUY 或技术翻转均受益)
                if extreme_oversold and buy_result.mode == "oversold_rebound":
                    extreme_oversold_rebound = True

                # 如果买入条件判断可以买入，提高置信度
                if buy_result.can_buy:
                    # dream 2026-09-16-loss-root-cause / R3: 翻转守卫。
                    # 原实现无条件把 HOLD/SELL 翻转为 BUY，导致 AI 明确 HOLD
                    # (56%) + 全策略 HOLD 时仍被技术规则翻转开仓并亏损
                    # (2026-09-13 05:17 案例)。修复:
                    # - SELL 永不翻转为 BUY (SELL 必须执行平仓, 翻转会导致反向开仓)
                    # - AI 明确 HOLD (置信度 >= 阈值) 时不翻转, 交由决策引擎
                    #   既有的高置信度策略覆盖路径 (HOLD_STRATEGY_BUY_MIN_CONFIDENCE=0.80) 裁决
                    # - 仅当 AI-HOLD 模糊 (<阈值) 时才允许技术规则翻转
                    # 2026-11 日志回放修复: 高可信技术模式 (oversold_rebound/
                    # pullback_buy) 上限放宽到 0.60——底部区 AI-HOLD 落在 55-65%
                    # 犹豫带时 (11-21 14:14 RSI=16 案例), 让技术规则说话;
                    # 其余模式保持 0.55 (零回归)。
                    allow_flip = True
                    flip_block_reason = ""
                    if original_signal == "SELL":
                        allow_flip = False
                        flip_block_reason = "AI SELL 信号, 禁止翻转为 BUY"
                    else:
                        max_hold_conf = ADAPTIVE_BUY_HOLD_FLIP_MAX_HOLD_CONFIDENCE
                        strong_mode_note = ""
                        if original_signal == "HOLD" and buy_result.mode in (
                            "oversold_rebound",
                            "pullback_buy",
                        ):
                            max_hold_conf = ADAPTIVE_BUY_STRONG_MODE_MAX_HOLD_CONFIDENCE
                            strong_mode_note = " (高可信模式放宽至 {:.0%})".format(
                                max_hold_conf
                            )
                        # 2026-11-24 回放 (P0-3): 极端超卖豁免——RSI(1h) <= 10 且
                        # oversold_rebound 通过时, 无视 AI HOLD 置信度允许翻转。
                        # 底部区 AI 中置信度 HOLD 多为犹豫带噪声, 技术条件已含
                        # RSI<=20 + 24h 低点区 (+ 执行层 1h 动量守卫/每日上限)。
                        if (
                            extreme_oversold
                            and original_signal == "HOLD"
                            and buy_result.mode == "oversold_rebound"
                        ):
                            allow_flip = True
                            flip_block_reason = ""
                            strong_mode_note = " (极端超卖 RSI<={:.0f} 豁免)".format(
                                EXTREME_OVERSOLD_RSI_MAX
                            )
                            result.adjustments_made.append(
                                f"极端超卖豁免: RSI(1h)={_extreme_rsi:.1f} ≤ "
                                f"{EXTREME_OVERSOLD_RSI_MAX:.0f}, AI HOLD "
                                f"{original_confidence:.0%} 不拦截 oversold_rebound"
                            )
                        elif (
                            original_signal == "HOLD"
                            and original_confidence >= max_hold_conf
                            and original_confidence
                            < ADAPTIVE_BUY_RELIEF_MAX_HOLD_CONFIDENCE
                            and ADAPTIVE_BUY_RELIEF_ENABLED
                            and buy_result.confidence
                            >= ADAPTIVE_BUY_RELIEF_MIN_BUY_CONFIDENCE
                        ):
                            # 2026-12-03 P1 修复 (犹豫带放宽, 默认关闭, 需人工
                            # 确认后开启 ADAPTIVE_BUY_RELIEF_ENABLED=true):
                            # AI 置信度标定系统性偏低 (qwen38 连续 48h 50-65%,
                            # 永远到不了 0.65 门禁) 时, 高置信度技术买入
                            # (≥75%) + AI 犹豫带 HOLD (非强 HOLD) 不再拦截。
                            allow_flip = True
                            flip_block_reason = ""
                            strong_mode_note = " (犹豫带放宽)"
                            result.adjustments_made.append(
                                f"犹豫带放宽: AI HOLD {original_confidence:.0%} "
                                f"< {ADAPTIVE_BUY_RELIEF_MAX_HOLD_CONFIDENCE:.0%} "
                                f"且技术买入 {buy_result.mode} 置信度 "
                                f"{buy_result.confidence:.0%} ≥ "
                                f"{ADAPTIVE_BUY_RELIEF_MIN_BUY_CONFIDENCE:.0%}"
                            )
                        elif (
                            original_signal == "HOLD"
                            and original_confidence >= max_hold_conf
                        ):
                            allow_flip = False
                            flip_block_reason = (
                                f"AI 明确 HOLD (置信度 {original_confidence:.0%} >= "
                                f"{max_hold_conf:.0%}), 技术买入条件不翻转信号"
                                f"{strong_mode_note}"
                            )

                    # 2026-12-21 19:33 亏损回放 (AQ-012A): 技术翻转趋势对齐
                    # 门禁——24h 下跌日 / 市场结构与开多冲突时禁止 HOLD→BUY
                    # 翻转。选 (a) 直接禁止而非 (b) 降低置信度封顶:
                    # 翻转封顶 0.65 与开仓门禁 0.65 相等、贴线必过, 封顶方案
                    # 已被本案例证明拦不住逆势翻转 (73.33% 翻转后经折扣仍
                    # 压线过门禁开多); 直接禁止把裁决权交回 AI 原信号与既有
                    # 门禁, 与翻转守卫的设计思路一致。门禁可配置关闭
                    # (ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED=false)。
                    # 极端超卖豁免: RSI(1h) ≤ EXTREME_OVERSOLD_RSI_MAX 且
                    # oversold_rebound 拄底通道保留翻转 (自带 1h 动量守卫/
                    # 每日上限/半仓兜底, 与上方极端超卖豁免同口径)。
                    if allow_flip and ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED:
                        trend_block_reason = self._flip_trend_alignment_block(
                            market_data, structure_result
                        )
                        if trend_block_reason and not (
                            extreme_oversold and buy_result.mode == "oversold_rebound"
                        ):
                            allow_flip = False
                            flip_block_reason = trend_block_reason

                    if allow_flip:
                        # 检查是否在持续下跌趋势中，如果是则谨慎对待
                        if (
                            decline_result
                            and decline_result.is_detected
                            and not decline_result.should_block_buy
                        ):
                            # 持续下跌趋势中，降低买入条件的置信度加成
                            adjusted_buy_conf = buy_result.confidence * (
                                1 - decline_result.buy_penalty
                            )
                            original_confidence = max(
                                original_confidence, adjusted_buy_conf
                            )
                            if adjusted_buy_conf < buy_result.confidence:
                                result.adjustments_made.append(
                                    f"自适应买入: {buy_result.mode}模式通过，但持续下跌趋势降低权重"
                                )
                        else:
                            original_confidence = max(
                                original_confidence, buy_result.confidence
                            )

                        # 2026-11-24 (P1-C): 仅记录"真实翻转" (HOLD/SELL→BUY);
                        # AI 原生 BUY 不标记 (不受翻转置信度封顶约束)
                        flipped_from = original_signal
                        original_signal = "BUY"
                        adaptive_flip_conf = original_confidence
                        if flipped_from != "BUY":
                            technically_flipped = True
                        result.adjustments_made.append(
                            f"自适应买入: {buy_result.mode}模式通过"
                        )
                    else:
                        logger.info(
                            f"[信号集成] 自适应买入条件通过但信号未翻转: {flip_block_reason}"
                        )
                        result.adjustments_made.append(
                            f"自适应买入被阻止翻转: {flip_block_reason}"
                        )

                result.price_level = buy_result.mode
                # 2026-11-24 (P1-C): 暴露自适应买入模式供执行层使用
                # (oversold_rebound 翻转开仓用半仓, 与超卖抄底通道同口径)
                market_data["adaptive_buy_mode"] = buy_result.mode
                conf_history.append((1, "AdaptiveBuy", original_confidence))

            except Exception as e:
                logger.warning(
                    f"AdaptiveBuyCondition处理失败: {e}, 位置: {traceback.format_exc(limit=3)}"
                )

        # ===== 1.15. 持仓语境判定 (AQ-015 风审 P2-1) =====
        # 步骤 1.2/1.3 门禁只约束 "新开仓", 不拦平仓/同向持有语义:
        # bot prompt 持仓语义下, 有持仓时方向性信号永不会新开仓
        # (空仓+BUY=平空 bot.py 平仓分支、多仓+SELL/SHORT=平多、
        # 同向=继续持有/更新止损), 若把平仓语义信号降级 HOLD 会错过
        # 保护性离场/止盈。持仓口径兼容两条管线: standard bot 写
        # market_data["position"] (持仓时非空 dict, 空仓时 {}),
        # adaptive 写 market_data["has_position"] (bool)。
        has_open_position = bool(market_data.get("position")) or bool(
            market_data.get("has_position")
        )

        # ===== 1.2. AI 原生 BUY 趋势对齐门禁 (AQ-015 B4④) =====
        # W6b 周期级实跑缺陷: 24h 单边下跌日 (结构 bearish 语境),
        # standard 主通道 AI 原生 BUY 不经任何趋势/bearish 门禁直接开多;
        # AQ-012A 只拦技术翻转 (HOLD→BUY), 不拦 AI 原生 BUY。本门禁与
        # AQ-012A 同判据 (24h 负涨跌 / 结构 short / 结构冲突降级 none,
        # 阈值共用 ADAPTIVE_FLIP_MAX_DAILY_DECLINE), 命中即降级 BUY→HOLD
        # 并记录 adjustment。只拦 "AI 原生" BUY (technically_flipped 的
        # 翻转 BUY 已由 AQ-012A 在翻转段拦截, 不重复拦截)。
        # 极端超卖豁免与 AQ-012A 同口径 (RSI(1h) ≤ EXTREME_OVERSOLD_RSI_MAX
        # 且 oversold_rebound 拄底通道, 自带 1h 动量守卫/每日上限/半仓兑底)。
        # 与 R9 (decision_engine adaptive bearish/强下跌门禁) 的语义分工:
        # 本门禁在 AI 信号层 (standard/adaptive 共用 AIClient 路径),
        # R9 在 adaptive 决策层; 命中本门禁的信号已降为 HOLD, 不再进入
        # R9 的做多拦截分支, 无双重拦截语义混淆。
        # AQ-015 风审 P2-1: 有持仓时跳过 (只拦新开仓, 平空 BUY 等
        # 平仓语义信号不降级, 见步骤 1.15)。
        if (
            original_signal == "BUY"
            and not technically_flipped
            and not has_open_position
            and STANDARD_NATIVE_BUY_TREND_GATE_ENABLED
        ):
            native_block_reason = self._native_buy_trend_alignment_block(
                market_data, structure_result
            )
            if native_block_reason and not (
                extreme_oversold
                and result.buy_condition_result is not None
                and result.buy_condition_result.mode == "oversold_rebound"
            ):
                logger.warning(f"[AI信号集成] {native_block_reason} → BUY降级HOLD")
                result.adjustments_made.append(
                    f"AI原生BUY趋势对齐门禁: BUY→HOLD ({native_block_reason})"
                )
                original_signal = "HOLD"

        # ===== 1.3. ATR 开仓门禁 (AQ-015 B4⑫-a) =====
        # W6b 模式不对称 (a): adaptive 侧 decision_engine 在 atr_percent >
        # MAX_TRADE_ATR_PERCENT 时禁开 (BUY/SHORT 全路径), standard 主通道
        # (bot._execute_signal) 不查 ATR。bot.py 不在本任务允许改动范围,
        # 门禁落在集成层 (AIClient 共享路径) 对齐 adaptive 口径: 高波动时
        # AI 原生 BUY/SHORT 降级 HOLD。阈值与 adaptive 侧同源 (固定常量
        # MAX_TRADE_ATR_PERCENT); STANDARD_OPEN_ATR_GATE_ENABLED=false
        # 可关 (默认启用)。
        # 两类豁免 (不改动既有已审定语义, 避免双重拦截):
        # - technically_flipped: 技术翻转 BUY 归 AQ-012A 翻转门禁管
        #   (其事故语境本身即高波动 ATR 0.92%, 若此处再拦会改变
        #   AQ-012A 已固定的翻转语义);
        # - oversold_rebound 拄底通道: 与 AQ-012A 极端超卖豁免/R/R 过滤
        #   豁免同思路 (执行层仍有 1h 动量守卫/每日上限/半仓兑底,
        #   见 2026-11-24 底部捕获系列修复)。
        # AQ-015 风审 P2-2 备案 (有意保留的口径差异, 非缺陷):
        #   本豁免只看 mode==oversold_rebound, 不要求 RSI≤
        #   EXTREME_OVERSOLD_RSI_MAX(10), 宽于 ④/AQ-012A 的
        #   extreme_oversold 同口径。理由: 超卖拄底通道 (oversold_rebound)
        #   在 2026-11-24 底部捕获系列修复中已被审定为 RSI 21.4/16.2 等
        #   非极端超卖语境下仍可通行 (自带 oversold_buy_position_factor
        #   半仓 + 1h 动量守卫 + 每日上限 + ATR 止损兜底); 若此处收紧到
        #   RSI≤10 会同口径化地回退该已审定语义 (既有测试语境 RSI
        #   21.4/16.2/5.9 会被重新拦截)。④ (B4④ 趋势门禁) 的豁免面向
        #   "下跌日逆势开多" 风险, 与 AQ-012A 翻转豁免严格同口径;
        #   ⑫-a 面向 "高波动开仓" 风险, 豁免对象是拄底通道本身。
        #   锚定测试: test_aq015b4b5_native_buy_trend_gate.py::
        #   TestAtrGateOversoldDipExemption。
        # AQ-015 风审 P2-1: 有持仓时跳过 (只拦新开仓, 多单+SHORT 平多
        # 等平仓语义信号不降级, 见步骤 1.15)。
        if (
            original_signal in ("BUY", "SHORT")
            and not technically_flipped
            and not has_open_position
            and STANDARD_OPEN_ATR_GATE_ENABLED
        ):
            try:
                _atr_pct = float(
                    (market_data.get("technical") or {}).get("atr_percent", 0) or 0
                )
            except (TypeError, ValueError):
                _atr_pct = 0.0
            _oversold_dip_exempt = (
                result.buy_condition_result is not None
                and result.buy_condition_result.mode == "oversold_rebound"
            )
            if _atr_pct > MAX_TRADE_ATR_PERCENT and not _oversold_dip_exempt:
                _direction_word = "做多" if original_signal == "BUY" else "做空"
                _atr_reason = (
                    f"高波动市场禁止{_direction_word}: "
                    f"ATR={_atr_pct * 100:.2f}% > "
                    f"{MAX_TRADE_ATR_PERCENT * 100:.2f}% "
                    f"(ATR 开仓门禁 AQ-015 B4⑫-a)"
                )
                logger.warning(f"[AI信号集成] {_atr_reason} → 降级HOLD")
                result.adjustments_made.append(
                    f"{original_signal}→HOLD {_atr_reason}"
                )
                original_signal = "HOLD"

        # 1.5. 风险收益比过滤（结构分析已提前至步骤 0.8, AQ-012A）
        try:
            if structure_result is not None:
                technical = market_data.get("technical", {})
                current_price = market_data.get("price", 0)
                atr_percent = technical.get("atr_percent", 0)
                short_rr_result = self.risk_reward_calculator.calculate_for_short(
                    current_price=current_price,
                    support=structure_result.nearest_support,
                    resistance=structure_result.nearest_resistance,
                    atr_percent=atr_percent,
                    structure_direction=structure_result.suggested_direction,
                )
                market_data["short_risk_reward_ratio"] = short_rr_result.rr_ratio

                # 2026-11-24 (P0-B): 无条件计算 ATR 口径做多 R/R 并暴露给执行层。
                # 动态开仓门禁放宽改用本口径, 而非结构 R/R——底部区价格贴近支撑
                # 时分母极小, 结构 R/R 是几何伪影 (回放 11-24 13:43 R/R=4.03 /
                # 13:30 R/R=81.38 均放行错误抄底; 同周期 ATR 口径仅 1.27)。
                rr_result = None
                if (
                    structure_result.nearest_support > 0
                    and structure_result.nearest_resistance > 0
                ):
                    try:
                        rr_result = self.risk_reward_calculator.calculate_for_long(
                            current_price=current_price,
                            support=structure_result.nearest_support,
                            resistance=structure_result.nearest_resistance,
                            atr_percent=atr_percent,
                            structure_direction=structure_result.suggested_direction,
                        )
                        market_data["long_risk_reward_ratio"] = rr_result.rr_ratio
                    except Exception as e:
                        logger.warning(f"做多R/R计算失败: {e}")

                # 风险收益比过滤 - 只对BUY信号生效
                if original_signal == "BUY" and structure_result.risk_reward_ratio > 0:
                    if rr_result is None:
                        # 支撑/阻力无效时的兜底 (保持旧行为)
                        rr_result = self.risk_reward_calculator.calculate_for_long(
                            current_price=current_price,
                            support=structure_result.nearest_support,
                            resistance=structure_result.nearest_resistance,
                            atr_percent=atr_percent,
                        )
                    result.risk_reward_result = rr_result

                    if not rr_result.should_trade:
                        if rr_result.rr_ratio <= 0:
                            # R/R计算因数据不足返回0，降低置信度但保留BUY信号
                            old_conf = original_confidence
                            original_confidence *= 0.70
                            # AQ-017 A: 影子采集——R/R 数据不足惩罚
                            if SHADOW_TREND_DECAY_LOG:
                                shadow_penalties.append(
                                    {
                                        "name": "R_R数据不足惩罚",
                                        "deduction": round(
                                            old_conf - original_confidence, 6
                                        ),
                                    }
                                )
                            result.adjustments_made.append(
                                f"R/R过滤: R/R数据不足(R/R=0)，"
                                f"置信度降低30%({old_conf:.0%}→{original_confidence:.0%})"
                            )
                            conf_history.append((2, "R/R数据不足", original_confidence))
                            logger.info(
                                f"[R/R过滤] BUY信号R/R数据不足(R/R=0)，降级但保留BUY"
                            )
                        elif rr_result.rr_ratio >= 1.0:
                            # R/R在1.0-1.5之间，降低置信度但保留BUY信号（精而准策略）
                            old_conf = original_confidence
                            original_confidence *= 0.80
                            # AQ-017 A: 影子采集——R/R 偏低惩罚
                            if SHADOW_TREND_DECAY_LOG:
                                shadow_penalties.append(
                                    {
                                        "name": "R_R偏低惩罚",
                                        "deduction": round(
                                            old_conf - original_confidence, 6
                                        ),
                                    }
                                )
                            result.adjustments_made.append(
                                f"R/R过滤: R/R={rr_result.rr_ratio:.2f}偏低，"
                                f"置信度降低20%({old_conf:.0%}→{original_confidence:.0%})"
                            )
                            conf_history.append((2, "R/R偏低", original_confidence))
                            logger.info(
                                f"[R/R过滤] BUY信号R/R={rr_result.rr_ratio:.2f}偏低，降低置信度"
                            )
                        else:
                            # R/R < 1.0，风险过高，降级为HOLD
                            # 2026-11-24 回放 (P0-3): 极端超卖豁免——底部结构 R/R
                            # 常因"上方阻力远"而偏低, RSI<=10 时保留 BUY 信号
                            # (执行层仍有每日上限/冷却/回撤总闸/ATR 止损兜底)。
                            if extreme_oversold_rebound:
                                result.adjustments_made.append(
                                    f"R/R过滤: R/R={rr_result.rr_ratio:.2f}偏低但"
                                    f"极端超卖(RSI<={EXTREME_OVERSOLD_RSI_MAX:.0f})豁免降级"
                                )
                                logger.info(
                                    f"[R/R过滤] R/R={rr_result.rr_ratio:.2f} < 1.0, "
                                    f"极端超卖豁免, 保留BUY"
                                )
                            else:
                                old_signal = original_signal
                                original_signal = "HOLD"
                                result.adjustments_made.append(
                                    f"R/R过滤: {old_signal}→HOLD, "
                                    f"R/R={rr_result.rr_ratio:.2f}不足(最低1.0)"
                                )
                                logger.info(
                                    f"[R/R过滤] {old_signal}→HOLD: R/R={rr_result.rr_ratio:.2f}不足"
                                )
                    elif rr_result.quality == "marginal":
                        # R/R勉强，降低置信度
                        old_conf = original_confidence
                        original_confidence *= 0.85
                        # AQ-017 A: 影子采集——R/R 勉强惩罚
                        if SHADOW_TREND_DECAY_LOG:
                            shadow_penalties.append(
                                {
                                    "name": "R_R勉强惩罚",
                                    "deduction": round(
                                        old_conf - original_confidence, 6
                                    ),
                                }
                            )
                        result.adjustments_made.append(
                            f"R/R过滤: R/R={rr_result.rr_ratio:.2f}勉强, "
                            f"置信度降低15%({old_conf:.0%}→{original_confidence:.0%})"
                        )
                        conf_history.append((2, "R/R过滤", original_confidence))
                    elif rr_result.quality == "excellent":
                        # R/R优质，小幅提升置信度
                        old_conf = original_confidence
                        original_confidence = min(
                            original_confidence * 1.05, self._t().confidence_ceiling
                        )
                        result.adjustments_made.append(
                            f"R/R过滤: R/R={rr_result.rr_ratio:.2f}优质, "
                            f"置信度提升5%({old_conf:.0%}→{original_confidence:.0%})"
                        )
                        conf_history.append((2, "R/R优质", original_confidence))

                # SHORT信号的R/R过滤
                elif (
                    original_signal == "SHORT"
                    and structure_result.risk_reward_ratio > 0
                ):
                    rr_result = short_rr_result
                    result.risk_reward_result = short_rr_result

                    if not rr_result.should_trade:
                        if rr_result.rr_ratio <= 0:
                            old_conf = original_confidence
                            original_confidence *= 0.70
                            # AQ-017 A: 影子采集——SHORT R/R 数据不足惩罚
                            if SHADOW_TREND_DECAY_LOG:
                                shadow_penalties.append(
                                    {
                                        "name": "SHORT_R_R数据不足惩罚",
                                        "deduction": round(
                                            old_conf - original_confidence, 6
                                        ),
                                    }
                                )
                            result.adjustments_made.append(
                                f"R/R过滤: SHORT R/R数据不足(R/R=0)，"
                                f"置信度降低30%({old_conf:.0%}→{original_confidence:.0%})"
                            )
                        elif rr_result.rr_ratio >= 1.0:
                            old_conf = original_confidence
                            original_confidence *= 0.80
                            # AQ-017 A: 影子采集——SHORT R/R 偏低惩罚
                            if SHADOW_TREND_DECAY_LOG:
                                shadow_penalties.append(
                                    {
                                        "name": "SHORT_R_R偏低惩罚",
                                        "deduction": round(
                                            old_conf - original_confidence, 6
                                        ),
                                    }
                                )
                            result.adjustments_made.append(
                                f"R/R过滤: SHORT R/R={rr_result.rr_ratio:.2f}偏低，"
                                f"置信度降低20%({old_conf:.0%}→{original_confidence:.0%})"
                            )
                        else:
                            old_signal = original_signal
                            original_signal = "HOLD"
                            result.adjustments_made.append(
                                f"R/R过滤: {old_signal}→HOLD, "
                                f"R/R={rr_result.rr_ratio:.2f}不足(最低1.0)"
                            )

                # HOLD信号时，市场结构确认（诊断增强，不修改逻辑）
                elif (
                    original_signal == "HOLD" and structure_result.risk_reward_ratio > 0
                ):
                    if structure_result.risk_reward_ratio < 1.5:
                        result.adjustments_made.append(
                            f"市场结构确认: R/R={structure_result.risk_reward_ratio:.2f}不足，"
                            f"HOLD决策合理"
                        )

        except Exception as e:
            logger.warning(
                f"市场结构/R/R分析失败: {e}, 位置: {traceback.format_exc(limit=3)}"
            )

        # 2. SignalOptimizer
        if self.signal_optimizer and self.config.enable_signal_optimizer:
            try:
                price = market_data.get("price", 0)
                optimized = self.signal_optimizer.optimize(
                    signal=original_signal,
                    confidence=original_confidence,
                    price=price,
                    market_data=market_data,
                )

                if optimized.signal != original_signal:
                    original_signal = optimized.signal
                    result.adjustments_made.append(
                        f"信号优化: {original_signal} → {optimized.signal}"
                    )

                original_confidence = optimized.confidence
                result.optimized_signal = optimized
                conf_history.append((2, "SignalOptimizer", original_confidence))

                # 更新价格历史
                self.signal_optimizer.update_price_history(price)

            except Exception as e:
                logger.warning(
                    f"SignalOptimizer处理失败: {e}, 位置: {traceback.format_exc(limit=3)}"
                )

        # 3. BTC价格水平检测
        if self.btc_detector and self.config.enable_btc_detector:
            try:
                price = market_data.get("price", 0)
                btc_result = self.btc_detector.detect_level(price)

                result.btc_level_result = {
                    "level": btc_result.level,
                    "is_high_risk": btc_result.is_high_risk,
                    "is_low_opportunity": btc_result.is_low_opportunity,
                    "distance_to_high": btc_result.distance_to_high,
                    "distance_to_low": btc_result.distance_to_low,
                }

                result.price_level = btc_result.level
                result.is_high_risk = btc_result.is_high_risk
                result.is_low_opportunity = btc_result.is_low_opportunity

                # 如果是高风险，降低置信度
                if btc_result.is_high_risk and original_signal == "BUY":
                    if decline_result and decline_result.is_detected:
                        penalty = self._t().btc_high_risk_penalty
                        old_conf = original_confidence
                        original_confidence *= 1 - penalty
                        # AQ-017 A: 影子采集——BTC 高位风险惩罚 (伴随持续下跌)
                        if SHADOW_TREND_DECAY_LOG:
                            shadow_penalties.append(
                                {
                                    "name": "BTC高位风险惩罚",
                                    "deduction": round(
                                        old_conf - original_confidence, 6
                                    ),
                                }
                            )
                        result.adjustments_made.append(
                            f"BTC检测: 高位风险+持续下跌，置信度降低{penalty * 100:.0f}% ({old_conf:.0%}→{original_confidence:.0%})"
                        )
                        conf_history.append((3, "BTC高位", original_confidence))
                    else:
                        penalty = self._t().btc_high_risk_penalty_no_decline
                        old_conf = original_confidence
                        original_confidence *= penalty
                        # AQ-017 A: 影子采集——BTC 高位风险惩罚 (主导压制项,
                        # 策略报告修正点: 无下跌语境为 ×0.30 即 -70%, 必须纳入
                        # 反事实, 否则影子数据会低估趋势衰减语境的可放行量)
                        if SHADOW_TREND_DECAY_LOG:
                            shadow_penalties.append(
                                {
                                    "name": "BTC高位风险惩罚",
                                    "deduction": round(
                                        old_conf - original_confidence, 6
                                    ),
                                }
                            )
                        result.adjustments_made.append(
                            f"BTC检测: 高位风险，置信度降低{int((1 - penalty) * 100)}% ({old_conf:.0%}→{original_confidence:.0%})"
                        )
                        conf_history.append((3, "BTC高位", original_confidence))

                # 如果是低机会，增加置信度
                if btc_result.is_low_opportunity and original_signal == "BUY":
                    old_conf = original_confidence
                    original_confidence *= self._t().btc_low_opportunity_boost
                    result.adjustments_made.append(
                        f"BTC检测: 低位机会，置信度增加{int((self._t().btc_low_opportunity_boost - 1) * 100)}% ({old_conf:.0%}→{original_confidence:.0%})"
                    )
                    conf_history.append((3, "BTC低位", original_confidence))

                # SHORT 信号的特殊处理：低位是风险，高位是机会
                if original_signal == "SHORT":
                    # 低位做空是风险
                    if btc_result.is_low_opportunity:
                        old_conf = original_confidence
                        original_confidence *= self._t().btc_short_penalty
                        result.adjustments_made.append(
                            f"BTC检测: SHORT+低价位风险高，置信度降低{int((1 - self._t().btc_short_penalty) * 100)}% ({old_conf:.0%}→{original_confidence:.0%})"
                        )
                        conf_history.append((3, "BTC低位SHORT", original_confidence))
                    # 高位做空是机会
                    elif btc_result.is_high_risk:
                        old_conf = original_confidence
                        original_confidence *= self._t().btc_short_boost
                        result.adjustments_made.append(
                            f"BTC检测: SHORT+高位机会，置信度增加{int((self._t().btc_short_boost - 1) * 100)}% ({old_conf:.0%}→{original_confidence:.0%})"
                        )
                        conf_history.append((3, "BTC高位SHORT", original_confidence))

            except Exception as e:
                logger.warning(
                    f"BTC价格检测处理失败: {e}, 位置: {traceback.format_exc(limit=3)}"
                )
        # 4. HighPriceBuyOptimizer
        # HIGHPRICE-BUY-ONLY：本优化器仅作用于 BUY 信号；SHORT/SELL 跳过（task-card R2）。
        # 原惩罚（RSI/trend/价格位置快速上升等）是仅对 BUY 信号设计，不应作用于反方向信号。
        # SHORT 信号已由上面的 BTC 检测 + 自己的 SHORT 专用 block 处理；
        # SELL 信号无需 BUY 惩罚（仅用于平仓场景）。
        if (
            self.high_price_optimizer
            and self.config.enable_high_price_filter
            and original_signal == "BUY"
        ):
            try:
                # 传递持续下跌检测结果给高位优化器
                market_data_with_decline = dict(market_data)
                if decline_result:
                    market_data_with_decline["sustained_decline"] = {
                        "is_detected": decline_result.is_detected,
                        "decline_level": decline_result.decline_level,
                        "buy_penalty": decline_result.buy_penalty,
                    }

                optimized = self.high_price_optimizer.optimize_high_price_buy(
                    market_data=market_data_with_decline,
                    original_confidence=original_confidence,
                    original_can_buy=True,
                    buy_mode=result.price_level,
                    original_signal=original_signal,
                )

                result.high_price_result = {
                    "adjusted_confidence": optimized.adjusted_confidence,
                    "should_buy": optimized.should_buy,
                    "price_level": optimized.price_level,
                    "adjustment_reason": optimized.adjustment_reason,
                    "penalty_applied": optimized.penalty_applied,
                }

                # 如果优化器说不要买入，改为HOLD
                if not optimized.should_buy:
                    original_signal = "HOLD"
                    result.adjustments_made.append(
                        f"高位过滤: 不建议买入 - {optimized.adjustment_reason[:50]}..."
                    )
                elif optimized.penalty_applied and optimized.adjusted_confidence < 0.40:
                    original_signal = "HOLD"
                    result.adjustments_made.append(
                        "高位过滤: BUY被压到低置信，降级HOLD继续评估策略"
                    )

                original_confidence = optimized.adjusted_confidence
                conf_history.append((4, "HighPrice", original_confidence))

                # AQ-017 A: 影子采集——HighPrice 优化器必覆盖项重算
                # (近高点项 + RSI 项)。high_price_buy_optimizer 不在本任务
                # 允许修改范围, 此处用同一 config/同一公式从既有输入重算
                # 扣减值 (与本优化器内部逻辑同式; 忽略逐步 floor clamp 的
                # 路径依赖, 属影子估算口径)。步骤 4 门禁保证此处仅 BUY
                # 信号 (非 HOLD 免惩罚路径), 与优化器内 penalty 生效条件一致。
                if SHADOW_TREND_DECAY_LOG and self.high_price_optimizer is not None:
                    try:
                        _hp_cfg = self.high_price_optimizer.config
                        _hp_tech = market_data.get("technical", {})
                        _hp_rsi = float(_hp_tech.get("rsi", 50) or 0)
                        _hp_trend = float(_hp_tech.get("trend_strength", 0) or 0)
                        _hp_factor = (
                            _hp_cfg.strong_trend_penalty_reduction
                            if _hp_trend > _hp_cfg.strong_trend_threshold
                            else 1.0
                        )
                        _hp_thr = self.high_price_optimizer._get_thresholds(
                            str(getattr(optimized, "price_level", "low"))
                        )
                        # RSI 项: rsi >= 阈值 → min(超阈/10 × 0.12, 0.12) × 系数
                        if _hp_rsi >= _hp_thr["rsi_threshold"]:
                            _hp_overshoot = (_hp_rsi - _hp_thr["rsi_threshold"]) / 10
                            shadow_penalties.append(
                                {
                                    "name": "HighPrice_RSI过高惩罚",
                                    "deduction": round(
                                        min(_hp_overshoot * 0.12, 0.12) * _hp_factor,
                                        6,
                                    ),
                                }
                            )
                        # 近高点项: 接近近期高点 → 0.08 × 系数
                        _hp_price = float(market_data.get("price", 0) or 0)
                        if self.high_price_optimizer._is_near_recent_high(_hp_price):
                            shadow_penalties.append(
                                {
                                    "name": "HighPrice接近近期高点惩罚",
                                    "deduction": round(0.08 * _hp_factor, 6),
                                }
                            )
                    except Exception as _shadow_e:
                        logger.debug(f"[影子] HighPrice惩罚项重算跳过: {_shadow_e}")

            except Exception as e:
                logger.warning(
                    f"HighPriceBuyOptimizer处理失败: {e}, 位置: {traceback.format_exc(limit=3)}"
                )
        else:
            # SHORT/SELL/未启用快速路径：记录跳过原因，便于审计
            conf_history.append((4, "HighPrice(skip non-BUY)", original_confidence))

        # 5. 最终结果
        # 2026-11 折扣下限: 技术翻转的 BUY 信号, 后续各阶段 (R/R 过滤 /
        # 信号优化 / 高位过滤) 的累计折扣不得低于 SIGNAL_DISCOUNT_FLOOR。
        # 回放: 11-21 23:47 BUY 92% 被双重 0.85 压到 66.5% < 0.75 门禁——
        # 下限 0.70 时最终 ≥ 64.4%, 与降后的 0.65 门禁配合可放行。
        if (
            original_signal == "BUY"
            and adaptive_flip_conf is not None
            and original_confidence < adaptive_flip_conf * SIGNAL_DISCOUNT_FLOOR
        ):
            floored_conf = adaptive_flip_conf * SIGNAL_DISCOUNT_FLOOR
            logger.info(
                f"[信号集成] BUY折扣下限: {original_confidence:.1%} < "
                f"{adaptive_flip_conf:.1%}×{SIGNAL_DISCOUNT_FLOOR:.0%} → 提升回 {floored_conf:.1%}"
            )
            result.adjustments_made.append(
                f"BUY折扣下限: 累计折扣低于{SIGNAL_DISCOUNT_FLOOR:.0%}乘数, "
                f"{original_confidence:.1%}→{floored_conf:.1%}"
            )
            original_confidence = floored_conf

        # 2026-11-24 (P1-C): 技术翻转置信度封顶。
        # 技术翻转 (非 AI 原生) 的 BUY/SHORT 最终置信度不得超过
        # TECHNICAL_FLIP_CONFIDENCE_CAP; AI 原生信号不受限。
        if (
            technically_flipped
            and original_signal in ("BUY", "SHORT")
            and original_confidence > TECHNICAL_FLIP_CONFIDENCE_CAP
        ):
            capped = TECHNICAL_FLIP_CONFIDENCE_CAP
            logger.info(
                f"[信号集成] 技术翻转置信度封顶: {original_confidence:.1%} > "
                f"{capped:.0%} → {capped:.0%} (规则加成不制造高置信)"
            )
            result.adjustments_made.append(
                f"技术翻转置信度封顶: {original_confidence:.1%}→{capped:.1%}"
            )
            original_confidence = capped

        result.final_signal = original_signal
        result.final_confidence = min(
            max(original_confidence, self._t().confidence_floor),
            self._t().confidence_ceiling,
        )

        # ===== AQ-017 A: 影子日志输出 (纯日志, 零行为变化) =====
        # 惩罚栈判定已完成 (步骤 0~4 全部结束), 与实际最终置信度一并
        # 写入结构化 [影子] 日志行; 任何异常仅告警, 不影响主流程。
        if SHADOW_TREND_DECAY_LOG:
            try:
                self._emit_shadow_trend_decay_log(
                    market_data=market_data,
                    result=result,
                    shadow_penalties=shadow_penalties,
                    pre_clamp_confidence=original_confidence,
                )
            except Exception as e:
                logger.warning(f"[影子] 趋势衰减反事实日志失败(已忽略): {e}")

        # 记录置信度变化历史
        conf_history.append((5, "最终", result.final_confidence))

        # 打印诊断日志
        logger.info("[信号诊断] 置信度变化流程:")
        for stage, name, conf in conf_history:
            logger.info(f"  [{stage}] {name}: {conf:.1%}")

        # 记录最终结果
        logger.info(
            f"[AI信号集成] "
            f"原始={result.original_signal}({result.original_confidence:.0%}) → "
            f"最终={result.final_signal}({result.final_confidence:.0%})"
        )

        if result.adjustments_made:
            for adj in result.adjustments_made:
                logger.info(f"  - {adj}")

        return result

    def _emit_shadow_trend_decay_log(
        self,
        market_data: Dict[str, Any],
        result: "IntegratedSignalResult",
        shadow_penalties: List[Dict[str, Any]],
        pre_clamp_confidence: float,
    ) -> None:
        """AQ-017 A: 输出单行结构化 [影子] 日志 (零行为变化)。

        反事实口径 (candA, 策略研究校准报告): "确认趋势衰减"语境成立
        (HTF bullish + 24h 涨跌 ≥ SHADOW_CAND_A_MIN_CHANGE_PCT +
        trend_direction up) 时, 各惩罚项减半后的假想置信度 =
        实际置信度 + 0.5 × Σ惩罚项扣减值 (同一 floor/ceiling clamp)。

        歧义解释记录 (对现网行为影响最小的解释):
        - 惩罚项扣减值按各惩罚发生点的实际扣减 (含 floor clamp 路径依赖)
          采集, 反事实为加法近似, 不重放整条流水线 (重放需变更各优化器
          内部状态, 超出允许修改范围且零行为风险不可控)。
        - candA 不成立时仍输出影子行 (便于回填时统计 candA 语境占比),
          但 counterfactual_confidence / action_if_released 为 null/"n/a"
          (即"不产生反事实字段"的约定输出)。
        - action_if_released 为 open/skip 预判 (反事实置信度 vs
          SHADOW_OPEN_GATE_CONFIDENCE), 不代表真实执行层决策。

        回填键: cycle_ts (周期时间戳, 优先取 market_data["timestamp"],
        毫秒 epoch; 缺失时用当前 UTC 时间)。
        """
        ts_raw = market_data.get("timestamp")
        ts_val: Optional[float] = None
        if ts_raw is not None:
            try:
                ts_val = float(ts_raw)
            except (TypeError, ValueError):
                ts_val = None
        if ts_val is not None:
            cycle_ts = datetime.fromtimestamp(
                ts_val / 1000.0, tz=timezone.utc
            ).isoformat()
        else:
            cycle_ts = datetime.now(timezone.utc).isoformat()

        technical = market_data.get("technical") or {}
        htf_structure = str(market_data.get("market_structure_htf", "") or "")
        try:
            change_percent = float(market_data.get("change_percent", 0.0) or 0.0)
        except (TypeError, ValueError):
            change_percent = 0.0
        trend_direction = str(technical.get("trend_direction", "") or "")

        cand_a = (
            htf_structure == "bullish"
            and change_percent >= SHADOW_CAND_A_MIN_CHANGE_PCT
            and trend_direction == "up"
        )

        penalty_sum = sum(float(p.get("deduction", 0.0)) for p in shadow_penalties)
        if cand_a:
            counterfactual_confidence = min(
                max(
                    pre_clamp_confidence + 0.5 * penalty_sum,
                    self._t().confidence_floor,
                ),
                self._t().confidence_ceiling,
            )
            action_if_released = (
                "open"
                if counterfactual_confidence >= SHADOW_OPEN_GATE_CONFIDENCE
                else "skip"
            )
        else:
            counterfactual_confidence = None
            action_if_released = "n/a"

        try:
            price = float(market_data.get("price", 0) or 0)
        except (TypeError, ValueError):
            price = 0.0

        payload: Dict[str, Any] = {
            "schema": "aq017_shadow_v1",
            # 周期时间戳即回填键 (毫秒 epoch 原值 + ISO 可读值)
            "cycle_ts": cycle_ts,
            "cycle_ts_ms": ts_raw if ts_raw is not None else None,
            "original_signal": result.original_signal,
            "original_confidence": round(result.original_confidence, 6),
            "penalties": [
                {"name": p.get("name", ""), "deduction": p.get("deduction", 0.0)}
                for p in shadow_penalties
            ],
            "actual_final_confidence": round(result.final_confidence, 6),
            "cand_a": cand_a,
            "cand_a_conditions": {
                "htf_structure": htf_structure,
                "change_percent": change_percent,
                "min_change_percent": SHADOW_CAND_A_MIN_CHANGE_PCT,
                "trend_direction": trend_direction,
            },
            "counterfactual_confidence": (
                round(counterfactual_confidence, 6)
                if counterfactual_confidence is not None
                else None
            ),
            "action_if_released": action_if_released,
            "final_signal": result.final_signal,
            "price": price,
            "backfill_key": cycle_ts,
        }
        logger.info("[影子] %s", json.dumps(payload, ensure_ascii=False))

    def get_statistics(self) -> Dict[str, Any]:
        """获取统计信息"""
        stats = {}

        if self.signal_optimizer:
            stats["signal_optimizer"] = self.signal_optimizer.get_statistics()

        if self.btc_detector:
            stats["btc_detector"] = self.btc_detector.get_info()

        if self.sustained_decline_detector:
            stats["sustained_decline_detector"] = (
                self.sustained_decline_detector.get_info()
            )

        return stats

    def reset(self):
        """重置所有模块"""
        if self.signal_optimizer:
            self.signal_optimizer.reset()
        if self.sustained_decline_detector:
            self.sustained_decline_detector.reset_cycle()
        logger.info("[AI信号集成器] 已重置")


def create_integrator(
    mode: str = "standard",
) -> AISignalIntegrator:
    """
    创建集成器的快捷函数

    Args:
        mode: 模式
            - "standard": 标准模式，所有模块启用
            - "high_price_filter": 重点高位过滤
            - "btc_focused": BTC重点模式
            - "minimal": 最小配置

    Returns:
        AISignalIntegrator: 集成器实例
    """
    configs = {
        "standard": IntegrationConfig(
            enable_adaptive_buy=True,
            enable_signal_optimizer=True,
            enable_high_price_filter=True,
            enable_btc_detector=True,
            enable_sustained_decline_detector=True,
        ),
        "high_price_filter": IntegrationConfig(
            enable_adaptive_buy=True,
            enable_signal_optimizer=True,
            enable_high_price_filter=True,
            enable_btc_detector=False,
            enable_sustained_decline_detector=True,
        ),
        "btc_focused": IntegrationConfig(
            enable_adaptive_buy=True,
            enable_signal_optimizer=True,
            enable_high_price_filter=True,
            enable_btc_detector=True,
            enable_sustained_decline_detector=True,
        ),
        "minimal": IntegrationConfig(
            enable_adaptive_buy=True,
            enable_signal_optimizer=False,
            enable_high_price_filter=False,
            enable_btc_detector=False,
            enable_sustained_decline_detector=False,
        ),
    }

    config = configs.get(mode, IntegrationConfig())
    return AISignalIntegrator(config)
