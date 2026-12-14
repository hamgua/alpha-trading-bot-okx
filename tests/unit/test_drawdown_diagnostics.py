"""回撤总闸诊断与非有限权益输入回归。"""

from pathlib import Path

import pytest

from alpha_trading_bot.core.drawdown_guard import DrawdownGuard
from alpha_trading_bot.exchange.account_service import AccountService


def test_equity_never_falls_back_to_available_margin() -> None:
    response = {
        "code": "0",
        "data": [{"details": [{"ccy": "USDT", "availEq": "5.06", "availBal": "5.06"}]}],
    }
    assert AccountService._get_okx_usdt_equity(response) == 0


@pytest.mark.parametrize("equity", [float("nan"), float("inf"), -float("inf")])
def test_invalid_equity_cannot_poison_high_water(tmp_path: Path, equity: float) -> None:
    guard = DrawdownGuard(data_dir=tmp_path)
    guard.check(100)
    assert guard.check(equity).skipped
    assert guard.check(99).high_water == 100


def test_diagnostics_explains_latched_halt_after_equity_recovers(
    tmp_path: Path,
) -> None:
    guard = DrawdownGuard(threshold=0.3, data_dir=tmp_path)
    guard.check(100)
    guard.check(69)
    restarted = DrawdownGuard(threshold=0.3, data_dir=tmp_path)
    restarted.check(95)
    diagnostic = restarted.diagnostics()
    assert diagnostic["halted"] is True
    assert diagnostic["equity"] == 95
    assert diagnostic["drawdown"] == pytest.approx(0.05)
    assert diagnostic["threshold"] == 0.3
    assert diagnostic["reason"] == "latched_drawdown_halt"
    assert diagnostic["halted_since"] is not None
    assert diagnostic["resume_required"] is True
    assert restarted.check(float("nan")).halted
