"""可步进虚拟时钟 (AQ-014 W1 harness)。

两个注入点 (与任务书第 2 条对应):

1. asyncio.sleep 包装
   - 替换 ``asyncio.sleep``: 不真实等待, 直接把虚拟时间推进请求秒数,
     然后 ``await real_sleep(0)`` 让出一次事件循环控制权。
   - 覆盖的生产入口:
     * core/trading_scheduler.py::wait_for_next_cycle (周期等待 ≥900s → 瞬时)
     * core/bot.py::_open_position_impl postOnly 轮询 (每 poll sleep 1s)
     * core/bot.py::_confirm_close_fill 成交确认轮询 (sleep 0.25s)
     * exchange/account_service.py::get_position_with_retry (验证 sleep 1s)
     * exchange/order_service.py::create_confirmed_market_order 轮询

2. datetime.now monkeypatch
   - 把目标模块命名空间里的 ``datetime`` 替换为 ``FakeDateTime``
     (datetime 子类, now()/utcnow()/today() 返回虚拟时间)。
   - 注入点清单 (以 0698e9c 实际 ``from datetime import datetime`` +
     ``datetime.now()`` 调用为准):
     * core/bot.py            —— 每日开仓计数 key、决策回填、趋势仓保护窗口
     * core/position_manager.py —— 入场时间/平仓冷却/持仓时长
     * core/state_persistence.py —— 状态文件 updated_at 时间戳
     * core/decision_journal.py  —— 决策日志时间 (runner 默认关闭 journal)
     * core/trading_scheduler.py —— 周期对齐计算
     * core/cycle_timing.py       —— 类型注解引用 (一并替换, 零风险)
     * core/opportunity_audit.py / core/ml_optimization_task.py /
       core/adaptive_bot.py       —— 审计与自适应通道时间戳 (非本装置主路径)

注意 (已知不注入项, 刻意为之):
- ``asyncio.get_running_loop().time()`` (bot._confirm_close_fill 的超时
  deadline 用真实单调时钟)。丢回执场景由 FailureInjector 让查询抛异常
  立即返回 None, 不依赖真实时间超时; 若未来需要真实时间推进, 再补
  loop.time monkeypatch。
- ``time.time()`` (仅日志/ID 后缀使用, 不影响断言)。

用法::

    clock = FakeClock(start=datetime(2026, 1, 1))
    clock.install()          # 或 clock.install(monkeypatch) 由 pytest 自动还原
    ...
    clock.restore()
"""

import asyncio
import importlib
import sys
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

# 默认虚拟起点: 固定值保证测试可复现 (与 synthetic_market 的 bar 时间轴对齐,
# runner 会用同一时刻初始化两者)。
DEFAULT_START = datetime(2026, 1, 1, 0, 0, 0)

# datetime.now 注入点模块清单 (见模块 docstring 的逐条说明)。
DATETIME_PATCH_TARGETS: Tuple[str, ...] = (
    "alpha_trading_bot.core.bot",
    "alpha_trading_bot.core.position_manager",
    "alpha_trading_bot.core.state_persistence",
    "alpha_trading_bot.core.decision_journal",
    "alpha_trading_bot.core.trading_scheduler",
    "alpha_trading_bot.core.cycle_timing",
    "alpha_trading_bot.core.opportunity_audit",
    "alpha_trading_bot.core.ml_optimization_task",
    "alpha_trading_bot.core.adaptive_bot",
)


class _ClockHolder:
    """进程级虚拟时间容器 (FakeClock 实例写入, FakeDateTime 读取)。"""

    def __init__(self) -> None:
        self.now: datetime = DEFAULT_START


_HOLDER = _ClockHolder()


class FakeDateTime(datetime):
    """datetime 子类: now()/utcnow()/today() 返回虚拟时间。

    其余行为 (fromisoformat/算术/比较) 继承自 datetime, 与生产代码
    对 datetime 的全部用法兼容。
    """

    @classmethod
    def now(cls, tz=None) -> "FakeDateTime":  # type: ignore[override]
        value = _HOLDER.now
        return cls.fromtimestamp(value.timestamp(), tz=tz) if tz else cls(
            *value.timetuple()[:6], microsecond=value.microsecond
        )

    @classmethod
    def utcnow(cls) -> "FakeDateTime":  # type: ignore[override]
        return cls.now()

    @classmethod
    def today(cls) -> "FakeDateTime":  # type: ignore[override]
        return cls.now()


_real_asyncio_sleep = asyncio.sleep


class FakeClock:
    """可步进虚拟时钟。

    - ``install()``: patch asyncio.sleep + 各模块 datetime (记录 undo 栈)
    - ``advance(seconds)``: 手动推进虚拟时间
    - ``restore()``: 逆序撤销全部 patch (重复调用幂等)

    与 pytest monkeypatch 兼容: ``install(monkeypatch)`` 时注册到
    monkeypatch.undo, 显式 restore() 亦可。
    """

    def __init__(self, start: Optional[datetime] = None) -> None:
        self._start = start or DEFAULT_START
        self.sleeps: List[float] = []
        self._undo: List[Tuple[object, str, object]] = []
        _HOLDER.now = self._start

    # ------------------------------------------------------------------
    # 时间与推进
    # ------------------------------------------------------------------

    @property
    def now(self) -> datetime:
        return _HOLDER.now

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("虚拟时钟不能倒退")
        _HOLDER.now = _HOLDER.now + timedelta(seconds=seconds)

    # ------------------------------------------------------------------
    # 安装 / 卸载
    # ------------------------------------------------------------------

    def _patch(self, target: object, name: str, new: object) -> None:
        old = getattr(target, name)
        setattr(target, name, new)
        self._undo.append((target, name, old))

    async def _fake_sleep(self, seconds: float, result=None):  # type: ignore[no-untyped-def]
        """虚拟 sleep: 推进时钟, 让出一次控制权, 立即返回。"""
        self.sleeps.append(float(seconds))
        self.advance(float(seconds))
        await _real_asyncio_sleep(0)
        return result

    def install(self, monkeypatch=None) -> "FakeClock":
        # 1) asyncio.sleep
        self._patch(asyncio, "sleep", self._fake_sleep)
        if monkeypatch is not None:
            monkeypatch.setattr(asyncio, "sleep", self._fake_sleep)
        # 2) 各模块 datetime 名字
        for module_name in DATETIME_PATCH_TARGETS:
            try:
                module = importlib.import_module(module_name)
            except ImportError:
                continue
            if sys.modules.get(module_name) is module and hasattr(
                module, "datetime"
            ):
                self._patch(module, "datetime", FakeDateTime)
                if monkeypatch is not None:
                    monkeypatch.setattr(module, "datetime", FakeDateTime)
        return self

    def restore(self) -> None:
        while self._undo:
            target, name, old = self._undo.pop()
            try:
                setattr(target, name, old)
            except (AttributeError, TypeError):
                pass
        _HOLDER.now = self._start

    def __enter__(self) -> "FakeClock":
        return self.install()

    def __exit__(self, *exc_info) -> None:
        self.restore()
