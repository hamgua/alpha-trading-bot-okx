"""AQ-014 W1 全场景模拟测试装置 (tests/harness/)。

纯测试代码, 不进生产包。组件:
- fake_clock: 可步进虚拟时钟 (asyncio.sleep 包装 + datetime.now monkeypatch)
- synthetic_market: 参数化 K 线生成器 (口径对齐 exchange/market_data.py)
- fake_exchange: ExchangeClient bot 接口面的内存状态机替身
- scenario_injector: 失败注入表 (异常/坏数据/丢回执/账单滞后)
- runner: 装配真实 TradingBot + 上述四件, 驱动 run() N 周期并导出摘要

黄金场景测试见 tests/harness/test_golden_*.py。
"""

from .fake_clock import FakeClock, FakeDateTime
from .fake_exchange import FakeExchange, WriteOp
from .runner import (
    AIScriptStep,
    CycleSnapshot,
    HarnessResult,
    ScenarioRunner,
    ScriptedAIClient,
    build_harness_config,
)
from .scenario_injector import FailureInjector, FailureRule
from .synthetic_market import SyntheticMarket

__all__ = [
    "FakeClock",
    "FakeDateTime",
    "FakeExchange",
    "WriteOp",
    "AIScriptStep",
    "CycleSnapshot",
    "HarnessResult",
    "ScenarioRunner",
    "ScriptedAIClient",
    "build_harness_config",
    "FailureInjector",
    "FailureRule",
    "SyntheticMarket",
]
