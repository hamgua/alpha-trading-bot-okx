"""失败注入表 (AQ-014 W1 harness, 任务书第 4 条)。

按"周期序号 × 目标接口"注入异常或坏数据:

- 指定周期对指定接口抛异常 (模拟网络/交易所错误)
- 返回坏数据: NaN 价格、空响应 (market_data/bills/持仓)
- 首查空后验证超时 (D5: 首查返回 None, 后续验证查询抛异常)
- 账单滞后 (get_trade_bills 指定周期返回空, 下一周期恢复)
- 丢回执 (get_order_status 对指定订单抛异常)

规则模型: FailureRule(method, when, action)
- ``when(cycle, call_index, args, kwargs) -> bool``: 是否命中。
  cycle 由 runner 每周期更新 injector.cycle; call_index 为该方法的
  第几次调用 (从 1 起); args 是原方法签名的 {参数名: 值} 映射。
- ``action``: 命中后的行为 —— 以下三种之一:
  1. Exception 实例 → raise
  2. callable(original, args, kwargs) → 返回值 (可包装/透传原方法)
  3. 其他值 → 直接返回 (坏数据)

install(exchange) 把规则包装到 exchange 的对应 async 方法上; 同方法的
多条规则按加入顺序先命中先生效。未命中的调用透传原方法。
"""

import asyncio
import functools
import inspect
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

# 可注入的接口白名单 (FakeExchange 上真实存在的 async 方法;
# 同步 raw 端点不可注入 —— 需要时在规则 action 里改 exchange 状态)
INJECTABLE_METHODS = (
    "get_market_data",
    "get_position",
    "get_position_with_retry",
    "get_balance",
    "get_equity",
    "get_order_status",
    "get_trade_bills",
    "get_algo_orders",
    "get_algo_order_history",
    "get_ohlcv",
    "create_order",
    "create_stop_loss",
    "create_take_profit",
    "cancel_order",
    "cancel_algo_order",
)


@dataclass
class FailureRule:
    """一条注入规则。"""

    method: str
    when: Callable[[int, int, Dict[str, Any], Dict[str, Any]], bool]
    action: Any  # Exception | callable | 任意返回值
    label: str = ""

    def __post_init__(self) -> None:
        if self.method not in INJECTABLE_METHODS:
            raise ValueError(
                f"不可注入的接口: {self.method} (白名单: {INJECTABLE_METHODS})"
            )


