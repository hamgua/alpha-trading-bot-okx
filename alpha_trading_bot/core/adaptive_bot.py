"""
自适应交易机器人主类 v2.0

核心特性：
1. 实时市场环境感知
2. 多策略动态选择
3. 硬止损 + 熔断保护
4. 自适应参数调整
5. 贝叶斯优化（后台）
6. 配置热更新
"""

import asyncio
import inspect
import logging
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, timezone

from .trading_scheduler import TradingScheduler
from .signal_processor import SignalProcessor
from .position_manager import PositionManager
from .position_close_audit import (
    PositionCloseAuditContext,
    PositionCloseAuditor,
    extract_float,
)
from .opportunity_audit import OpportunityAuditor
from ..config.models import Config
from ..config.thresholds import (
    MIN_TRADE_CONFIDENCE_FLOOR,
    RULE_FUSION_THRESHOLD_MAX,
)
from ..exchange.models.orders import OrderIntent
from ..utils.observability import record_live_guard_block

logger = logging.getLogger(__name__)

_STOP_PRICE_MARGIN_PCT = 0.001
_STOP_PRICE_MARGIN_ABS = 1.0


def _normalize_stop_price_for_order(
    stop_price: float, current_price: float, position_side: str
) -> float:
    """根据 OKX 触发价约束预校验止损价。"""
    if current_price <= 0:
        return stop_price
    margin = max(current_price * _STOP_PRICE_MARGIN_PCT, _STOP_PRICE_MARGIN_ABS)
    if position_side == "short" and stop_price <= current_price:
        return current_price + margin
    if position_side != "short" and stop_price >= current_price:
        return current_price - margin
    return stop_price


def _supports_order_intent(method: Any) -> bool:
    """判断下单方法是否支持订单意图参数。"""
    try:
        parameters = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        or parameter.name in {"intent", "position_side"}
        for parameter in parameters
    )


