"""临时冒烟脚本 (不提交): 跑 4 个周期看链路是否通。"""
import asyncio
import logging
import os
import sys
import tempfile
from datetime import datetime

os.environ["TRADING_STATE_DIR"] = tempfile.mkdtemp(prefix="aq014w1_smoke_")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

sys.path.insert(0, os.getcwd())

from tests.harness.runner import ScenarioRunner  # noqa: E402
from tests.harness.synthetic_market import SyntheticMarket  # noqa: E402


async def main() -> None:
    market = SyntheticMarket(
        phases=[("up", 130), ("crash", 20)],
        base_price=60000.0,
        bar_pct=0.003,
        base_time=datetime(2026, 1, 1),
    )
    runner = ScenarioRunner(
        market,
        ai_script=[{"signal": "BUY", "confidence": 0.9}]
        + [{"signal": "HOLD", "confidence": 0.5}] * 10,
    )
    result = await runner.run(4)
    print("=" * 70)
    for c in result.cycles:
        print(c)
    print("exchange pos:", result.exchange.position_snapshot)
    print("balance:", result.exchange.balance)
    print("writes:")
    for w in result.exchange.writes:
        print("  ", w.describe())
    print("trade history:", result.trade_history())
    print("cycle errors:", result.cycle_errors())
    print("logs with 异常:", result.logs_with("异常")[:5])


asyncio.run(main())
