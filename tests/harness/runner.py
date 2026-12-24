"""场景装配与周期驱动器 (AQ-014 W1 harness, 任务书第 5 条)。

装配真实 TradingBot (standard 路径) + FakeClock + FakeExchange +
SyntheticMarket + FailureInjector, 驱动 run() N 个周期, 导出
决策/订单/状态/写操作日志摘要供断言。

AI 用固定脚本响应 (参考 tests/unit/volatility_scenario_harness.py 的
提供商级注入思路): ScriptedAIClient 顶替 AIClient, 按周期脚本返回
BUY/HOLD/SELL/SHORT + 置信度, 并像真实 AIClient 一样把
final_confidence / ai_final_confidence 写回 market_data (bot 的
执行层置信度门禁读取该字段)。

周期驱动: 不修改 TradingBot, 通过实例方法包装实现 ——
- _execute_trading_cycle: 周期计数 + 达到 N 后 bot.stop()
- _execute_signal: 捕获 ExecutionResult (action/detail) 进 CycleSnapshot
- get_market_data 每次调用推进一根合成 K线 (FakeExchange 内实现)

注意:
- bot.run() 会走真实 _trading_cycle → TradingScheduler 等待 (FakeClock
  把 ≥900s 的周期等待变成瞬时虚拟推进) → _execute_trading_cycle。
- TradingBot.__init__ 构造的 PositionManager 读取 TRADING_STATE_DIR
  环境变量 (tests/conftest.py 的 isolate_trading_state 已隔离到 tmp);
  传 state_dir 时 runner 会再显式替换为一个确定目录。
- 默认关闭独立通道 (超卖抄底/高潮做空/趋势跟踪) 与决策日志, 保证
  黄金场景只考察 AI 信号主路径; W2+ 场景包按需重开。
- 默认 use_post_only_entry=False (市价开仓路径): postOnly 撮合语义
  (穿越拒单/触达成交) 由 fake_exchange 的直接单元测试覆盖, 不依赖
  bot 周期链路 (真实 postOnly 限价在横盘/上涨中几乎必然被拒, 见
  生产注释, 不适合作为黄金场景的确定性入口)。
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from alpha_trading_bot.config.models import Config, ExchangeConfig, TradingConfig
from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.core.stop_loss_manager import StopLossManager

from .fake_clock import DEFAULT_START, FakeClock
from .fake_exchange import FakeExchange
from .scenario_injector import FailureInjector
from .synthetic_market import SyntheticMarket

logger = logging.getLogger(__name__)

Symbol = "BTC/USDT:USDT"


# ======================================================================
# 配置
# ======================================================================


def build_harness_config(**trading_overrides: Any) -> Config:
    """黄金场景默认配置: 实盘等价闸门 + 主路径隔离。

    - test_mode=False + real_trading_confirmed + prod: 通过
      check_live_trading_preconditions, 走真实下单/平仓路径
      (全部落在 FakeExchange 内存状态机上, 不触网)
    - startup_sync_only=False: 首周期即参与交易 (否则首周期仅同步)
    - 独立通道关闭: 超卖抄底/高潮做空/趋势跟踪不干扰 AI 主路径考察
    - signal_confirm_cycles=1: 单周期信号即可执行 (与生产默认一致)
    """
    trading_kwargs: Dict[str, Any] = dict(
        test_mode=False,
        real_trading_confirmed=True,
        runtime_environment="prod",
        decision_journal_enabled=False,
        startup_sync_only=False,
        signal_confirm_cycles=1,
        use_post_only_entry=False,
        oversold_buy_enabled=False,
        climax_short_enabled=False,
        trend_follow_enabled=False,
    )
    trading_kwargs.update(trading_overrides)
    return Config(
        exchange=ExchangeConfig(
            api_key="harness-key",
            secret="harness-secret",
            password="harness-pass",
            symbol=Symbol,
            leverage=5,
        ),
        trading=TradingConfig(**trading_kwargs),
    )


# ======================================================================
# 脚本化 AI
# ======================================================================


@dataclass(frozen=True)
class AIScriptStep:
    """一个周期的 AI 脚本响应。"""

    signal: str = "HOLD"
    confidence: float = 0.5


ScriptItem = Union[AIScriptStep, str, Dict[str, Any]]


class ScriptedAIClient:
    """AIClient 的固定脚本替身。

    - script: AIScriptStep/str/dict 序列, 按 get_signal 调用顺序消耗;
      耗尽后返回 default_last (默认 HOLD 0.5)。
    - 也可传 callable(market_data, call_index) -> AIScriptStep 动态生成。
    - 写回 market_data["final_confidence"] / ["ai_final_confidence"],
      与真实 AIClient.get_signal 的输出字段同口径 (bot 门禁读取)。
    """

    def __init__(
        self,
        script: Optional[Union[Sequence[ScriptItem], Callable]] = None,
        default_last: AIScriptStep = AIScriptStep("HOLD", 0.5),
    ) -> None:
        self._script = script
        self._default_last = default_last
        self._steps: List[AIScriptStep] = [
            _coerce_step(item) for item in (script or [])
        ]  # type: ignore[arg-type]
        self.calls: List[AIScriptStep] = []

    async def get_signal(self, market_data: Dict[str, Any]) -> str:
        index = len(self.calls)
        if callable(self._script):
            step = _coerce_step(self._script(market_data, index))
        elif index < len(self._steps):
            step = self._steps[index]
        else:
            step = self._default_last
        self.calls.append(step)
        # 与真实 AIClient 相同的 market_data 写入口径
        market_data["final_confidence"] = step.confidence
        market_data["ai_final_confidence"] = step.confidence
        return step.signal.upper()

    def get_last_signal_trace(self) -> Dict[str, Any]:
        last = self.calls[-1] if self.calls else AIScriptStep()
        return {"integrator": {"final_signal": last.signal.upper()}}

    def get_provider_health(self) -> Dict[str, Any]:
        return {}


class IntegratingScriptedAIClient(ScriptedAIClient):
    """ScriptedAIClient + 真实 AISignalIntegrator (AQ-015 B4④ 周期级测试用)。

    背景: ScriptedAIClient 直接返回脚本信号, 绕过了真实 AIClient.get_signal
    内部的集成器安全层; 需要考察集成层门禁 (趋势对齐/ATR 等) 在周期级
    的效果时, 用本替身补齐与真实 AIClient 相同的下游语义:
    integrator.process → 写回 final_confidence / ai_final_confidence /
    is_high_risk / is_low_opportunity / price_level → 返回集成终态信号。
    缓存关闭 (周期级考察不引入缓存变量)。
    """

    def __init__(
        self,
        script: Optional[Union[Sequence[ScriptItem], Callable]] = None,
        default_last: AIScriptStep = AIScriptStep("HOLD", 0.5),
    ) -> None:
        super().__init__(script, default_last)
        from alpha_trading_bot.ai.integrator import AISignalIntegrator

        self.integrator = AISignalIntegrator()

    async def get_signal(self, market_data: Dict[str, Any]) -> str:
        signal = await super().get_signal(market_data)
        confidence = float(market_data.get("final_confidence", 0.5))
        result = self.integrator.process(
            market_data=market_data,
            original_signal=signal,
            original_confidence=confidence,
        )
        # 与真实 AIClient.get_signal 相同的 market_data 写入口径
        market_data["ai_final_confidence"] = result.final_confidence
        market_data["final_confidence"] = result.final_confidence
        market_data["is_high_risk"] = result.is_high_risk
        market_data["is_low_opportunity"] = result.is_low_opportunity
        market_data["price_level"] = result.price_level
        return result.final_signal


def _coerce_step(item: ScriptItem) -> AIScriptStep:
    if isinstance(item, AIScriptStep):
        return item
    if isinstance(item, str):
        return AIScriptStep(item, 0.5)
    if isinstance(item, dict):
        return AIScriptStep(
            str(item.get("signal", "HOLD")), float(item.get("confidence", 0.5))
        )
    raise TypeError(f"无法解析 AI 脚本项: {item!r}")


# ======================================================================
# 运行结果
# ======================================================================


@dataclass
class CycleSnapshot:
    """单个周期的决策/状态摘要。"""

    index: int
    price: float
    signal: Optional[str]
    confidence: Optional[float]
    action: str
    detail: str
    local_has_position: bool
    exchange_position: Dict[str, Any]
    writes_count: int


@dataclass
class HarnessResult:
    """一次 N 周期运行的完整导出 (断言入口)。"""

    bot: TradingBot
    exchange: FakeExchange
    market: SyntheticMarket
    clock: FakeClock
    ai: ScriptedAIClient
    injector: Optional[FailureInjector]
    config: Config
    cycles: List[CycleSnapshot] = field(default_factory=list)
    log_records: List[Tuple[str, str]] = field(default_factory=list)
    cycle_cap_exceeded: bool = False

    # ---- 台账 / 日志断言辅助 ----

    def trade_history(self) -> List[Dict[str, Any]]:
        path = Path(self.bot.position_manager._persistence.history_file)
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def state_file(self) -> Dict[str, Any]:
        path = Path(self.bot.position_manager._persistence.state_file)
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def logs_with(self, substr: str, level: Optional[str] = None) -> List[str]:
        return [
            msg
            for lvl, msg in self.log_records
            if substr in msg and (level is None or lvl == level)
        ]

    def cycle_errors(self) -> List[str]:
        """周期级未捕获异常 (有则说明场景没跑通, 断言前先查这里)。"""
        return self.logs_with("交易周期异常") + self.logs_with("交易周期超时")


# ======================================================================
# 驱动器
# ======================================================================


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: List[Tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.records.append((record.levelname, record.getMessage()))
        except Exception:  # pragma: no cover - 日志兜底
            pass


class ScenarioRunner:
    """场景装配 + run() N 周期驱动。

    Args:
        market: 合成行情 (phases 脚本)。
        ai_script: AI 固定脚本 (见 ScriptedAIClient)。
        config: 缺省用 build_harness_config()。
        balance: 初始 USDT 余额。
        injector: 失败注入器 (可选; runner 每周期更新其 cycle)。
        exchange_kwargs: FakeExchange 附加参数 (position_mode 等)。
        exchange: 可选预构造 FakeExchange (供测试在 run 前持有引用,
            配合 FailureInjector 精确定位运行期产生的订单 ID 等)。
        state_dir: 持久化目录 (缺省沿用 TRADING_STATE_DIR 环境变量)。
        clock_start: 虚拟时钟起点 (缺省与 market.base_time 对齐)。
        ai_client: 可选预构造 AI 替身 (AQ-015: 需要集成器安全层的周期级
            测试传 IntegratingScriptedAIClient; 缺省用 ScriptedAIClient)。
    """

    def __init__(
        self,
        market: SyntheticMarket,
        ai_script: Optional[Union[Sequence[ScriptItem], Callable]] = None,
        *,
        config: Optional[Config] = None,
        balance: float = 1000.0,
        injector: Optional[FailureInjector] = None,
        exchange_kwargs: Optional[Dict[str, Any]] = None,
        exchange: Optional[FakeExchange] = None,
        state_dir: Optional[Path] = None,
        clock_start: Optional[datetime] = None,
        ai_client: Optional[ScriptedAIClient] = None,
    ) -> None:
        self.market = market
        self.ai = ai_client if ai_client is not None else ScriptedAIClient(ai_script)
        self.config = config or build_harness_config()
        self.balance = balance
        self.injector = injector
        self.exchange_kwargs = exchange_kwargs or {}
        self._exchange = exchange
        self.state_dir = state_dir
        self.clock_start = clock_start or market.base_time

    async def run(
        self, cycles: int, total_timeout: float = 120.0
    ) -> HarnessResult:
        """驱动 bot.run() 跑 ``cycles`` 个周期。

        硬性保护 (AQ-014 W1-r2):
        - 周期数上限: 达到 cycles 即 await bot.stop(); 另设硬上限
          HARD_CYCLE_CAP (= cycles×2+4), 若停止失效仍被硬上限兜底强停,
          并在 result.cycle_cap_exceeded 标记。
        - 总超时: asyncio.wait_for(bot.run(), total_timeout) (真实秒),
          防止周期循环不停时测试挂死。假时钟下周期等待不消耗真实时间,
          正常场景远低于该阈值。
        """
        if cycles < 1:
            raise ValueError("cycles 必须 ≥1")
        hard_cap = cycles * 2 + 4

        clock = FakeClock(self.clock_start)
        clock.install()
        if self._exchange is not None:
            exchange = self._exchange
        else:
            exchange = FakeExchange(
                self.market,
                symbol=Symbol,
                balance=self.balance,
                **self.exchange_kwargs,
            )
        if self.injector is not None:
            self.injector.install(exchange)

        handler = _ListHandler()
        bot_logger = logging.getLogger("alpha_trading_bot")
        # pytest 环境下 root logger 默认 WARNING, 显式降到 INFO 保证
        # 归因/台账等 INFO 级断言日志可被 _ListHandler 捕获
        _prev_level = bot_logger.level
        bot_logger.setLevel(logging.INFO)
        bot_logger.addHandler(handler)

        bot = TradingBot(self.config)
        if self.state_dir is not None:
            bot.position_manager = PositionManager(
                self.config, data_dir=self.state_dir
            )
        bot._exchange = exchange
        bot._ai_client = self.ai
        bot._stop_loss_manager = StopLossManager(
            exchange, self.config, bot.position_manager
        )
        # 跳过 initialize() 的真实交易所/AI 装配 (组件已注入)
        bot._initialized = True

        result = HarnessResult(
            bot=bot,
            exchange=exchange,
            market=self.market,
            clock=clock,
            ai=self.ai,
            injector=self.injector,
            config=self.config,
        )

        # ---- 周期计数与停止 ----
        executed = {"count": 0}
        current: Dict[str, Any] = {"action": "none", "detail": ""}

        original_exec_signal = bot._execute_signal

        async def exec_signal_wrapper(*args: Any, **kwargs: Any) -> Any:
            res = await original_exec_signal(*args, **kwargs)
            current["action"] = getattr(res, "action", "none")
            current["detail"] = getattr(res, "detail", "")
            return res

        bot._execute_signal = exec_signal_wrapper

        original_cycle = bot._execute_trading_cycle

        async def cycle_wrapper() -> None:
            executed["count"] += 1
            index = executed["count"]
            if self.injector is not None:
                self.injector.cycle = index
            current["action"] = "none"
            current["detail"] = ""
            await original_cycle()
            last_step = self.ai.calls[-1] if self.ai.calls else None
            result.cycles.append(
                CycleSnapshot(
                    index=index,
                    price=self.market.price,
                    signal=last_step.signal.upper() if last_step else None,
                    confidence=last_step.confidence if last_step else None,
                    action=current["action"],
                    detail=current["detail"],
                    local_has_position=bot.position_manager.has_position(),
                    exchange_position=exchange.position_snapshot,
                    writes_count=len(exchange.writes),
                )
            )
            if executed["count"] >= cycles:
                # AQ-014 W1-r2 修复: stop() 是协程, 必须 await (否则 _running
                # 永不置 False, 周期循环不停)
                await bot.stop()
            elif executed["count"] >= hard_cap:
                # 硬上限兜底: 正常不应到达 (cycles 先命中); 到达即说明
                # 停止机制失效, 标记后强停供断言定位
                result.cycle_cap_exceeded = True
                logger.error(
                    "ScenarioRunner 硬周期上限 %s 触发 (期望 %s 周期内停止), "
                    "强制停止", hard_cap, cycles,
                )
                await bot.stop()

        bot._execute_trading_cycle = cycle_wrapper

        try:
            await asyncio.wait_for(bot.run(), timeout=total_timeout)
        finally:
            bot_logger.removeHandler(handler)
            bot_logger.setLevel(_prev_level)
            clock.restore()
            if self.injector is not None:
                self.injector.uninstall()
            result.log_records = list(handler.records)
        return result