@dataclass
class FailureInjector:
    """失败注入器: 规则表 + 周期游标 + 安装/卸载。"""

    rules: List[FailureRule] = field(default_factory=list)
    cycle: int = 0  # 当前周期序号 (runner 每周期更新)
    _call_counts: Dict[str, int] = field(default_factory=dict, repr=False)
    _installed: List[Tuple[Any, str, Any]] = field(default_factory=list, repr=False)

    # ------------------------------------------------------------------
    # 规则构造辅助
    # ------------------------------------------------------------------

    def add(self, rule: FailureRule) -> "FailureInjector":
        self.rules.append(rule)
        return self

    def raise_on(
        self,
        method: str,
        cycles: Optional[Sequence[int]] = None,
        call_indices: Optional[Sequence[int]] = None,
        label: str = "",
        error: Optional[Exception] = None,
    ) -> "FailureInjector":
        """指定周期/调用序号对指定接口抛异常 (缺省 = 全部命中)。"""
        wanted_cycles: Optional[Set[int]] = set(cycles) if cycles else None
        wanted_calls: Optional[Set[int]] = set(call_indices) if call_indices else None
        err = error or RuntimeError(f"injected failure on {method}")

        def when(cycle: int, call_index: int, _a: Dict, _k: Dict) -> bool:
            if wanted_cycles is not None and cycle not in wanted_cycles:
                return False
            if wanted_calls is not None and call_index not in wanted_calls:
                return False
            return True

        return self.add(FailureRule(method, when, err, label or f"raise:{method}"))

    def return_value_on(
        self,
        method: str,
        value: Any,
        cycles: Optional[Sequence[int]] = None,
        call_indices: Optional[Sequence[int]] = None,
        label: str = "",
    ) -> "FailureInjector":
        """指定周期/调用序号返回坏数据 (NaN、空响应、None 等)。"""
        wanted_cycles: Optional[Set[int]] = set(cycles) if cycles else None
        wanted_calls: Optional[Set[int]] = set(call_indices) if call_indices else None

        def when(cycle: int, call_index: int, _a: Dict, _k: Dict) -> bool:
            if wanted_cycles is not None and cycle not in wanted_cycles:
                return False
            if wanted_calls is not None and call_index not in wanted_calls:
                return False
            return True

        return self.add(FailureRule(method, when, value, label or f"value:{method}"))

    def nan_market_data(self, cycles: Sequence[int]) -> "FailureInjector":
        """指定周期 market_data 价格为 NaN (坏数据)。"""

        def action(original: Any, _args: Dict, _kwargs: Dict) -> Any:
            async def wrapped() -> Dict[str, Any]:
                data = await original()
                data["price"] = float("nan")
                return data

            return wrapped()

        return self.add(
            FailureRule(
                "get_market_data",
                lambda cycle, _ci, _a, _k: cycle in set(cycles),
                action,
                "nan_market_data",
            )
        )

    def delayed_bills(self, cycles: Sequence[int]) -> "FailureInjector":
        """指定周期账单为空 (账单滞后), 其余周期透传真实账单。"""
        wanted = set(cycles)

        def action(_original: Any, _args: Dict, _kwargs: Dict) -> Any:
            return []

        return self.add(
            FailureRule(
                "get_trade_bills",
                lambda cycle, _ci, _a, _k: cycle in wanted,
                action,
                "delayed_bills",
            )
        )

    def lost_receipt(
        self,
        order_id_getter: Callable[[], str],
        error: Optional[Exception] = None,
    ) -> "FailureInjector":
        """丢回执: 对指定订单的 get_order_status 抛异常 (确认路径失败)。

        order_id_getter 在命中时求值 (订单 ID 通常在运行期才产生);
        getter 抛异常 (订单尚未产生) 视为未命中。
        """
        err = error or RuntimeError("receipt lost (injected)")

        def when(cycle: int, _ci: int, args: Dict, _k: Dict) -> bool:
            try:
                return args.get("order_id") == order_id_getter()
            except Exception:
                return False

        def action(_original: Any, _args: Dict, _kwargs: Dict) -> Any:
            raise err

        return self.add(
            FailureRule("get_order_status", when, action, "lost_receipt")
        )

    # ------------------------------------------------------------------
    # 安装 / 卸载
    # ------------------------------------------------------------------

    def call_index(self, method: str) -> int:
        return self._call_counts.get(method, 0)

    def _matches(
        self,
        rule: FailureRule,
        call_index: int,
        args: Dict[str, Any],
        kwargs: Dict[str, Any],
    ) -> bool:
        try:
            return bool(rule.when(self.cycle, call_index, args, kwargs))
        except Exception:
            # when 谓词自身异常 (如订单尚未产生) → 视为未命中
            return False

    def install(self, exchange: Any) -> "FailureInjector":
        """把规则包装到 exchange 的 async 方法上 (幂等: 重复 install 先卸载)。"""
        self.uninstall()
        for method in INJECTABLE_METHODS:
            original = getattr(exchange, method, None)
            if original is None or not inspect.iscoroutinefunction(original):
                continue
            rules = [r for r in self.rules if r.method == method]
            if not rules:
                continue

            def _make_wrapper(
                _orig: Any, _rules: List[FailureRule], _method: str
            ) -> Any:
                # 工厂绑定闭包值 (避免循环晚绑定); wrapper 只收 *_args/**_kwargs:
                # 旧实现把 _orig/_rules/_method 写成带默认值的位置参数,
                # 被包装方法以位置参数调用时 (get_trade_bills(symbol, ...)/
                # get_order_status(order_id, symbol)/cancel_order(order_id, ...))
                # 会吸收进这三个形参 → 未命中分支 await _orig(*_args) 变成
                # 调用字符串 → 'str' object is not callable (W4-D6 暴露;
                # W1-O3b/W2-O4 因 TypeError 降级与注入失败降级同形而掩盖)。
                @functools.wraps(_orig)
                async def wrapper(*_args: Any, **_kwargs: Any) -> Any:
                    self._call_counts[_method] = (
                        self._call_counts.get(_method, 0) + 1
                    )
                    call_index = self._call_counts[_method]
                    bound = _bind_args(_orig, _args, _kwargs)
                    for rule in _rules:
                        if not self._matches(rule, call_index, bound, _kwargs):
                            continue
                        # action 若返回可等待对象 (如 wrapped() 协程),
                        # 必须在此消费; 否则调用方拿到的是未被 await 的
                        # 协程对象, GC 时报 "coroutine never awaited"
                        result = self._apply(rule, _orig, _args, _kwargs)
                        if inspect.isawaitable(result):
                            result = await result
                        return result
                    return await _orig(*_args, **_kwargs)

                return wrapper

            setattr(exchange, method, _make_wrapper(original, rules, method))
            self._installed.append((exchange, method, original))
        return self

    def _apply(
        self, rule: FailureRule, original: Any, args: Tuple, kwargs: Dict
    ) -> Any:
        action = rule.action
        if isinstance(action, BaseException):
            raise action
        if callable(action):
            return action(original, _bind_args(original, args, kwargs), kwargs)
        return action

    def uninstall(self) -> None:
        while self._installed:
            target, method, original = self._installed.pop()
            setattr(target, method, original)
        self._call_counts.clear()


def _bind_args(original: Callable, args: Tuple, kwargs: Dict) -> Dict[str, Any]:
    """把位置参数按原方法签名映射为 {参数名: 值}。"""
    try:
        sig = inspect.signature(original)
        names = list(sig.parameters.keys())
    except (TypeError, ValueError):  # pragma: no cover - 内建方法兜底
        return dict(enumerate(args))
    bound: Dict[str, Any] = {}
    for i, value in enumerate(args):
        if i < len(names):
            bound[names[i]] = value
    bound.update(kwargs)
    return bound


def is_nan(value: Any) -> bool:
    """NaN 判定辅助 (断言用)。"""
    try:
        return math.isnan(float(value))
    except (TypeError, ValueError):
        return False