class AdaptiveTradingBot:
    """
    自适应交易机器人

    集成市场感知、策略选择、风险控制的完整交易系统
    """

    # P1 修复: 周期超时保护 (与 standard 模式同口径) + 在途交易软等待宽限期
    TRADING_CYCLE_TIMEOUT = 300  # 5分钟
    TRADE_EXECUTION_GRACE_SECONDS = 120

    def __init__(self, config: Optional[Config] = None):
        self.config = config or Config.from_env()
        self._running = False
        self._initialized = False

        # 交易所和AI客户端（初始化为None，在initialize方法中设置）
        self._exchange: Optional[Any] = None
        self._ai_client: Optional[Any] = None

        # 核心组件
        self.scheduler = TradingScheduler(config)
        self.position_manager = PositionManager(config)

        self._position_recovery: Optional[Any] = None
        self._adaptive_stop_loss: Optional[Any] = None
        self._strategy_weight_manager: Optional[Any] = None
        self._ml_optimization_task: Optional[Any] = None
        self._decision_engine: Optional[Any] = None
        self._param_applier: Optional[Any] = None

        # === 方向冷却机制 ===
        self._last_position_side: str = ""  # 上一次的持仓方向
        self._position_close_time: float = 0  # 持仓被平仓的时间戳
        self._last_closed_side: str = (
            ""  # 上次被平仓的方向（long/short），用于区分方向冷却
        )
        # P1 修复: 交易执行中标记 + 后台优化任务引用 (防裸 create_task 被 GC)
        self._trade_execution_in_progress = False
        self._background_task: Optional[asyncio.Task] = None
        self._last_position_unrealized_pnl: float = 0.0
        self._last_close_was_profitable: bool = False
        self._last_close_pnl_percent: float = 0.0
        self._position_close_audit_context = PositionCloseAuditContext()
        self._position_close_auditor = PositionCloseAuditor(
            self._position_close_audit_context
        )
        self._opportunity_auditor = OpportunityAuditor()

        # === 方向冷却指标 ===
        self._cooldown_metrics: Dict[str, int] = {
            "cooldown_triggered_skip": 0,  # 方向冷却期内同向开仓被跳过
            "cooldown_high_quality_reentry": 0,  # 高质量信号短冷却再入场
            "cooldown_allow_opposite": 0,  # 反方向开仓被允许
            "cooldown_full_cooldown": 0,  # 完整冷却时间（1800s）返回
            "cooldown_medium_cooldown": 0,  # 中等冷却时间（600s）返回
            "cooldown_short_cooldown": 0,  # 短冷却时间（300s）返回
        }

        # === 梦 2026-08-31-profit-long-impl / OC-NEW-8: 按侧切片计数器 ===
        # 用一行日志在周期末尾标准化输出 long/short 的 attempts / skipped / cooldown
        self._side_counter: Dict[str, int] = {
            "long_attempts": 0,
            "short_attempts": 0,
            "long_skipped": 0,
            "short_skipped": 0,
            "long_cooldown_skipped": 0,
            "short_cooldown_skipped": 0,
            "long_executed": 0,
            "short_executed": 0,
        }

        # === 新增：自适应组件 ===
        self._init_adaptive_components()

    def _init_adaptive_components(self) -> None:
        """初始化自适应组件 - 使用 Manager 类提供统一接口"""
        from .managers import (
            MarketRegimeManager,
            StrategyExecutionManager,
            RiskControlManager,
            ParameterManager,
            LearningManager,
        )
        from ..ai.optimizer import ConfigUpdater
        from ..ai.adaptive import AdaptiveRulesEngine

        self.market_manager = MarketRegimeManager()
        self.strategy_manager = StrategyExecutionManager()
        self.risk_manager = RiskControlManager(
            hard_stop_loss_percent=0.05,
            max_position_percent=0.1,
            circuit_breaker_threshold=0.03,
        )
        self.param_manager = ParameterManager()
        self.learning_manager = LearningManager()

        self.config_updater = ConfigUpdater()
        self.param_manager.set_config_updater(self.config_updater)
        self.rules_engine = AdaptiveRulesEngine()

        self._strategy_weight_manager = None
        self._ml_optimization_task = None
        self._decision_engine = None
        self._param_applier = None
        self._take_profit_calculator = None

        from .strategy_weight_manager import StrategyWeightManager

        self._strategy_weight_manager = StrategyWeightManager(
            self.strategy_manager._strategy_library,
            self.learning_manager._learning_loop,
        )

        from .ml_optimization_task import MLOptimizationTask

        self._ml_optimization_task = MLOptimizationTask(
            self,
            self.market_manager._performance_tracker,
            self.learning_manager._backtest_learner,
            self.learning_manager._learning_loop,
            self.learning_manager._weight_optimizer,
        )

        from .decision_engine import DecisionEngine

        self._decision_engine = DecisionEngine(self.config)

        from .param_applier import ParamApplier
        from .take_profit_calculator import TakeProfitCalculator

        self._param_applier = ParamApplier(self.config, self._ai_client)
        self._take_profit_calculator = TakeProfitCalculator(self.config)

        # 属性别名：兼容旧代码中的直接引用
        self.regime_detector = self.market_manager._regime_detector
        self.performance_tracker = self.market_manager._performance_tracker
        self.strategy_library = self.strategy_manager._strategy_library

        logger.info("[自适应] 所有组件初始化完成（含Manager分层架构 + 属性别名）")

    @property
    def exchange(self):
        """获取交易所客户端"""
        return getattr(self, "_exchange", None)

    @property
    def ai_client(self):
        """获取AI客户端"""
        return getattr(self, "_ai_client", None)

    @property
    def _last_position_entry_price(self) -> float:
        return self._position_close_audit_context.entry_price

    @_last_position_entry_price.setter
    def _last_position_entry_price(self, value: Any) -> None:
        self._position_close_audit_context.entry_price = extract_float(value)

    @property
    def _last_position_amount(self) -> float:
        return self._position_close_audit_context.amount

    @_last_position_amount.setter
    def _last_position_amount(self, value: Any) -> None:
        self._position_close_audit_context.amount = extract_float(value)

    @property
    def _last_stop_order_id(self) -> str:
        return self._position_close_audit_context.stop_order_id

    @_last_stop_order_id.setter
    def _last_stop_order_id(self, value: Any) -> None:
        self._position_close_audit_context.stop_order_id = str(value or "")

    @property
    def _last_stop_price(self) -> float:
        return self._position_close_audit_context.stop_price

    @_last_stop_price.setter
    def _last_stop_price(self, value: Any) -> None:
        self._position_close_audit_context.stop_price = extract_float(value)

    async def initialize(self) -> bool:
        """初始化"""
        try:
            logger.info("初始化自适应交易机器人...")

            from ..exchange.client import ExchangeClient

            self._exchange = ExchangeClient(
                api_key=self.config.exchange.api_key,
                secret=self.config.exchange.secret,
                password=self.config.exchange.password,
                symbol=self.config.exchange.symbol,
                allow_short_selling=self.config.trading.allow_short_selling,
                test_mode=self.config.trading.test_mode,
                max_position_usage=self.config.exchange.max_position_usage,
                order_confirm_timeout_seconds=(
                    self.config.trading.order_confirm_timeout_seconds
                ),
                order_confirm_poll_interval_seconds=(
                    self.config.trading.order_confirm_poll_interval_seconds
                ),
            )
            await self._exchange.initialize()
            await self._exchange.set_leverage(self.config.exchange.leverage)

            from .position_recovery import PositionRecoveryManager
            from .adaptive_stop_loss import AdaptiveStopLossManager

            self._position_recovery = PositionRecoveryManager(
                self._exchange, self.position_manager
            )

            # P0 修复: 启动时先向交易所对账持仓, 确认确实无持仓后再清理孤儿算法单
            # (防止本地持久化缺失/新容器启动时误删交易所活跃保护单)
            reconciled_flat = False
            try:
                position_data = await self._exchange.get_position()
                if position_data:
                    self.position_manager.update_from_exchange(position_data)
                else:
                    self.position_manager.update_from_exchange({})
                    reconciled_flat = not self.position_manager.has_position()
            except Exception as e:
                logger.warning(
                    f"[孤儿单清理] 启动对账持仓失败，跳过清理以保护既有挂单: {e}"
                )

            if reconciled_flat:
                try:
                    await self._position_recovery.cleanup_orphan_algo_orders()
                except Exception as e:
                    logger.warning(f"[孤儿单清理] 启动清理失败 (不影响启动): {e}")

            self._adaptive_stop_loss = AdaptiveStopLossManager(self._exchange)

            from ..ai.client import AIClient

            self._ai_client = AIClient(
                config=self.config.ai, api_keys=self.config.ai.api_keys
            )

            self._initialized = True
            logger.info("初始化完成")
            return True

        except Exception as e:
            logger.exception(f"初始化失败: {e}")
            return False

    async def run(self) -> None:
        """主循环"""
        if not self._initialized:
            if not await self.initialize():
                raise RuntimeError("初始化失败")

        self._running = True
        logger.info("=" * 60)
        logger.info("自适应交易机器人 v2.0 启动")
        logger.info("=" * 60)

        # P1 修复: 持有后台任务引用 (裸 create_task 可能被事件循环 GC)
        # + done_callback 显式记录异常 (防静默失败)
        self._background_task = asyncio.create_task(
            self._background_optimization_task()
        )
        self._background_task.add_done_callback(self._on_background_task_done)

        try:
            first_run = True
            while self._running:
                await self._run_cycle_with_timeout(first_run=first_run)
                first_run = False

        except asyncio.CancelledError:
            logger.info("收到停止信号")
        finally:
            await self.cleanup()

    def _on_background_task_done(self, task: "asyncio.Task") -> None:
        """P1: 后台优化任务异常退出时显式记录 (防静默失败)"""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(f"[后台优化] 任务异常退出: {exc}")

    async def _run_cycle_with_timeout(self, first_run: bool = False) -> None:
        """单次周期执行 (P1 修复: 周期超时保护 + 在途交易软等待)。

        与 standard 模式 _trading_cycle 同口径: 超时时若有交易执行在途,
        不硬取消 (防止开/平仓被中途打断产生裸仓), 无交易在途才硬取消。

        AQ-015 B5 (AQ-010 H-1): 调度等待移出超时包装 (与 standard
        bot.py _trading_cycle 口径对齐) —— 等待在前、交易主体在超时包装内。
        AQ-013D 后等待下限恒 ≥ 完整周期 (15 分钟周期即 ≥900s), 若计入
        TRADING_CYCLE_TIMEOUT=300s 会在等待阶段被误取消, 交易主体不可达。
        first_run 语义与在途软等待逻辑保持不变。
        """
        # 1. 等待周期 (H-1: 不计入周期超时)
        await self.scheduler.wait_for_next_cycle(first_run)

        task = asyncio.ensure_future(self._adaptive_trading_cycle())
        timed_out = False
        try:
            await asyncio.wait_for(
                asyncio.shield(task), timeout=self.TRADING_CYCLE_TIMEOUT
            )
        except asyncio.TimeoutError:
            timed_out = True
        except Exception as e:
            logger.error(f"[自适应周期] 周期异常: {e}")
            logger.exception("详细错误:")
            return

        if not timed_out:
            return

        logger.error(
            f"[自适应周期] 周期超时 ({self.TRADING_CYCLE_TIMEOUT}秒)，结束本周期"
        )
        if self._trade_execution_in_progress and not task.done():
            logger.error("[自适应周期] 交易执行在途 → 软等待完成 (不硬取消)")
            try:
                await asyncio.wait_for(
                    asyncio.shield(task), timeout=self.TRADE_EXECUTION_GRACE_SECONDS
                )
            except asyncio.TimeoutError:
                logger.critical(
                    "[自适应周期] 宽限期后交易执行仍未完成, 任务留在后台继续运行"
                )
            except Exception as e:
                logger.error(f"[自适应周期] 软等待期间周期异常: {e}")
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"[自适应周期] 周期异常: {e}")

    async def _adaptive_trading_cycle(self) -> None:
        """
        自适应交易周期

        流程 (AQ-015 B5 / AQ-010 H-1: 周期等待已移至 _run_cycle_with_timeout,
        不再计入周期超时, 与 standard bot.py 口径对齐)：
        1. 获取市场数据
        2. 市场环境检测
        3. 风险状态评估
        4. 策略选择
        5. AI信号生成
        6. 信号融合
        7. 风险控制检查
        8. 执行交易
        """
        logger.info("=" * 60)
        logger.info("开始新的自适应交易周期")
        logger.info("=" * 60)

        try:
            # 类型断言：确保交易所和AI客户端已初始化
            assert self._exchange is not None, "Exchange client not initialized"
            assert self._ai_client is not None, "AI client not initialized"

            # 2. 获取市场数据
            market_data = await self._exchange.get_market_data()
            current_price = market_data.get("price", 0)

            logger.info(f"[市场] 当前价格: {current_price}")
            logger.info(f"[市场] 24h涨跌: {market_data.get('change_percent', 0):.2f}%")
            logger.info(
                f"[市场] RSI: {market_data.get('technical', {}).get('rsi', 50):.2f}"
            )
            logger.info(
                "[市场] ATR%: "
                f"{market_data.get('technical', {}).get('atr_percent', 0.02):.2%}"
            )

            # 3. 市场环境检测
            market_state = self.regime_detector.detect(market_data)
            logger.info(
                f"[环境] 市场状态: {market_state.regime.value}, "
                f"置信度: {market_state.confidence:.0%}, "
                f"趋势: {market_state.trend_strength:.2f}"
            )

            current_params = self.param_manager.get_parameters()
            if self._param_applier:
                self._param_applier.apply_adaptive_params(current_params)
            # 4. 获取所有策略信号
            strategy_signals = self.strategy_library.get_all_signals(market_data)
            logger.info(f"[策略] {len(strategy_signals)} 个策略产生信号")
            for s in strategy_signals:
                logger.info(
                    f"  - {s.strategy_type.value}: {s.signal.upper()} "
                    f"(置信度: {s.confidence:.0%}, 原因: {s.reason})"
                )

            # 5. 获取AI融合信号
            logger.info("[AI] 获取融合信号...")
            ai_signal = await self._ai_client.get_signal(market_data)
            ai_signal = SignalProcessor.process(ai_signal)
            logger.info(f"[AI] 原始信号: {ai_signal}")

            # 5.5 HOLD+无持仓快速退出：避免两个"不操作"信号叠加浪费周期
            # 优化：AI=HOLD时仍允许策略层评估，高置信度策略BUY可覆盖AI-HOLD
            fast_exit = False
            if ai_signal == "HOLD":
                position_data_early = (
                    await self._exchange.get_position_with_retry(
                        max_retries=1, retry_delay=0.5
                    )
                    or {}
                )
                if not position_data_early.get("amount", 0) > 0:
                    logger.info("[信号评估] AI=HOLD + 无持仓，继续评估策略信号...")

            # 6. 策略选择（此时还没有持仓数据）
            selected = self.strategy_manager.analyze_and_select(
                market_data,
                {},  # 无持仓
            )
            logger.info(
                f"[选择] {selected.strategy_type}: {selected.signal} "
                f"(置信度: {selected.confidence:.0%})"
            )
            for reason in selected.reasons:
                logger.info(f"  - {reason}")

            # 7. 获取持仓状态（带重试机制）
            position_data = (
                await self._exchange.get_position_with_retry(
                    max_retries=3, retry_delay=1.0
                )
                or {}
            )
            has_position = bool(position_data.get("amount", 0) > 0)
            position_side = position_data.get("side", "")
            is_short_to_close = position_side == "short_to_close"

            if has_position:
                self.position_manager.update_from_exchange(position_data)
                entry_price = position_data.get("entry_price", 0)
                self._remember_position_close_audit_context(
                    side=position_side,
                    entry_price=entry_price,
                    amount=position_data.get("amount", 0),
                    unrealized_pnl=position_data.get("unrealized_pnl", 0),
                    stop_order_id=self.position_manager.stop_order_id or "",
                    stop_price=self.position_manager.last_stop_price,
                )
                if is_short_to_close:
                    logger.warning(f"[持仓] 检测到空单需平仓: {entry_price}")
                else:
                    logger.info(f"[持仓] 有持仓: {entry_price}")
            else:
                # 检测持仓消失（被止损触发了）
                if self._last_position_side:
                    await self._record_position_disappeared()
                # 持仓对账：API返回无持仓但本地仍有持仓状态时，清理本地缓存
                if self.position_manager.has_position():
                    query_failed = self._is_position_query_failed()
                    if query_failed:
                        logger.warning(
                            "[持仓对账] API查询持仓失败，保留本地持仓状态不清理，"
                            "等待下一周期重试"
                        )
                    else:
                        pm = self.position_manager
                        local_pos = pm.position
                        logger.warning(
                            "[持仓对账] API返回无持仓，但本地PositionManager仍有持仓状态，"
                            "清理本地缓存。"
                            f"本地持仓: 方向={local_pos.side if local_pos else 'N/A'}, "
                            f"入场价={pm.entry_price}, "
                            f"止损单ID={pm.stop_order_id or 'N/A'}, "
                            f"止损价={pm.last_stop_price}"
                        )
                        pm.clear_position()
                logger.info("[持仓] 无持仓")

            # 8. 风险状态评估
            # AQ-015 B5 (AQ-010 P0-2): 注入日盈亏口径 —— position_data 来自
            # OKX 持仓查询无 daily_pnl_percent 字段, 原实现回撤恒 0;
            # 从 performance_tracker 当日已平仓盈亏取数注入 (小数口径)。
            risk_position_data = dict(position_data)
            risk_position_data.setdefault(
                "daily_pnl_percent", self._get_daily_closed_pnl_percent()
            )
            risk_state = self.risk_manager.assess_risk(market_data, risk_position_data)
            logger.info(
                f"[风险] 等级: {risk_state.risk_level.value}, "
                f"回撤: {risk_state.current_drawdown:.2%}, "
                f"熔断: {'是' if risk_state.circuit_breaker_active else '否'}"
            )

            if risk_state.circuit_breaker_active:
                logger.warning(f"[风险] 熔断中: {risk_state.circuit_breaker_reason}")
                logger.info("跳过后续交易，等待下一个周期")
                return

            # 9. 规则评估（缓存结果供后续使用）
            perf = self.performance_tracker.get_performance_metrics()
            market_state = self.regime_detector.detect(market_data)
            rule_result = self.rules_engine.evaluate_all(market_state, perf)

            if rule_result["adjustments"]:
                logger.info(
                    f"[规则] 将应用 {len(rule_result['triggered_rules'])} 个规则: "
                    f"{rule_result['triggered_rules']}"
                )
            self._apply_rule_threshold_to_market_data(market_data, rule_result)

            # 将 has_position 传入 market_data 供决策使用
            market_data["has_position"] = has_position
            market_data["position_side"] = position_side

            # 10. 方向冷却检查：止损后避免立即同向开仓
            # 如果冷却期仍在，先检查最终信号方向后再决定是否跳过
            # 冷却计时在决策后检查，避免阻挡反方向开仓
            _in_cooldown = False
            cool_down_elapsed = 0.0
            if not has_position and self._position_close_time > 0:
                import time

                cool_down_elapsed = time.time() - self._position_close_time
                cooldown_seconds = self._get_direction_cooldown_seconds(
                    {}, market_data, self._last_closed_side
                )
                _in_cooldown = cool_down_elapsed < cooldown_seconds
                if _in_cooldown:
                    self._cooldown_metrics["cooldown_triggered_skip"] += 1
                    logger.info(
                        f"[冷却] 方向冷却进行中 ({cool_down_elapsed:.0f}/{cooldown_seconds}s)"
                        f"，上次平仓方向={self._last_closed_side}"
                    )

            # 11. 信号决策
            final_signal = self._make_decision(ai_signal, selected, market_data)

            # 强制平空仓
            if is_short_to_close:
                logger.warning("[决策] 检测到空单，强制平仓")
                final_signal = {
                    "action": "close_short",
                    "reason": "强制平空单",
                    "confidence": 1.0,
                    "strategy": "auto_close_short",
                }

            # 有持仓时的处理
            if has_position and not is_short_to_close:
                if final_signal["action"] == "open":
                    logger.info("[决策] 已有持仓，跳过开仓，更新止损")
                    final_signal = {"action": "skip", "reason": "已有持仓"}

            # 方向冷却二次检查：区分long/short
            # long止损后只冷却long，不影响short开仓；反之亦然
            if _in_cooldown and self._last_closed_side:
                action = final_signal.get("action", "")
                # 确定本次交易的开仓方向
                this_side = None
                if action == "open":
                    this_side = "long"
                elif action == "sell" and self.config.trading.allow_short_selling:
                    this_side = "short"
                if this_side and this_side == self._last_closed_side:
                    cooldown_seconds = self._get_direction_cooldown_seconds(
                        final_signal, market_data, this_side
                    )
                    if cool_down_elapsed >= cooldown_seconds:
                        self._cooldown_metrics["cooldown_high_quality_reentry"] += 1
                        logger.info(
                            f"[冷却] 高质量{this_side}再入场冷却已满足 "
                            f"({cool_down_elapsed:.0f}/{cooldown_seconds}s)"
                        )
                    else:
                        self._cooldown_metrics["cooldown_triggered_skip"] += 1
                        logger.info(
                            f"[冷却] 方向冷却中({this_side})，跳过{this_side}开仓"
                        )
                        # 梦 2026-08-31-profit-long-impl / OC-NEW-8:
                        # 按侧记录 cooldown skipped,便于周期末尾 [side_counter] 一行观察
                        if this_side == "long":
                            self._side_counter["long_cooldown_skipped"] += 1
                        elif this_side == "short":
                            self._side_counter["short_cooldown_skipped"] += 1
                        final_signal = {
                            "action": "skip",
                            "reason": f"方向冷却({this_side})",
                        }
                elif this_side and this_side != self._last_closed_side:
                    cooldown_seconds = self._get_direction_cooldown_seconds(
                        final_signal, market_data, this_side
                    )
                    if cool_down_elapsed >= cooldown_seconds:
                        self._cooldown_metrics["cooldown_allow_opposite"] += 1
                        logger.info(
                            f"[冷却] 冷却方向={self._last_closed_side}，"
                            f"本次方向={this_side}，反方向冷却已满足 "
                            f"({cool_down_elapsed:.0f}/{cooldown_seconds}s)"
                        )
                    else:
                        self._cooldown_metrics["cooldown_triggered_skip"] += 1
                        logger.info(
                            f"[冷却] 反方向机会质量不足或冷却未满足({this_side})，"
                            f"跳过{this_side}开仓"
                        )
                        # 梦 2026-08-31-profit-long-impl / OC-NEW-8: 按侧记录
                        if this_side == "long":
                            self._side_counter["long_cooldown_skipped"] += 1
                        elif this_side == "short":
                            self._side_counter["short_cooldown_skipped"] += 1
                        final_signal = {
                            "action": "skip",
                            "reason": f"方向冷却({this_side})",
                        }

            if final_signal["action"] == "skip":
                self._opportunity_auditor.log_skip(
                    ai_signal=ai_signal,
                    selected=selected,
                    decision=final_signal,
                    market_data=market_data,
                    has_position=has_position,
                )
                # 梦 2026-08-31-profit-long-impl / OC-NEW-8:
                # 按侧记录 skipped(不含 cooldown),便于周期末尾 [side_counter] 切片
                try:
                    this_side_skipped = (
                        str(final_signal.get("metadata", {}).get("gate_side"))
                        if isinstance(final_signal.get("metadata"), dict)
                        else None
                    )
                    reason_str = str(final_signal.get("reason", ""))
                    if "冷却" not in reason_str:
                        if this_side_skipped == "long":
                            self._side_counter["long_skipped"] += 1
                        elif this_side_skipped == "short":
                            self._side_counter["short_skipped"] += 1
                except Exception:  # pragma: no cover - 监控层异常不应影响决策
                    pass
                if has_position and not is_short_to_close:
                    await self._update_stop_loss(
                        current_price, position_data, market_data
                    )
                logger.info("[决策] 跳过交易，等待下一个周期")
                self._emit_side_counter()  # OC-NEW-8: 周期末尾侧计数器
                logger.info("=" * 60)
                return

            # 11. 执行交易（传入缓存的规则结果）
            # P1 修复: 标记交易执行在途 (周期超时软等待, 防硬取消裸仓)
            self._trade_execution_in_progress = True
            try:
                await self._execute_trade(
                    final_signal["action"],
                    current_price,
                    has_position,
                    position_data,
                    market_data,
                    selected_strategy=selected,
                    cached_rule_result=rule_result,
                    decision_metadata=final_signal.get("metadata"),
                    decision_strategy=final_signal.get("strategy"),
                )
            finally:
                self._trade_execution_in_progress = False
            # 梦 2026-08-31-profit-long-impl / OC-NEW-8: 记录开仓 attempts / executed
            try:
                action_attempted = str(final_signal.get("action", ""))
                if action_attempted == "open":
                    self._side_counter["long_attempts"] += 1
                elif (
                    action_attempted == "sell"
                    and self.config.trading.allow_short_selling
                ):
                    self._side_counter["short_attempts"] += 1
                if action_attempted in ("open", "sell", "close", "close_short"):
                    if action_attempted == "open":
                        self._side_counter["long_executed"] += 1
                    elif (
                        action_attempted == "sell" or action_attempted == "close_short"
                    ):
                        self._side_counter["short_executed"] += 1
            except Exception:  # pragma: no cover - 监控层异常不应影响决策
                pass
            # 检测到空单平仓后，跳过后续所有交易，等待下一个周期
            if final_signal.get("action") == "close_short":
                logger.warning("[决策] 空单已平仓，跳过后续交易，等待下一个周期")
                self._emit_side_counter()  # OC-NEW-8: 周期末尾侧计数器
                logger.info("=" * 60)
                return
        except Exception as e:
            logger.error(f"[周期] 执行出错: {e}")
            logger.exception("详细错误:")
            return

        self._emit_side_counter()  # OC-NEW-8: 周期末尾侧计数器
        logger.info("[周期] 完成")
        logger.info("=" * 60)

    async def _record_position_disappeared(self) -> None:
        """记录持仓消失后的方向和盈亏质量，用于同向再入场冷却。"""
        import time

        self._position_close_time = time.time()
        self._last_closed_side = self._last_position_side
        self._last_close_was_profitable = self._last_position_unrealized_pnl > 0
        self._last_close_pnl_percent = self._estimate_last_close_pnl_percent()

        # dream C2: 平仓审计 → 学习闭环补记（用真实离场价补记 close_trade）
        close_info = await self._log_disappeared_position_close_event()
        if close_info and close_info.get("handled"):
            # 持仓查询失败时，estimated 离场价不可信，跳过补记，
            # 避免把仍可能存在的仓位按错误止损价写入学习闭环。
            # confirmed 仅允许 exact_algo_id 匹配补记：
            # 模糊价格匹配可能命中不相关历史算法单，查询失败时不补记。
            query_failed = self._is_position_query_failed()
            unreliable_close_info = (
                close_info.get("close_type") != "confirmed"
                or close_info.get("match_strategy") != "exact_algo_id"
            )
            if query_failed and unreliable_close_info:
                logger.warning(
                    "[学习] 平仓补记跳过：持仓查询失败且离场证据不足 "
                    f"(close_type={close_info.get('close_type')}, "
                    f"match_strategy={close_info.get('match_strategy')})"
                )
            else:
                self._backfill_close_in_tracker(close_info)

        logger.info(
            f"[持仓] 无持仓 (上次方向={self._last_position_side}, "
            f"浮动盈亏={self._last_position_unrealized_pnl:.4f}, "
            f"收益率={self._last_close_pnl_percent:.4%}, "
            f"盈利={self._last_close_was_profitable})，方向冷却已启动"
        )
        self._last_position_side = ""

    def _estimate_last_close_pnl_percent(self) -> float:
        """根据最后持仓上下文估算上一笔平仓收益率。"""
        entry_price = self._position_close_audit_context.entry_price
        amount = self._position_close_audit_context.amount
        if entry_price > 0 and amount > 0:
            return self._last_position_unrealized_pnl / (entry_price * amount)
        if abs(self._last_position_unrealized_pnl) <= 1:
            return self._last_position_unrealized_pnl
        return 0.0

    def _remember_position_close_audit_context(
        self,
        side: str,
        entry_price: Any,
        amount: Any,
        unrealized_pnl: Any = 0.0,
        stop_order_id: str = "",
        stop_price: Any = 0.0,
        take_profit_order_id: str = "",
        take_profit_price: Any = 0.0,
    ) -> None:
        """保存最近持仓上下文，供下一轮持仓消失审计使用。"""
        self._last_position_side = side
        self._last_position_unrealized_pnl = extract_float(unrealized_pnl)
        self._position_close_audit_context.remember(
            side=side,
            entry_price=entry_price,
            amount=amount,
            unrealized_pnl=unrealized_pnl,
            stop_order_id=stop_order_id,
            stop_price=stop_price,
            take_profit_order_id=take_profit_order_id,
            take_profit_price=take_profit_price,
        )

    def _refresh_close_audit_stop(
        self, stop_order_id: Optional[str], stop_price: float
    ) -> None:
        """止损单更新成功后同步 position_close_audit_context 中的最新 algoId/价格。

        根因：智能止损每次 [止损-智能] 执行更新 都会取消旧算法单+创建新算法单，
        但 context 中的 stop_order_id 仅在建仓时设置一次，导致持仓意外消失时 audit
        拿到的是已被取消的旧 ID，永远 algo_history_not_found。
        仅在仍可识别持仓时刷新，避免误写到平仓后的 context。
        """
        if not stop_order_id:
            return
        ctx = self._position_close_audit_context
        if not ctx.entry_price or not ctx.side:
            return
        self._remember_position_close_audit_context(
            side=ctx.side,
            entry_price=ctx.entry_price,
            amount=ctx.amount,
            unrealized_pnl=ctx.unrealized_pnl,
            stop_order_id=str(stop_order_id),
            stop_price=stop_price,
            take_profit_order_id=ctx.take_profit_order_id,
            take_profit_price=ctx.take_profit_price,
        )

    def _refresh_close_audit_take_profit(
        self, take_profit_order_id: str, take_profit_price: float
    ) -> None:
        """止盈单创建成功后同步平仓审计上下文中的止盈 algoId/价格。

        2026-09-20 loss-structure-fix / R5: 持仓消失审计此前只追踪止损单，
        止盈触发平仓永远"推断"且按止损价估算 PnL。
        """
        if not take_profit_order_id:
            return
        ctx = self._position_close_audit_context
        if not ctx.entry_price or not ctx.side:
            return
        self._remember_position_close_audit_context(
            side=ctx.side,
            entry_price=ctx.entry_price,
            amount=ctx.amount,
            unrealized_pnl=ctx.unrealized_pnl,
            stop_order_id=ctx.stop_order_id,
            stop_price=ctx.stop_price,
            take_profit_order_id=str(take_profit_order_id),
            take_profit_price=take_profit_price,
        )

    async def _log_disappeared_position_close_event(self) -> Optional[Dict[str, Any]]:
        """查询算法单历史并记录止损/止盈触发导致的平仓事件。

        dream C2: 返回审计解析结果，供学习闭环补记 close_trade。
        """
        symbol = (
            getattr(self._exchange, "symbol", self.config.exchange.symbol)
            if self._exchange is not None
            else self.config.exchange.symbol
        )
        return await self._position_close_auditor.log_disappeared_position_close_event(
            self._exchange, symbol
        )

    def _backfill_close_in_tracker(self, close_info: Dict[str, Any]) -> None:
        """dream C2: 用审计解析出的离场价补记 performance_tracker.close_trade。

        成功则用真实 pnl 覆盖过期浮盈快照，并触发策略权重更新；
        任何异常都不影响冷却写入主流程。
        """
        try:
            exit_price = float(close_info.get("exit_price", 0.0) or 0.0)
            if exit_price <= 0:
                logger.warning("[学习] 平仓补记跳过：离场价无效")
                return
            closed = self.performance_tracker.close_trade(
                exit_time=datetime.now(timezone.utc).isoformat(),
                exit_price=exit_price,
                reason=f"disappeared_{close_info.get('close_type', 'unknown')}",
            )
            if closed is not None and closed.pnl_percent is not None:
                self._last_close_pnl_percent = float(closed.pnl_percent)
                self._last_close_was_profitable = self._last_close_pnl_percent > 0
                self._update_strategy_weights(closed)
                # AQ-015 B5 (AQ-010 P0-2): 熔断接线 —— 持仓消失补记的真实
                # 盈亏喂入风控委托链 record_trade_result (小数口径)
                self._feed_trade_result_to_risk_manager(
                    self._last_close_pnl_percent
                )
                logger.info(
                    "[学习] 平仓补记成功: side=%s close_type=%s quality=%s pnl=%.4f%%",
                    close_info.get("side"),
                    close_info.get("close_type"),
                    close_info.get("quality"),
                    self._last_close_pnl_percent,
                )
            else:
                logger.warning("[学习] 无待平仓记录可补记(可能已记录或未开仓)")
        except Exception as e:
            logger.warning(f"[学习] 平仓补记失败(不影响冷却主流程): {e}")

    def _feed_trade_result_to_risk_manager(self, pnl_percent: float) -> None:
        """AQ-015 B5 (AQ-010 P0-2): 把真实平仓盈亏喂入熔断链路。

        口径: 小数 (-0.04 即 -4%), 与 performance_tracker.close_trade 的
        pnl_percent 一致 (AQ-011 对齐: 百分数口径 -4.0 与小数口径 -0.04
        不可混用, 以 R8 断言口径为准); 喂入失败不影响主流程。

        Args:
            pnl_percent: 已对账的真实平仓收益率 (小数)
        """
        try:
            self.risk_manager.record_trade_result(
                {
                    "pnl_percent": pnl_percent,
                    "outcome": "loss" if pnl_percent < 0 else "win",
                }
            )
            logger.info(
                f"[熔断] 已喂入交易结果至风控链路: pnl={pnl_percent:.4f}"
            )
        except Exception as e:
            logger.warning(f"[熔断] 喂入交易结果失败 (不影响主流程): {e}")

    def _get_daily_closed_pnl_percent(self) -> float:
        """AQ-015 B5: 当日已实现收益率 (performance_tracker 当日平仓求和)。

        从 performance_tracker 的平仓记录取数 (UTC 日界), 无当日记录时
        返回 0.0; 口径为小数 (与 TradeRecord.pnl_percent 一致)。供
        assess_risk 的 daily_pnl_percent 输入注入, 使风险日志回撤不再恒 0。

        Returns:
            当日已平仓收益率之和 (小数)
        """
        try:
            today = datetime.now(timezone.utc).date()
            total = 0.0
            for trade in self.performance_tracker._trades:  # noqa: SLF001
                if not trade.exit_time or trade.pnl_percent is None:
                    continue
                exit_date = datetime.fromisoformat(trade.exit_time).date()
                if exit_date == today:
                    total += float(trade.pnl_percent)
            return total
        except Exception as e:
            logger.warning(f"[熔断] 日盈亏取数失败 (降级为 0): {e}")
            return 0.0

    def _find_close_algo_history(self, history: Any) -> Optional[Dict[str, Any]]:
        """从算法单历史中找到最近一次止损/止盈触发记录。"""
        return self._position_close_auditor.find_close_algo_history(history)

    def _log_inferred_position_close_event(self, reason: str) -> None:
        """算法单历史暂不可用时，至少记录一条可追踪的推断平仓日志。"""
        self._position_close_auditor.log_inferred_position_close_event(reason)

    def _is_position_query_failed(self) -> bool:
        """检查最近一次 get_position_with_retry 是否因 API 异常而失败。"""
        if self._exchange is None:
            return False
        return getattr(self._exchange, "last_query_failed", False)

    def _calculate_close_pnl_percent(self, exit_price: float) -> float:
        """根据最后持仓上下文估算平仓收益率。"""
        return self._position_close_auditor.calculate_close_pnl_percent(exit_price)

    def get_cooldown_metrics(self) -> Dict[str, int]:
        """返回方向冷却相关的决策指标快照。"""
        return dict(self._cooldown_metrics)

    def get_side_counter(self) -> Dict[str, int]:
        """返回按侧切片计数器的快照 (梦 2026-08-31-profit-long-impl / OC-NEW-8)。"""
        return dict(self._side_counter)

    def _emit_side_counter(self) -> None:
        """在周期末尾标准化输出长/短 attempts / skipped / cooldown 计数 (OC-NEW-8)。

        设计: 仅写一行 logger.info, 格式固定包含 8 个键,
        便于运维脚本按周期切片做侧失衡检测.
        """
        counter = self._side_counter
        logger.info(
            "[side_counter] long_attempts=%d short_attempts=%d "
            "long_skipped=%d short_skipped=%d "
            "long_cooldown_skipped=%d short_cooldown_skipped=%d "
            "long_executed=%d short_executed=%d",
            counter["long_attempts"],
            counter["short_attempts"],
            counter["long_skipped"],
            counter["short_skipped"],
            counter["long_cooldown_skipped"],
            counter["short_cooldown_skipped"],
            counter["long_executed"],
            counter["short_executed"],
        )

    @staticmethod
    def _extract_float(value: Any, default: float = 0.0) -> float:
        return extract_float(value, default)

    def _get_direction_cooldown_seconds(
        self,
        final_signal: Dict[str, Any],
        market_data: Dict[str, Any],
        side: str,
    ) -> int:
        """按上一笔结果和本次机会质量计算同向冷却时间。"""
        full_cooldown_seconds = 1800
        medium_cooldown_seconds = 600
        short_cooldown_seconds = 300
        breakeven_loss_threshold = -0.001

        if not final_signal:
            self._cooldown_metrics["cooldown_full_cooldown"] += 1
            return full_cooldown_seconds

        if side == "long" and bool(market_data.get("is_high_risk", False)):
            self._cooldown_metrics["cooldown_full_cooldown"] += 1
            return full_cooldown_seconds

        confidence = final_signal.get("confidence", 0)
        risk_reward_ratio = (
            market_data.get("short_risk_reward_ratio", 0)
            if side == "short"
            else market_data.get("risk_reward_ratio", 0)
        )
        try:
            confidence_value = float(confidence)
            risk_reward_value = float(risk_reward_ratio)
        except (TypeError, ValueError):
            self._cooldown_metrics["cooldown_full_cooldown"] += 1
            return full_cooldown_seconds

        is_high_quality = confidence_value >= 0.70 and risk_reward_value >= 2.0
        is_opposite_direction = bool(
            self._last_closed_side and side != self._last_closed_side
        )
        if is_opposite_direction and is_high_quality:
            self._cooldown_metrics["cooldown_short_cooldown"] += 1
            return short_cooldown_seconds

        if not self._last_close_was_profitable:
            if (
                self._last_close_pnl_percent >= breakeven_loss_threshold
                and is_high_quality
            ):
                self._cooldown_metrics["cooldown_medium_cooldown"] += 1
                return medium_cooldown_seconds
            self._cooldown_metrics["cooldown_full_cooldown"] += 1
            return full_cooldown_seconds

        if is_high_quality:
            self._cooldown_metrics["cooldown_short_cooldown"] += 1
            return short_cooldown_seconds

        self._cooldown_metrics["cooldown_full_cooldown"] += 1
        return full_cooldown_seconds

    def _make_decision(
        self,
        ai_signal: str,
        selected: Any,
        market_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """综合决策"""
        if self._decision_engine is None:
            return {
                "action": "skip",
                "reason": "engine_not_initialized",
                "confidence": 0,
                "strategy": "none",
            }
        return self._decision_engine.make_decision(ai_signal, selected, market_data)

    def _apply_rule_threshold_to_market_data(
        self, market_data: Dict[str, Any], rule_result: Dict[str, Any]
    ) -> None:
        """将规则引擎阈值写入本周期最终决策门禁。

        dream 2026-09-16-loss-root-cause / R2: 规则只能收紧门禁(提高阈值),
        不能放松到抛硬币 (0.50) 以下; 也不能提到无法交易 (0.90) 以上。
        证据: 2026-09-13 VolatilityRule 把门禁降到 40%, 42.6% 置信度信号
        通过开仓亏损 -0.80%。
        """
        adjustments = rule_result.get("adjustments", {}) if rule_result else {}
        fusion_threshold = adjustments.get("fusion_threshold")
        if isinstance(fusion_threshold, (int, float)):
            clamped = min(
                max(float(fusion_threshold), MIN_TRADE_CONFIDENCE_FLOOR),
                RULE_FUSION_THRESHOLD_MAX,
            )
            if clamped != float(fusion_threshold):
                logger.warning(
                    f"[规则] 门禁 {fusion_threshold:.0%} 超出安全区间 "
                    f"[{MIN_TRADE_CONFIDENCE_FLOOR:.0%}, {RULE_FUSION_THRESHOLD_MAX:.0%}], "
                    f"截断为 {clamped:.0%}"
                )
            market_data["min_trade_confidence"] = clamped
            logger.info(f"[规则] 本周期交易置信度门禁: {clamped:.0%}")

    async def _execute_trade(
        self,
        action: str,
        current_price: float,
        has_position: bool,
        position_data: Dict[str, Any],
        market_data: Dict[str, Any],
        selected_strategy: Optional[Any] = None,
        cached_rule_result: Optional[Dict[str, Any]] = None,
        decision_metadata: Optional[Dict[str, Any]] = None,
        decision_strategy: Optional[Any] = None,
    ) -> None:
        """执行交易"""
        logger.info(f"[执行] {action}: {current_price}")

        if action in ["open", "sell", "close", "close_short", "reduce"]:
            live_allowed, reason = self.config.check_live_trading_preconditions()
            if not live_allowed:
                logger.warning(f"[实盘闸门] 拒绝交易动作 {action}: {reason}")
                record_live_guard_block()
                return

        # 获取交易参数
        params = self.param_manager.get_parameters()

        # === P3: 获取规则引擎的调整（优先使用缓存） ===
        rule_adjustments = {}
        if cached_rule_result and cached_rule_result.get("adjustments"):
            rule_adjustments = cached_rule_result["adjustments"]
            logger.info(
                f"[规则] 使用缓存结果: 触发 {len(cached_rule_result.get('triggered_rules', []))} 个规则: "
                f"{cached_rule_result.get('triggered_rules', [])}"
            )
        else:
            perf = self.performance_tracker.get_performance_metrics()
            market_state = self.regime_detector.detect(market_data)
            rule_result = self.rules_engine.evaluate_all(market_state, perf)

            if rule_result["adjustments"]:
                rule_adjustments = rule_result["adjustments"]
                logger.info(
                    f"[规则] 触发 {len(rule_result['triggered_rules'])} 个规则: "
                    f"{rule_result['triggered_rules']}"
                )
            # 应用规则调整到参数
            self.param_manager.config.apply_adjustments(rule_adjustments)

        # 应用风险控制（传入规则调整）
        # action=reduce 开仓时按做多计算止损，传入 side="buy"
        side_for_params = "buy" if action == "reduce" else action
        risk_params = self.risk_manager.calculate_trade_params(
            {
                "side": side_for_params,
                "price": current_price,
                "entry_price": current_price,
            },
            market_data,
            risk_score=0.5,
            rule_adjustments=rule_adjustments,
        )

        if action == "skip":
            if has_position:
                logger.info("[执行] HOLD信号 + 有持仓 -> 更新止损")
                await self._update_stop_loss(current_price, position_data, market_data)
            return

        if action == "reduce":
            if has_position:
                amount = position_data.get("amount", 0)
                if amount > 0:
                    position_side = position_data.get("side", "long")
                    entry_price = position_data.get("entry_price", current_price)
                    reduce_amount = amount * 0.5
                    order_side = "sell" if position_side == "long" else "buy"
                    if reduce_amount < 0.01:
                        logger.warning(
                            f"[执行] 降低仓位: {reduce_amount} < 最小交易量0.01，跳过降低仓位操作"
                        )
                    else:
                        logger.info(
                            f"[执行] 降低仓位: 平仓50% = {reduce_amount}, 方向={order_side}"
                        )
                        order_id = await self._exchange.create_order(
                            symbol=self._exchange.symbol,
                            side=order_side,
                            amount=reduce_amount,
                        )
                        if not order_id:
                            logger.error("[执行] 降低仓位订单失败，跳过状态更新")
                        else:
                            new_amount = amount - reduce_amount
                            if new_amount > 0:
                                self.position_manager.update_position(
                                    amount=new_amount,
                                    entry_price=entry_price,
                                    symbol=self._exchange.symbol,
                                    side=position_side,
                                )
            else:
                logger.info("[执行] 安全模式: 无持仓 → 跳过（reduce 无仓可降）")
            # 有持仓时，即使跳过降低仓位，也应该更新止损
            if has_position:
                await self._update_stop_loss(current_price, position_data, market_data)
            return

        # 类型断言
        assert self._exchange is not None, "Exchange client not initialized"
        # 开仓操作: action = "open" (做多) 或 action = "sell" (做空)
        if action in ["open", "sell"]:
            if has_position:
                logger.info("[执行] 已有持仓，跳过开仓")
                return

            # 获取持仓方向 (基于 allow_short_selling 和信号)
            # action = "open" 表示做多, action = "sell" 表示做空
            if action == "sell" and self.config.trading.allow_short_selling:
                position_side = "short"
            else:
                position_side = "long"  # 默认做多

            logger.info(f"[执行] 开仓: 方向={position_side}, 价格={current_price}")
            logger.info(f"[执行] 止损: {risk_params.get('stop_loss_price', '未设置')}")
            logger.info(f"[执行] 仓位: {risk_params.get('suggested_position', '默认')}")

            risk_gate = getattr(self.risk_manager, "can_open_position", None)
            if callable(risk_gate):
                risk_position_data = self._build_risk_gate_position_data(
                    position_data, risk_params
                )
                can_open, block_reason = risk_gate(market_data, risk_position_data)
                if not can_open:
                    logger.warning(f"[风险闸门] 拒绝开仓: {block_reason}")
                    return

            # 调用交易所API开仓
            symbol = self._exchange.symbol
            suggested_fraction = risk_params.get("suggested_position", 0.1)
            # 2026-09-20 loss-structure-fix / R4: 仓位不再硬编码最小张数。
            # suggested_position 是"账户容量比例"(0.05~0.1)，旧实现把它当
            # 张数再 min(0.01)，仓位决策恒为最小张数 (死代码)。
            amount = await self._calculate_open_amount(
                float(suggested_fraction or 0.1), current_price
            )
            stop_loss_price = risk_params.get("stop_loss_price")

            # 下市价单开仓 (根据 position_side 决定买入还是卖出)
            order_side = "buy" if position_side == "long" else "sell"

            fill = await self._create_confirmed_market_order(
                symbol=symbol,
                side=order_side,
                amount=amount,
                current_price=current_price,
                intent=OrderIntent.OPEN,
                position_side=position_side,
            )

            # P0: 验证订单是否创建成功
            if not fill:
                logger.error("[执行] 开仓订单未确认成交！" "尝试重新获取持仓状态验证")
                await self._verify_and_recover_position()
                return
            order_id = fill["order_id"]
            filled_amount = fill["amount"]
            entry_price = fill["average_price"]

            # === P1: 记录开仓（学习闭环开始） ===
            # dream 2026-09-16-loss-root-cause / R4: 记录 AI 信号来源与实际
            # 决策策略名, 修复在线学习永远更新 "unknown"、策略权重永不命中的问题。
            market_state = self.regime_detector.detect(market_data)
            confidence = selected_strategy.confidence if selected_strategy else 0.5
            signal_provider = self._resolve_ai_provider_label()
            strategy_name = self._normalize_strategy_name(decision_strategy)
            if not strategy_name and selected_strategy is not None:
                strategy_name = self._normalize_strategy_name(
                    getattr(selected_strategy, "strategy_type", None)
                )
            self.performance_tracker.record_trade(
                entry_time=datetime.now(timezone.utc).isoformat(),
                entry_price=entry_price,
                side=order_side,
                confidence=confidence,
                signal_type=order_side,
                market_regime=market_state.regime.value,
                used_threshold=params.get("fusion_threshold", 0.5),
                used_stop_loss=risk_params.get("stop_loss_percent", 0.005),
                metadata=decision_metadata,
                signal_provider=signal_provider,
                strategy_name=strategy_name,
            )
            logger.info(
                f"[学习] 已记录开仓信号 (provider={signal_provider}, "
                f"strategy={strategy_name or 'unknown'})，用于后续学习"
            )

            # 开仓成功后，更新持仓信息 (支持做多和做空)
            self.position_manager.update_position(
                amount=filled_amount,
                entry_price=entry_price,
                symbol=symbol,
                side=position_side,
            )
            # 锁定开仓时使用的动态止损百分比（来自规则引擎），
            # 防止下一周期被全局 stop_loss_percent 立即收紧
            dyn_pct = risk_params.get("stop_loss_percent")
            if (
                dyn_pct is None
                and stop_loss_price
                and entry_price > 0
                and position_side == "long"
                and stop_loss_price < entry_price
            ):
                dyn_pct = (entry_price - stop_loss_price) / entry_price
            self.position_manager.set_entry_dynamic_stop_loss_percent(dyn_pct)
            self._remember_position_close_audit_context(
                side=position_side,
                entry_price=entry_price,
                amount=filled_amount,
            )
            logger.info(f"[执行] 开仓订单已提交: {order_id}")

            # 如果有止损价，设置止损单（带重试机制）
            if stop_loss_price:
                stop_order_id = await self._create_stop_loss_with_retry(
                    amount=filled_amount,
                    stop_price=stop_loss_price,
                    current_price=current_price,
                    position_side=position_side,
                    max_retries=3,
                )
                if stop_order_id:
                    self.position_manager.set_stop_order(stop_order_id, stop_loss_price)
                    self._remember_position_close_audit_context(
                        side=position_side,
                        entry_price=entry_price,
                        amount=filled_amount,
                        stop_order_id=stop_order_id,
                        stop_price=stop_loss_price,
                    )
                    logger.info(f"[执行] 止损单已设置: {stop_loss_price}")
                    await self._maybe_create_take_profit_order(
                        position_side=position_side,
                        amount=filled_amount,
                        entry_price=entry_price,
                        symbol=symbol,
                        market_data=market_data,
                        stop_loss_price=stop_loss_price,
                    )
                else:
                    logger.warning("[执行] 止损单创建失败")
                    await self._close_position_without_stop_loss(
                        position_side=position_side,
                        amount=filled_amount,
                        current_price=current_price,
                    )
        elif action in ["close", "close_short"]:
            if not has_position:
                logger.info("[执行] 无持仓，跳过平仓")
                return

            # 平仓前先取消现有止损单
            await self._cancel_stop_loss_before_close(position_data)

            # 平仓
            logger.info(f"[执行] 平仓: 价格={current_price}")

            # === P1: 记录平仓（学习闭环完成） ===
            closed_trade = self.performance_tracker.close_trade(
                exit_time=datetime.now(timezone.utc).isoformat(),
                exit_price=current_price,
                reason="signal_close",
            )
            if closed_trade:
                if closed_trade.pnl_percent is not None:
                    self._last_close_pnl_percent = float(closed_trade.pnl_percent)
                    self._last_close_was_profitable = self._last_close_pnl_percent > 0
                    # AQ-015 B5 (AQ-010 P0-2): 熔断接线 —— 信号平仓落库的
                    # 真实盈亏喂入风控委托链 record_trade_result (小数口径)
                    self._feed_trade_result_to_risk_manager(
                        self._last_close_pnl_percent
                    )
                self._update_strategy_weights(closed_trade)
                logger.info(
                    f"[学习] 平仓完成: 结果={closed_trade.outcome.value}, "
                    f"PnL={closed_trade.pnl_percent:.2%}%"
                )
            else:
                logger.warning("[学习] 无待平仓记录")

            # 调用交易所API平仓
            # 根据持仓方向决定平仓方式：做空持仓用"buy"平，做多用"sell"平
            symbol = self._exchange.symbol
            amount = position_data.get("amount", 0.01)
            position_side = position_data.get("side", "long")

            # 平仓方向：根据持仓类型决定
            if position_side in ["short", "short_to_close"]:
                # 平空单 = 买入
                logger.info(f"[执行] 平空单(买入): 价格={current_price}")
                close_side = "buy"
            else:
                # 平多单 = 卖出
                logger.info(f"[执行] 平多单(卖出): 价格={current_price}")
                close_side = "sell"

            fill = await self._create_confirmed_market_order(
                symbol=symbol,
                side=close_side,
                amount=amount,
                current_price=current_price,
                intent=OrderIntent.CLOSE,
                position_side=position_side,
            )
            # P0: 验证订单是否创建成功
            if not fill:
                logger.error(
                    f"[执行] 平{position_side}单订单创建失败！尝试重新获取持仓状态验证"
                )
                await self._verify_and_recover_position()
                return
            order_id = fill["order_id"]
            self._position_close_audit_context.mark_active_close(str(order_id))
            self.position_manager.clear_position()
            logger.info(f"[执行] 平仓订单已提交: {order_id}")

        logger.info("[执行] 完成")

    def _build_risk_gate_position_data(
        self, position_data: Dict[str, Any], risk_params: Dict[str, Any]
    ) -> Dict[str, Any]:
        """构造风控闸门上下文，包含本次计划仓位。"""
        risk_position_data = dict(position_data)
        if "position_percent" not in risk_position_data:
            suggested_position = risk_params.get("suggested_position")
            try:
                if suggested_position is not None:
                    risk_position_data["position_percent"] = float(suggested_position)
            except (TypeError, ValueError):
                pass
        return risk_position_data

    async def _create_confirmed_market_order(
        self,
        symbol: str,
        side: str,
        amount: float,
        current_price: float,
        intent: OrderIntent = OrderIntent.OPEN,
        position_side: str = "",
    ) -> Optional[Dict[str, Any]]:
        """提交市价单并确认真实成交数量和均价。"""
        assert self._exchange is not None, "Exchange client not initialized"
        result = None
        create_confirmed = getattr(
            self._exchange, "create_confirmed_market_order", None
        )
        if callable(create_confirmed):
            result = await create_confirmed(
                symbol,
                side,
                amount,
                intent,
                position_side,
            )
        else:
            create_with_status = getattr(
                self._exchange, "create_order_with_status", None
            )
            if callable(create_with_status):
                kwargs = {
                    "symbol": symbol,
                    "side": side,
                    "amount": amount,
                    "order_type": "market",
                }
                if _supports_order_intent(create_with_status):
                    kwargs["intent"] = intent
                    kwargs["position_side"] = position_side
                result = await create_with_status(**kwargs)
            else:
                create_order = self._exchange.create_order
                kwargs = {
                    "symbol": symbol,
                    "side": side,
                    "amount": amount,
                    "order_type": "market",
                }
                if _supports_order_intent(create_order):
                    kwargs["intent"] = intent
                    kwargs["position_side"] = position_side
                order_id = await create_order(**kwargs)
                if not order_id:
                    return None
                get_status = getattr(self._exchange, "get_order_status", None)
                if callable(get_status):
                    result = await get_status(order_id, symbol)
                else:
                    return {
                        "order_id": str(order_id),
                        "amount": amount,
                        "average_price": current_price,
                    }

        order_id = str(getattr(result, "order_id", "") or "")
        if order_id and not getattr(result, "is_success", False):
            get_status = getattr(self._exchange, "get_order_status", None)
            if callable(get_status):
                result = await get_status(order_id, symbol)

        order_id = str(getattr(result, "order_id", "") or "")
        filled_amount = float(getattr(result, "filled_amount", 0.0) or 0.0)
        average_price = float(getattr(result, "average_price", 0.0) or 0.0)
        if not order_id or filled_amount <= 0:
            logger.error(
                f"[订单确认] 市价单未确认成交: "
                f"order_id={order_id or 'N/A'}, "
                f"side={side}, requested={amount}"
            )
            return None
        if average_price <= 0:
            average_price = current_price
        return {
            "order_id": order_id,
            "amount": filled_amount,
            "average_price": average_price,
        }

    async def _maybe_create_take_profit_order(
        self,
        position_side: str,
        amount: float,
        entry_price: float,
        symbol: str,
        market_data: Optional[Dict[str, Any]] = None,
        stop_loss_price: Optional[float] = None,
    ) -> None:
        """按最小名义金额门槛创建止盈单。

        Args:
            stop_loss_price: 本次开仓锁定的止损价。用于强制止盈订单 R/R 下限
                (dream C1)，为 None 时跳过 R/R 校验。
        """
        if self._exchange is None or self._take_profit_calculator is None:
            return

        (
            take_profit_amount,
            full_amount_fallback,
        ) = self._calculate_take_profit_order_amount(amount)
        notional = self._calculate_notional_usdt(take_profit_amount, entry_price)
        min_notional = self.config.stop_loss.take_profit_min_notional
        if min_notional > 0 and notional < min_notional:
            logger.info(
                "[止盈保护] 名义金额过小，跳过止盈单: "
                f"notional={notional:.4f} < threshold={min_notional:.4f}"
            )
            return

        take_profit_price = self._take_profit_calculator.calculate(
            entry_price, position_side, market_data
        )
        if full_amount_fallback:
            take_profit_price = self._adjust_full_amount_take_profit_price(
                entry_price, take_profit_price, position_side
            )
        if take_profit_price <= 0:
            logger.warning("[止盈保护] 止盈价无效，跳过止盈单")
            return

        # C1: 强制止盈订单 R/R 下限（防止 TP 距离 < SL 距离的结构性亏损，根因 R1）
        # P2: 外扩目标受 k×ATR / 结构位 cap 约束（防止低波动市 TP 拉到 6×ATR 不可达，根因 R2）
        take_profit_price = self._enforce_take_profit_rr_floor(
            entry_price, take_profit_price, position_side, stop_loss_price, market_data
        )

        close_side = "buy" if position_side == "short" else "sell"
        create_take_profit = getattr(self._exchange, "create_take_profit", None)
        if not callable(create_take_profit):
            logger.warning("[止盈保护] 交易所客户端不支持止盈单，跳过")
            return

        try:
            result = await create_take_profit(
                symbol=symbol,
                side=close_side,
                amount=take_profit_amount,
                take_profit_price=take_profit_price,
            )
        except Exception as e:
            logger.warning(f"[止盈保护] 创建止盈单失败: {e}")
            return

        order_id = ""
        if isinstance(result, str):
            order_id = result
        else:
            is_success = getattr(result, "is_success", True)
            if not is_success:
                logger.warning("[止盈保护] 止盈单未成功创建")
                return
            order_id = str(getattr(result, "order_id", "") or "")

        if not order_id:
            logger.warning("[止盈保护] 止盈单ID为空，跳过记录")
            return

        self.position_manager.set_take_profit_order(order_id, take_profit_price)
        self._refresh_close_audit_take_profit(order_id, take_profit_price)
        logger.info(
            f"[止盈保护] 止盈单已设置: id={order_id}, "
            f"price={take_profit_price:.4f}, "
            f"amount={take_profit_amount:.4f}/{amount:.4f}, "
            f"notional={notional:.4f}"
        )

    def _enforce_take_profit_rr_floor(
        self,
        entry_price: float,
        take_profit_price: float,
        position_side: str,
        stop_loss_price: Optional[float],
        market_data: Optional[Dict[str, Any]] = None,
    ) -> float:
        """强制止盈订单 R/R 下限（dream C1，根因 R1），并受波动率/结构位 cap 约束（P2，根因 R2）。

        C1: 若最终止盈距离 < 止损距离 × take_profit_min_rr_ratio，把止盈价向外扩到满足下限，
        避免挂单出现 "止盈距离 < 止损距离" 的结构性亏损。
        P2: 外扩目标不再无上限——取 min(RR下限目标, k×ATR, 结构位距离)。
        低波动市 (ATR 远小于 SL 距离) 时把外扩目标收回到可达位置，
        避免把 0.3% 的自然止盈拉到 6×ATR 导致利润无法兑现。
        ratio<=0 或无止损价时保持原价（等同现状）；market_data=None 时保持 C1 原行为。
        """
        ratio = self.config.stop_loss.take_profit_min_rr_ratio
        if ratio <= 0:
            return take_profit_price
        if stop_loss_price is None or stop_loss_price <= 0:
            logger.debug("[止盈保护] 无止损价，跳过R/R下限校验")
            return take_profit_price

        if position_side == "short":
            sl_dist = stop_loss_price - entry_price
            tp_dist = entry_price - take_profit_price
        else:
            sl_dist = entry_price - stop_loss_price
            tp_dist = take_profit_price - entry_price

        if sl_dist <= 0 or tp_dist <= 0:
            return take_profit_price

        min_tp_dist = sl_dist * ratio
        if tp_dist >= min_tp_dist:
            return take_profit_price

        # P2: cap 外扩目标（k×ATR + 结构位），低波动市保留可达止盈
        target_dist = min_tp_dist
        cap_sources: List[str] = []
        atr_cap = self._atr_tp_cap_dist(entry_price, position_side, market_data)
        if atr_cap is not None:
            target_dist = min(target_dist, atr_cap)
            cap_sources.append(f"atr={atr_cap:.4f}")
        structural_cap = self._structural_tp_cap_dist(
            entry_price, position_side, market_data
        )
        if structural_cap is not None:
            target_dist = min(target_dist, structural_cap)
            cap_sources.append(f"structural={structural_cap:.4f}")

        if target_dist <= tp_dist:
            # cap 比当前 TP 距离还近：保留已达成的自然止盈，不外扩
            logger.info(
                "[止盈保护] R/R外扩被cap收回(保留原TP): side=%s entry=%.4f "
                "tp_dist=%.4f caps=[%s] new_target=%.4f",
                position_side,
                entry_price,
                tp_dist,
                ", ".join(cap_sources) or "none",
                target_dist,
            )
            return take_profit_price

        new_price = (
            entry_price - target_dist
            if position_side == "short"
            else entry_price + target_dist
        )
        logger.info(
            "[止盈保护] R/R下限外扩止盈: side=%s entry=%.4f "
            "old_tp=%.4f(R/R=%.2f) new_tp=%.4f(目标R/R≥%.2f) sl_dist=%.4f caps=[%s]",
            position_side,
            entry_price,
            take_profit_price,
            tp_dist / sl_dist,
            new_price,
            ratio,
            sl_dist,
            ", ".join(cap_sources) or "none",
        )
        return new_price

    @staticmethod
    def _as_positive_float(value: Any) -> Optional[float]:
        """把任意值安全转为正有限 float，失败返回 None。"""
        try:
            f = float(value)
        except (TypeError, ValueError):
            return None
        if f != f or f <= 0 or f in (float("inf"), float("-inf")):
            return None
        return f

    def _atr_tp_cap_dist(
        self,
        entry_price: float,
        position_side: str,
        market_data: Optional[Dict[str, Any]],
    ) -> Optional[float]:
        """波动率 cap：外扩后 TP 距离不超过 k×ATR。

        k<=0（关闭）、无 market_data、无有效 ATR 时返回 None（不施加 cap）。
        """
        k = self.config.stop_loss.take_profit_max_atr_multiplier
        if k <= 0 or market_data is None or entry_price <= 0:
            return None
        technical = market_data.get("technical", {}) or {}
        atr_value = self._as_positive_float(technical.get("atr_percent", 0))
        if atr_value is None:
            return None
        return entry_price * atr_value * k

    def _structural_tp_cap_dist(
        self,
        entry_price: float,
        position_side: str,
        market_data: Optional[Dict[str, Any]],
    ) -> Optional[float]:
        """结构位 cap：long 用阻力位(前置缓冲)、short 用支撑位(前置缓冲)。

        结构位缺失/方向不符时返回 None（不施加 cap）。
        """
        if market_data is None or entry_price <= 0:
            return None
        buffer = self.config.stop_loss.take_profit_structure_buffer_percent
        if position_side == "short":
            support = self._as_positive_float(market_data.get("nearest_support", 0))
            if support is None or support >= entry_price:
                return None
            dist = entry_price - support * (1 + buffer)
            return dist if dist > 0 else None
        resistance = self._as_positive_float(market_data.get("nearest_resistance", 0))
        if resistance is None or resistance <= entry_price:
            return None
        dist = resistance * (1 - buffer) - entry_price
        return dist if dist > 0 else None

    def _calculate_take_profit_order_amount(self, amount: float) -> Tuple[float, bool]:
        """计算第一止盈单数量，低于最小量时退回全仓。"""
        ratio = self.config.stop_loss.take_profit_partial_ratio
        min_amount = self.config.stop_loss.take_profit_min_amount
        take_profit_amount = amount * ratio
        if min_amount > 0 and take_profit_amount < min_amount <= amount:
            logger.info(
                "[止盈保护] 分批止盈数量低于最小交易量，改用全仓止盈: "
                f"partial={take_profit_amount:.4f}, min={min_amount:.4f}, "
                f"amount={amount:.4f}"
            )
            return amount, True
        return take_profit_amount, False

    def _calculate_notional_usdt(self, amount: float, price: float) -> float:
        """按合约规格计算 USDT 名义价值（ctVal 修正）。

        2026-09-20 loss-structure-fix / R3: 旧实现 amount×price 把"张数"
        当成 BTC 数量，对 BTC-USDT-SWAP (ctVal=0.01 BTC/张) 高估 100 倍
        (日志: 0.01 张被记为 notional=745.79，实际仅 ~$7.5)，导致
        TAKE_PROFIT_MIN_NOTIONAL=50 等名义金额门禁全部失真。
        规格不可用时回退 amount×price (旧行为)。
        """
        try:
            return float(self._exchange.calculate_notional_usdt(amount, price))
        except Exception:
            return amount * price

    async def _calculate_open_amount(
        self, suggested_fraction: float, current_price: float
    ) -> float:
        """按账户容量与合约规格计算开仓张数。

        2026-09-20 loss-structure-fix / R4: 张数 = clamp(容量张数×建议比例,
        最小张数, 容量张数)。旧实现 max_amount=0.01 硬编码，把
        suggested_position (0.05~0.1 的容量比例) 直接当张数再 min(0.01)，
        仓位决策恒为最小张数 (死代码)，账户余额/杠杆从未参与决策。
        容量不可用或低于最小张数时回退最小张数 (不阻断开仓)。
        """
        min_amount = 0.01  # OKX 最小张数
        max_contracts = 0.0
        try:
            leverage = int(self.config.exchange.leverage or 0) or 10
            max_contracts = await self._exchange.calculate_max_contracts(
                current_price, leverage
            )
        except Exception as e:
            logger.warning(f"[仓位] 账户容量计算失败，回退最小张数: {e}")
        if not max_contracts or max_contracts < min_amount:
            logger.info("[仓位] 账户容量不足或不可用，使用最小张数 0.01")
            return min_amount
        fraction = max(0.05, min(float(suggested_fraction or 0.1), 1.0))
        target = max_contracts * fraction
        amount = max(min_amount, min(target, max_contracts))
        try:
            amount = float(self._exchange.normalize_order_size(amount))
        except Exception:
            amount = max(min_amount, min(target, max_contracts))
        logger.info(
            f"[仓位] 开仓张数={amount:.4f} (账户容量={max_contracts:.4f}, "
            f"建议比例={fraction:.2f})"
        )
        return amount

    def _adjust_full_amount_take_profit_price(
        self, entry_price: float, take_profit_price: float, position_side: str
    ) -> float:
        """全仓止盈回退时按配置拉近目标。

        2026-09-20 loss-structure-fix / R1: 默认
        take_profit_full_amount_pull_ratio=1.0 保持原止盈目标。旧实现固定按
        take_profit_partial_ratio (0.5) 把止盈距离砍半，而最小张数仓位 100%
        走全仓回退分支 —— 30 天日志 57/57 笔 TP 距离被压缩 (均值 0.73%→
        0.36%)，与 0.5~1.0% 的止损距离形成 R/R 结构性倒挂 (盈亏比 0.62)，
        是持续亏损的首要根因。
        """
        if entry_price <= 0 or take_profit_price <= 0:
            return take_profit_price
        ratio = self.config.stop_loss.take_profit_full_amount_pull_ratio
        ratio = min(max(ratio, 0.0), 1.0)
        if ratio >= 1.0:
            return take_profit_price

        if position_side == "short":
            distance = entry_price - take_profit_price
            if distance <= 0:
                return take_profit_price
            adjusted_price = entry_price - distance * ratio
        else:
            distance = take_profit_price - entry_price
            if distance <= 0:
                return take_profit_price
            adjusted_price = entry_price + distance * ratio

        logger.info(
            "[止盈保护] 全仓止盈目标拉近: "
            f"entry={entry_price:.4f}, original={take_profit_price:.4f}, "
            f"adjusted={adjusted_price:.4f}, ratio={ratio:.2f}"
        )
        return adjusted_price

    async def _close_position_without_stop_loss(
        self, position_side: str, amount: float, current_price: float
    ) -> None:
        """保护性止损缺失时立即市价退出，避免裸仓。"""
        assert self._exchange is not None, "Exchange client not initialized"
        close_side = "buy" if position_side == "short" else "sell"
        logger.error(
            f"[止损保护] {position_side} 开仓后无有效止损，" f"立即{close_side}平仓"
        )
        fill = await self._create_confirmed_market_order(
            symbol=self._exchange.symbol,
            side=close_side,
            amount=amount,
            current_price=current_price,
            intent=OrderIntent.CLOSE,
            position_side=position_side,
        )
        if fill:
            self._position_close_audit_context.mark_active_close(str(fill["order_id"]))
            self.position_manager.clear_position()
            logger.warning(f"[止损保护] 裸仓保护性平仓已确认: {fill['order_id']}")
        else:
            logger.critical("[止损保护] 裸仓保护性平仓未确认，请人工检查账户")
            await self._verify_and_recover_position()

    def _resolve_ai_provider_label(self) -> str:
        """解析 AI 信号来源标签 (单模式=提供商名, 融合模式=fusion)。

        dream 2026-09-16-loss-root-cause / R4: 供学习闭环按真实 provider
        更新在线权重; 无法解析时返回 "unknown" (调用方跳过学习更新)。
        """
        try:
            ai_config = getattr(self._ai_client, "config", None)
            mode = getattr(ai_config, "mode", "fusion")
            if mode == "single":
                provider = getattr(ai_config, "default_provider", "unknown")
                return str(provider) if provider else "unknown"
            return "fusion"
        except Exception:
            return "unknown"

    @staticmethod
    def _normalize_strategy_name(strategy: Any) -> str:
        """将决策策略标识归一化为字符串 (StrategyType enum 或 str)。"""
        if strategy is None:
            return ""
        value = getattr(strategy, "value", strategy)
        name = str(value).strip()
        return name

    def _update_strategy_weights(self, trade: Any) -> None:
        """根据交易结果更新策略权重（学习闭环）"""
        if self._strategy_weight_manager is None:
            return
        self._strategy_weight_manager.update_strategy_weights(trade)

    async def _background_optimization_task(self) -> None:
        """后台优化任务（委托给MLOptimizationTask）"""
        if self._ml_optimization_task is None:
            return
        await self._ml_optimization_task.run()

    async def cleanup(self) -> None:
        """清理资源"""
        logger.info("清理资源...")

        # P1 修复: 取消后台优化任务 (防退出后任务悬挂/继续写状态)
        task = self._background_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

        # 保存表现数据
        self.performance_tracker._save_history()

        # 保存配置
        self.config_updater.create_version_snapshot("程序退出")

        if hasattr(self, "_exchange") and self._exchange is not None:
            await self._exchange.cleanup()

        logger.info("清理完成")

    async def _create_stop_loss_with_retry(
        self,
        amount: float,
        stop_price: float,
        current_price: float,
        max_retries: int = 3,
        position_side: str = "long",
    ) -> Optional[str]:
        """创建止损单（带重试机制）"""
        if self._adaptive_stop_loss is None:
            return None
        return await self._adaptive_stop_loss.create_stop_loss_with_retry(
            amount, stop_price, current_price, max_retries, position_side
        )

    async def _verify_and_recover_position(self) -> None:
        """验证并恢复持仓状态"""
        if self._position_recovery is None:
            return
        await self._position_recovery.verify_and_recover_position()

    async def _cancel_stop_loss_before_close(
        self, position_data: Dict[str, Any]
    ) -> None:
        """平仓前取消现有止损/止盈保护单。"""
        if self._position_recovery is None:
            return
        cancel_protection = getattr(
            self._position_recovery, "cancel_protection_orders_before_close", None
        )
        if callable(cancel_protection):
            await cancel_protection()
            return
        await self._position_recovery.cancel_stop_loss_before_close()

    async def _update_stop_loss(
        self,
        current_price: float,
        position_data: Dict[str, Any],
        market_data: Dict[str, Any],
    ) -> None:
        """更新止损订单 - 真正的追踪止损"""
        position_side = position_data.get("side", "long")
        entry_price = position_data.get("entry_price", 0)
        amount = position_data.get("amount", 0.01)

        # === P0: 更新价格追踪 ===
        self.position_manager.update_price_tracking(current_price, position_side)

        # === P1: 查询交易所实际止损单 ===
        existing_stop_id, exchange_stop_price = await self._get_existing_stop_order_id()

        # === 智能止损模式：基于建仓价计算 ===
        if self.config.stop_loss.stop_loss_entry_based and position_side == "long":
            new_stop_price = self.position_manager.calculate_stop_price(current_price)

            # P1 (2026-06-17 fix-sl-trigger-price): OKX 51280 防护
            # 智能止损价基于建仓价计算，在市价大幅下跌时仍可能 ≥ 当前价，
            # 违反 OKX 规则（LONG 止损 = sell 单，触发价必须 < 当前价）。
            # 此处一次性校正，避免交给重试机制处理。
            if current_price > 0 and new_stop_price >= current_price:
                safety_margin = max(current_price * 0.001, 1.0)
                safe_stop_price = current_price - safety_margin
                logger.warning(
                    f"[止损-智能] 智能止损价 {new_stop_price:.1f} >= "
                    f"当前价 {current_price:.1f}，"
                    f"调整为安全止损价 {safe_stop_price:.1f}"
                )
                new_stop_price = safe_stop_price

            # 检查当前价与建仓价的容错
            price_vs_entry_tolerance = (
                self.config.stop_loss.price_vs_entry_tolerance_percent
            )
            # OKX tick 截断容差：new_stop 比 old_stop 高出不足一个 tick 视为相等，
            # 避免把 62501.4225 vs 62501.4 当成"新止损更紧"，重复取消+重建算法单
            stop_tick_tolerance = max(
                getattr(self.config.stop_loss, "stop_loss_tick_tolerance", 0.1), 0.0
            )
            if entry_price > 0:
                price_vs_entry_percent = (current_price - entry_price) / entry_price
                if abs(price_vs_entry_percent) < price_vs_entry_tolerance:
                    old_stop = (
                        exchange_stop_price
                        if exchange_stop_price
                        else self.position_manager.last_stop_price
                    )
                    if not existing_stop_id:
                        logger.info(
                            f"[止损-智能] 当前价与建仓价差值"
                            f"({price_vs_entry_percent * 100:.4f}%) < "
                            f"容错({price_vs_entry_tolerance * 100}%)，"
                            "但缺少交易所止损单，补建基础止损"
                        )
                        stop_order_id = await self._create_stop_loss_with_retry(
                            amount=amount,
                            stop_price=new_stop_price,
                            current_price=current_price,
                            position_side=position_side,
                            max_retries=3,
                        )
                        if stop_order_id:
                            self.position_manager.set_stop_order(
                                stop_order_id, new_stop_price
                            )
                            self._refresh_close_audit_stop(
                                stop_order_id, new_stop_price
                            )
                        return
                    if old_stop > 0 and new_stop_price > old_stop + stop_tick_tolerance:
                        logger.info(
                            f"[止损-智能] 当前价与建仓价差值"
                            f"({price_vs_entry_percent * 100:.4f}%) < "
                            f"容错({price_vs_entry_tolerance * 100}%)，"
                            f"但旧止损{old_stop:.1f}偏松，允许收紧至"
                            f"{new_stop_price:.1f}"
                        )
                    else:
                        logger.info(
                            f"[止损-智能] 当前价与建仓价差值"
                            f"({price_vs_entry_percent * 100:.4f}%) < "
                            f"容错({price_vs_entry_tolerance * 100}%)，"
                            "且现有止损不偏松，跳过止损更新"
                        )
                        return

            # 首次创建止损单
            if not existing_stop_id:
                initial_stop = entry_price * (
                    1 - self.config.stop_loss.stop_loss_percent
                )
                # 再次校验：首次创建的初始止损价也必须 < 当前价
                if current_price > 0 and initial_stop >= current_price:
                    safety_margin = max(current_price * 0.001, 1.0)
                    initial_stop = current_price - safety_margin
                    logger.warning(
                        f"[止损-智能] 首次创建初始止损价 >= 当前价，"
                        f"调整为安全止损价 {initial_stop:.1f}"
                    )
                initial_stop = _normalize_stop_price_for_order(
                    initial_stop, current_price, position_side
                )
                logger.info(f"[止损-智能] 首次创建，初始止损: {initial_stop:.1f}")
                stop_order_id = await self._create_stop_loss_with_retry(
                    amount=amount,
                    stop_price=initial_stop,
                    current_price=current_price,
                    position_side=position_side,
                    max_retries=3,
                )
                if stop_order_id:
                    self.position_manager.set_stop_order(stop_order_id, initial_stop)
                    self._refresh_close_audit_stop(stop_order_id, initial_stop)
                return

            # 已有止损单：检查是否需要更新（只升不降）
            old_stop = (
                exchange_stop_price
                if exchange_stop_price
                else self.position_manager.last_stop_price
            )
            if old_stop > 0 and new_stop_price <= old_stop + stop_tick_tolerance:
                logger.info(
                    f"[止损-智能] 只升不降: 新止损{new_stop_price:.1f} <= "
                    f"旧止损{old_stop:.1f} (含tick容差{stop_tick_tolerance})，跳过"
                )
                return

            # 执行更新
            checked_stop_price = _normalize_stop_price_for_order(
                new_stop_price, current_price, position_side
            )
            if checked_stop_price != new_stop_price:
                logger.warning(
                    f"[止损-智能] 新止损价 {new_stop_price:.1f} "
                    f"不满足当前价约束，"
                    f"预调整为 {checked_stop_price:.1f} 后再替换旧止损"
                )
                new_stop_price = checked_stop_price

            logger.info(f"[止损-智能] 执行更新: {old_stop:.1f} → {new_stop_price:.1f}")
            try:
                cancel_success, cancel_reason = await self._exchange.cancel_algo_order(
                    str(existing_stop_id), self._exchange.symbol
                )
                if not cancel_success and cancel_reason != "already_gone":
                    logger.warning(
                        f"[止损-智能] 取消旧止损单失败: {existing_stop_id}, "
                        f"原因={cancel_reason}，跳过创建新止损单"
                    )
                    return
            except Exception as e:
                logger.warning(f"[止损-智能] 取消旧止损单失败: {e}")
                return

            stop_order_id = await self._create_stop_loss_with_retry(
                amount=amount,
                stop_price=new_stop_price,
                current_price=current_price,
                position_side=position_side,
                max_retries=3,
            )
            if stop_order_id:
                self.position_manager.set_stop_order(stop_order_id, new_stop_price)
                self._refresh_close_audit_stop(stop_order_id, new_stop_price)
                logger.info(f"[止损-智能] 更新成功: {stop_order_id}")
            else:
                await AdaptiveTradingBot._recover_stop_state_after_failed_update(self)
            return

        # === 传统模式：ATR动态止损 ===
        params = self.param_manager.get_parameters()
        base_stop_loss_pct = params.get("stop_loss_percent", 0.005)
        base_stop_loss_profit_pct = params.get("stop_loss_profit_percent", 0.002)
        technical = market_data.get("technical", {})
        atr_percent = technical.get("atr_percent", 0)
        atr_adjusted_stop_pct = max(atr_percent / 20, base_stop_loss_pct)
        atr_adjusted_profit_pct = max(atr_percent / 40, base_stop_loss_profit_pct)
        logger.info(
            f"[止损参数] ATR%={atr_percent:.1f}%, "
            f"基础止损={base_stop_loss_pct * 100:.2f}%, "
            f"调整后止损={atr_adjusted_stop_pct * 100:.2f}%, "
            f"追踪={atr_adjusted_profit_pct * 100:.2f}%"
        )

        # === P3: 计算新的止损价格 ===
        # 2026-09-20 loss-structure-fix / R2: 手续费感知收紧门槛 ——
        # 追踪止损收紧后锁定的净浮盈 = 浮盈 - 追踪距离，必须 ≥ 2×往返手续费，
        # 否则 0.1~0.3% 的"盈利"扣掉 0.1% 往返 taker 费后接近 0 (30 天日志:
        # 15 笔结算胜率 33%，平均盈利 +0.37% ≈ 3×往返费)。
        round_trip_fee = 2 * max(self.config.stop_loss.taker_fee_rate, 0.0)
        min_profit_to_tighten = max(
            self.config.stop_loss.min_profit_to_tighten_stop_percent,
            atr_adjusted_profit_pct + 2 * round_trip_fee,
        )
        if position_side == "long":
            profit_percent = (
                (current_price - entry_price) / entry_price if entry_price > 0 else 0
            )
            highest_price = self.position_manager.highest_price_since_entry
            if profit_percent < min_profit_to_tighten:
                new_stop_price = entry_price * (1 - atr_adjusted_stop_pct)
                logger.info(
                    f"[止损计算] 做多: 浮盈={profit_percent * 100:.4f}% < "
                    f"收紧门槛={min_profit_to_tighten * 100:.2f}%，"
                    f"使用基础止损={new_stop_price:.1f}"
                )
            elif highest_price > 0:
                new_stop_price = highest_price * (1 - atr_adjusted_profit_pct)
            else:
                new_stop_price = entry_price * (1 - atr_adjusted_stop_pct)
            logger.info(
                f"[止损计算] 做多: 最高价={highest_price}, 止损={new_stop_price:.1f}"
            )
        else:
            profit_percent = (
                (entry_price - current_price) / entry_price if entry_price > 0 else 0
            )
            lowest_price = self.position_manager.lowest_price_since_entry
            if profit_percent < min_profit_to_tighten:
                new_stop_price = entry_price * (1 + atr_adjusted_stop_pct)
                logger.info(
                    f"[止损计算] 做空: 浮盈={profit_percent * 100:.4f}% < "
                    f"收紧门槛={min_profit_to_tighten * 100:.2f}%，"
                    f"使用基础止损={new_stop_price:.1f}"
                )
            elif lowest_price > 0:
                new_stop_price = lowest_price * (1 + atr_adjusted_profit_pct)
            else:
                new_stop_price = entry_price * (1 + atr_adjusted_stop_pct)
            logger.info(
                f"[止损计算] 做空: 最低价={lowest_price}, 止损={new_stop_price:.1f}"
            )

        # === P4: 首次创建止损单 ===
        if not existing_stop_id:
            if position_side == "long":
                initial_stop = entry_price * (1 - atr_adjusted_stop_pct)
            else:
                initial_stop = entry_price * (1 + atr_adjusted_stop_pct)
            initial_stop = _normalize_stop_price_for_order(
                initial_stop, current_price, position_side
            )
            logger.info(f"[止损] 首次创建，初始止损: {initial_stop:.1f}")
            stop_order_id = await self._create_stop_loss_with_retry(
                amount=amount,
                stop_price=initial_stop,
                current_price=current_price,
                position_side=position_side,
                max_retries=3,
            )
            if stop_order_id:
                self.position_manager.set_stop_order(stop_order_id, initial_stop)
                self._refresh_close_audit_stop(stop_order_id, initial_stop)
            return

        # === P5: 确定基准价格 ===
        old_stop = (
            exchange_stop_price
            if exchange_stop_price
            else self.position_manager.last_stop_price
        )

        # === P6: 强制纠错检查 ===
        if old_stop > 0:
            diff_percent = abs(new_stop_price - old_stop) / old_stop
            force_update = diff_percent > 0.02  # 2%
            if force_update:
                logger.warning(
                    f"[止损] 强制纠错: old={old_stop:.1f}, new={new_stop_price:.1f}, "
                    f"差={diff_percent * 100:.2f}%"
                )
            if not force_update:
                if position_side == "long":
                    if new_stop_price <= old_stop:
                        logger.info(
                            f"[止损] 做多只升不降: {new_stop_price:.1f} <= {old_stop:.1f}，跳过"
                        )
                        return
                else:
                    if new_stop_price >= old_stop:
                        logger.info(
                            f"[止损] 做空只降不升: {new_stop_price:.1f} >= {old_stop:.1f}，跳过"
                        )
                        return

        # === P7: 容差检查 ===
        if old_stop > 0 and not force_update:
            tolerance = 0.002
            price_diff_percent = abs(new_stop_price - old_stop) / old_stop
            if price_diff_percent < tolerance:
                logger.info(
                    f"[止损] 容差内跳过: {price_diff_percent * 100:.4f}% < 0.2%"
                )
                return

        # === P8: 执行更新 ===
        checked_stop_price = _normalize_stop_price_for_order(
            new_stop_price, current_price, position_side
        )
        if checked_stop_price != new_stop_price:
            logger.warning(
                f"[止损] 新止损价 {new_stop_price:.1f} "
                f"不满足当前价约束，"
                f"预调整为 {checked_stop_price:.1f} 后再替换旧止损"
            )
            new_stop_price = checked_stop_price

        logger.info(f"[止损] 执行更新: {old_stop:.1f} → {new_stop_price:.1f}")

        try:
            cancel_success, cancel_reason = await self._exchange.cancel_algo_order(
                str(existing_stop_id), self._exchange.symbol
            )
            if not cancel_success and cancel_reason != "already_gone":
                logger.warning(
                    f"[止损] 取消旧止损单失败: {existing_stop_id}, "
                    f"原因={cancel_reason}，跳过创建新止损单"
                )
                return
        except Exception as e:
            logger.warning(f"[止损] 取消旧止损单失败: {e}")
            return

        stop_order_id = await self._create_stop_loss_with_retry(
            amount=amount,
            stop_price=new_stop_price,
            current_price=current_price,
            position_side=position_side,
            max_retries=3,
        )
        if stop_order_id:
            self.position_manager.set_stop_order(stop_order_id, new_stop_price)
            self._refresh_close_audit_stop(stop_order_id, new_stop_price)
            logger.info(f"[止损] 更新成功: {stop_order_id}")
        else:
            await AdaptiveTradingBot._recover_stop_state_after_failed_update(self)

    async def _recover_stop_state_after_failed_update(self) -> None:
        """新止损创建失败后立即复查交易所保护状态。"""
        (
            recovered_stop_id,
            recovered_stop_price,
        ) = await self._get_existing_stop_order_id()
        if recovered_stop_id and recovered_stop_price:
            self.position_manager.set_stop_order(
                recovered_stop_id, recovered_stop_price
            )
            self._refresh_close_audit_stop(recovered_stop_id, recovered_stop_price)
            logger.warning(
                f"[止损] 新止损创建失败，已恢复交易所有效止损: "
                f"{recovered_stop_id}@{recovered_stop_price:.1f}"
            )
        else:
            logger.error("[止损] 新止损创建失败，且未查询到有效止损保护")

    async def _get_existing_stop_order_id(
        self,
    ) -> Tuple[Optional[str], Optional[float]]:
        """查询交易所中现有的止损单ID和止损价格"""
        try:
            algo_orders = await self._exchange.get_algo_orders(self._exchange.symbol)
            for order in algo_orders:
                info = order.get("info", {})
                algo_id = info.get("algoId")

                if algo_id:
                    stop_price = info.get("slTriggerPx") or info.get("stopLossPrice")
                    if stop_price:
                        logger.info(
                            f"[止损查询] 找到现有止损单: algoId={algo_id}, 止损价={stop_price}"
                        )
                        return str(algo_id), float(stop_price)
            logger.debug("[止损查询] 无现有止损单")
        except Exception as e:
            logger.warning(f"[止损查询] 查询失败: {e}")
        return None, None

    def get_system_status(self) -> Dict[str, Any]:
        """获取系统状态"""
        return {
            "running": self._running,
            "initialized": self._initialized,
            "risk": self.risk_manager.get_risk_summary(),
            "strategies": self.strategy_library.get_strategy_summary(),
            "performance": self.performance_tracker.get_performance_metrics().__dict__,
            "config_version": self.config_updater.get_summary()["version"],
        }
