"""ML优化任务模块

从 AdaptiveTradingBot 中提取的后台 ML 学习循环
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

logger = logging.getLogger(__name__)


class MLOptimizationTask:
    """ML优化任务管理器"""

    # ML 学习运行时刻 (UTC): 0点/6点/12点/18点
    ML_RUN_HOURS_UTC = (0, 6, 12, 18)
    # 分段等待的最大睡眠粒度 (秒), 保证停止信号 (_running) 快速响应
    WAKE_POLL_SECONDS = 30.0

    def __init__(
        self,
        bot_ref: Any,
        performance_tracker: Any,
        backtest_learner: Any,
        simple_learning: Any,
        weight_optimizer: Any,
    ):
        self._bot_ref = bot_ref
        self._performance_tracker = performance_tracker
        self._backtest_learner = backtest_learner
        self._simple_learning = simple_learning
        self._weight_optimizer = weight_optimizer

    async def run(self) -> None:
        """后台优化任务（每6小时运行一次ML学习: UTC 0/6/12/18 整点）。

        P1 修复: 旧逻辑固定 sleep(3600) 后检查 "hour ∈ {0,6,12,18}
        且 minute ≤ 5"。sleep 相位取决于启动时刻的分钟数——视启动时间
        不同该窗口可能永远不命中 (或相位永久错位)。改为精确计算
        下次运行时刻 + 分段等待 (停止信号 30s 内响应)。
        """
        while self._bot_ref._running:
            delay = self._next_run_delay_seconds()
            if not await self._sleep_until_next_run(delay):
                break
            await self._run_once()

    def _next_run_delay_seconds(self, now: Optional[datetime] = None) -> float:
        """计算距下次 ML 学习运行时刻的秒数（纯函数, 便于测试）。"""
        now = now or datetime.now(timezone.utc)
        candidates: List[datetime] = []
        for day_offset in (0, 1):
            day_start = (now + timedelta(days=day_offset)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            for hour in self.ML_RUN_HOURS_UTC:
                candidate = day_start + timedelta(hours=hour)
                if candidate > now:
                    candidates.append(candidate)
        if not candidates:
            return float(self.WAKE_POLL_SECONDS)
        return max(min(c - now for c in candidates).total_seconds(), 1.0)

    async def _sleep_until_next_run(self, delay: float) -> bool:
        """分段睡眠等待; 停止信号 (_running=False) 打断时返回 False。"""
        slept = 0.0
        while slept < delay:
            if not self._bot_ref._running:
                return False
            chunk = min(self.WAKE_POLL_SECONDS, delay - slept)
            await asyncio.sleep(chunk)
            slept += chunk
        return bool(self._bot_ref._running)

    async def _run_once(self) -> None:
        """执行一轮 ML 学习（异常只记录, 不中断后台循环）"""
        try:
            metrics = self._performance_tracker.get_performance_metrics()
            daily_data = {
                "trade_count": metrics.total_trades,
                "win_rate": metrics.win_rate,
                "total_pnl": metrics.total_pnl,
            }
            logger.info(
                f"[ML学习] 当日数据: 交易次数={daily_data.get('trade_count', 0)}, "
                f"胜率={daily_data.get('win_rate', 0):.2%}"
            )

            try:
                backtest_result = self._backtest_learner.backtest_signals(
                    days=60, holding_hours=4, min_confidence=0.5
                )

                if backtest_result.total_signals > 0:
                    logger.info(
                        f"[ML学习] 回测结果: 信号数={backtest_result.total_signals}, "
                        f"胜率={backtest_result.win_rate:.2%}, "
                        f"平均收益={backtest_result.average_return:.2f}%"
                    )

                    for provider, stats in backtest_result.provider_stats.items():
                        logger.info(
                            f"[ML学习] {provider}: 胜率={stats.get('win_rate', 0):.2%}, "
                            f"平均收益={stats.get('average_return', 0):.2f}%"
                        )

                    backtest_weights = self._backtest_learner.learn_from_backtest()

                    if metrics.total_trades > 0:
                        trade_weights = self._simple_learning.learn_from_trades()
                        logger.info(f"[ML学习] 真实交易权重: {trade_weights}")

                    self._simple_learning.data_manager.save_model_weights(
                        backtest_weights, source="backtest_learn"
                    )

                    logger.info(f"[ML学习] 回测学习权重已保存: {backtest_weights}")
                else:
                    logger.warning("[ML学习] 回测无结果，跳过回测学习")

            except Exception as e:
                logger.warning(f"[ML学习] 回测学习失败: {e}")

            optimized_weights, confidence = (
                self._weight_optimizer.get_optimized_weights()
            )
            logger.info(
                f"[ML学习] 优化权重: {optimized_weights}, 置信度={confidence:.2f}"
            )

            if optimized_weights and confidence > 0.5:
                try:
                    old_weights = getattr(
                        self._bot_ref.config.ai, "fusion_weights", {}
                    )
                    self._bot_ref.config.ai.fusion_weights = optimized_weights
                    logger.info(
                        f"[ML学习] 权重已应用: {old_weights} -> {optimized_weights}"
                    )
                except Exception as e:
                    logger.warning(f"[ML学习] 应用权重失败: {e}")
            else:
                logger.info(f"[ML学习] 跳过应用: 置信度={confidence:.2f} <= 0.5")

            logger.info("[ML学习] 后台优化任务完成")

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[ML学习] 任务出错: {e}")
