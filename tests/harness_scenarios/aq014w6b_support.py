"""AQ-014 W6b 场景测试共享辅助 (非测试文件, pytest 不收集)。

- build_poke_bot: 用 W1 装置装配一个已就绪的 TradingBot (跑 1 个无事件
  周期完成初始化), 供组件级直调独立通道/开仓方法使用。
- channel_market_data: 独立通道 (_maybe_oversold_bottom_buy /
  _maybe_climax_short / _maybe_trend_follow) 的定制 market_data 构造器。
"""

import logging
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional, Tuple

from tests.harness.runner import ScenarioRunner
from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)


@contextmanager
def capture_logs() -> Iterator[List[Tuple[str, str]]]:
    """捕获 alpha_trading_bot 命名空间的 INFO+ 日志 (run 结束后的 poke 用)。"""

    records: List[Tuple[str, str]] = []

    class _Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            try:
                records.append((record.levelname, record.getMessage()))
            except Exception:  # pragma: no cover
                pass

    bot_logger = logging.getLogger("alpha_trading_bot")
    handler = _Handler()
    prev_level = bot_logger.level
    bot_logger.setLevel(logging.INFO)
    bot_logger.addHandler(handler)
    try:
        yield records
    finally:
        bot_logger.removeHandler(handler)
        bot_logger.setLevel(prev_level)


def logs_with(records: List[Tuple[str, str]], substr: str) -> List[str]:
    return [msg for _lvl, msg in records if substr in msg]


async def build_poke_bot(**trading_overrides: Any):
    """装配可用 bot (横盘市场 + 全 HOLD 脚本, 跑 1 周期)。

    Returns:
        (runner_result): HarnessResult —— .bot/.exchange/.market 可用。
    """
    from tests.harness.runner import build_harness_config

    market = SyntheticMarket(
        phases=[("flat", 122)],
        base_price=60000.0,
        bar_pct=0.003,
        base_time=BASE_TIME,
    )
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "HOLD", "confidence": 0.5}],
        config=build_harness_config(**trading_overrides),
    )
    result = await runner.run(1)
    # ScriptedAIClient 替身没有 .integrator; 高潮做空通道需要
    # integrator.risk_reward_calculator —— 挂真实集成器 (仅测试侧补齐)。
    from alpha_trading_bot.ai.integrator import AISignalIntegrator

    if not hasattr(result.bot._ai_client, "integrator"):
        result.bot._ai_client.integrator = AISignalIntegrator()
    return result


def channel_market_data(
    *,
    price: float = 60000.0,
    rsi: float = 50.0,
    atr_percent: float = 0.01,
    change_percent: float = 0.0,
    high_24h: Optional[float] = None,
    low_24h: Optional[float] = None,
    support: float = 0.0,
    resistance: float = 0.0,
    recent_drop_percent: float = 0.01,
    trend_direction: str = "neutral",
    price_history: Optional[List[float]] = None,
    market_structure_htf: str = "unknown",
) -> Dict[str, Any]:
    """独立通道判定所需的最小 market_data (字段口径与真实链路一致)。"""
    return {
        "price": price,
        "change_percent": change_percent,
        "recent_drop_percent": recent_drop_percent,
        "high": high_24h if high_24h is not None else price,
        "low": low_24h if low_24h is not None else price * 0.999,
        "technical": {
            "rsi": rsi,
            "atr_percent": atr_percent,
            "trend_direction": trend_direction,
            "trend_strength": 0.3,
        },
        "nearest_support": support,
        "nearest_resistance": resistance,
        "high_history": [price] * 30,
        "low_history": [price * 0.99] * 30,
        "price_history": price_history if price_history is not None else [price] * 30,
        "market_structure_htf": market_structure_htf,
    }