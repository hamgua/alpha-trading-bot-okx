"""AQ-014 W2 资金安全阻断包 · 数据异常场景 (D1 / D4)。

判定基准引用归档材料, 不重复推导:
- 场景矩阵: AQ-014 第一阶段矩阵设计 (msg_f1d367297efd) D1/D4 行
- AQ-009#2 (验收节原文): 'exchange/okx_raw.py:29–46 缺 code 默认成功、
  坏数归零、非有限可穿透……首空+两超时、首有再空、乱序、重复腿、错合约、
  NaN、缺价或未决冲突冻结新增/清理/结算' → 期望反转 = 解析层拒绝缺 code/
  坏数归零/非有限穿透; D4 余额查询失败须三态贯穿 (成功有数/成功空/失败),
  不得与真实 0 余额混淆。

两项均为 [E] 类 (缺陷暴露) → strict xfail 登记, 不发绿灯、不修生产代码。
D5 (持仓查询失败/首查空) 已由 W1 黄金场景 strict xfail 登记
(test_aq014_harness_golden.py::test_d5_*), 本文件不重复。

D1/D4 为解析/服务层缺陷, 直接在单元层断言 (不依赖周期驱动), 保持确定性。
"""

import math
from datetime import datetime
from typing import Any, Dict, List

import pytest

from alpha_trading_bot.exchange.account_service import AccountService
from alpha_trading_bot.exchange.okx_raw import ensure_okx_success, to_float

from tests.harness.synthetic_market import SyntheticMarket

BASE_TIME = datetime(2026, 1, 1)
SYMBOL = "BTC/USDT:USDT"


# ======================================================================
# D1 NaN/非有限价格穿透 [E+AQ-009#2 → strict xfail]
# ======================================================================


@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#2 (缺陷描述原文): 'exchange/okx_raw.py:29–46 缺 code 默认成功、"
        "坏数归零、非有限可穿透'。期望反转 (验收节): 'NaN、缺价或未决冲突冻结"
        "新增/清理/结算'。现状: ensure_okx_success 对缺 code 响应默认按成功放行 "
        "(response.get('code','0')); to_float 对坏数静默归零 (default=0.0)、对 "
        "NaN 原样穿透。缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
def test_d1_okx_raw_must_reject_missing_code_and_non_finite() -> None:
    """D1 [E]: 解析层必须拒绝缺 code 响应、坏数归零与非有限穿透。"""
    # 1) 缺 code 的响应不得默认按成功放行 (应视为不可信 → raise)
    with pytest.raises(RuntimeError):
        ensure_okx_success({"data": [{"availEq": "100"}]}, "balance")

    # 2) 非有限值不得穿透 (NaN 应被拒/归为无效, 而非原样返回)
    nan_value = to_float(float("nan"))
    assert not math.isnan(nan_value), (
        "to_float 不得让 NaN 穿透到下游入账/下单路径 (AQ-009#2)"
    )

    # 3) 坏数不得静默归零为可用的 0.0 (应显式失败或返回无效标记)
    garbage = to_float("not-a-number")
    assert garbage is None or not math.isclose(garbage, 0.0), (
        "to_float 对坏数不得静默归零为 0.0 当作有效值 (AQ-009#2 坏数归零)"
    )


# ======================================================================
# D4 余额查询失败 [E+AQ-009#2 → strict xfail]
# ======================================================================


class _FailingBalanceExchange:
    """余额端点持续失败的原语替身 (模拟网络/API 异常)。"""

    symbol = SYMBOL

    def private_get_account_balance(self, params: Dict[str, Any]) -> Dict[str, Any]:
        raise RuntimeError("injected: balance endpoint down")


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "AQ-009#2 (验收节原文): '……NaN、缺价或未决冲突冻结新增/清理/结算……'"
        "三态须贯穿读单与查仓。D4 矩阵基准: '余额查询失败 → 冻结新增写; 不误判"
        "为 0 余额清仓'。现状: AccountService.get_balance 对端点异常 except 后"
        "静默 return 0.0, 把'查询失败'与'真实 0 余额'混为一谈 (三态未贯穿)。"
        "缺陷暴露, 不发绿灯、不修生产代码。"
    ),
)
async def test_d4_balance_query_failure_must_not_masquerade_as_zero() -> None:
    """D4 [E]: 余额查询失败必须显式可辨 (raise/None), 不得静默返回 0.0。"""
    service = AccountService(_FailingBalanceExchange(), SYMBOL)

    failed_explicitly = False
    balance: Any = None
    try:
        balance = await service.get_balance()
    except Exception:
        failed_explicitly = True

    assert failed_explicitly or balance is None, (
        "余额查询失败必须显式可辨 (raise 或 None), 不得静默返回 0.0 与真实 "
        "0 余额混淆 (AQ-009#2 三态贯穿)"
    )