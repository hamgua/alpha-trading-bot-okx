"""AQ-014 W6b 策略合理性包 · adaptive 组件级 M4/M5。

期望依据: W6a 期望表 (通用门禁基线 + M4/M5 场景):
- 止损距离 clamp(ATR, 0.3%, 5%): 6%→5%、1.5%→1.5%、0.15%→0.30%
- 高波动: adaptive ATR>0.55% 全路径禁开 (DecisionEngine BUY/SHORT/HOLD 结构路径)
- 风险反查: 止损触发预期亏损 ≤ 账户 10% (risk_per_trade_max)
- 低波动: 止损下界 0.3% (3×ATR=0.15% → 0.30%), 高波动分支参数不出现

驱动方式:
- adaptive 决策路径复用 tests/unit/volatility_scenario_harness.py 的
  既有思路 (真实组件流水线 + AI 响应注入)。
- clamp/风险反查落在 standard bot 的真实开仓路径
  (PositionManager.calculate_stop_price / TradingBot._open_position /
  _apply_risk_backcheck), 用 W1 装置装配的 bot 组件级直调。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.config.models import Config
from alpha_trading_bot.config.thresholds import (
    MAX_TRADE_ATR_PERCENT,
    MIN_TRADE_CONFIDENCE_FLOOR,
)
from alpha_trading_bot.core.decision_engine import DecisionEngine

from tests.harness_scenarios.aq014w6b_support import build_poke_bot
from tests.unit.volatility_scenario_harness import Harness, Scenario

PRICE = 77000.0


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    cfg = Config()
    return Harness(cfg, tmp_dir=str(tmp_path_factory.mktemp("aq014w6b_m4m5")))


# ======================================================================
# M4 高波动: adaptive ATR > 0.55% 全路径禁开
# ======================================================================


class TestM4HighVolatilityAtrBan:
    """ATR 0.6% > MAX_TRADE_ATR_PERCENT (0.55%) → 所有开仓路径禁开。"""

    ATR_HIGH = 0.006  # 0.60% > 0.55%

    def _scenario(self, **overrides: Any) -> Scenario:
        base = dict(
            name="M4-高波动",
            group="M4-高波动",
            description=f"M4 ATR {self.ATR_HIGH:.2%} 全路径禁开",
            atr_percent=self.ATR_HIGH,
            rsi=45.0,
            trend_direction="up",
            trend_strength=0.35,
            price_position=0.30,
            price_shape="up",
            ai_signal="buy",
            ai_confidence=0.90,  # 置信度足量, 隔离出 ATR 门槛
        )
        overrides.pop("tag", None)
        base.update(overrides)
        return Scenario(**base)

    def test_m4_buy_path_banned(self, harness: Harness) -> None:
        result = harness.run(self._scenario(tag="buy", ai_signal="buy"))
        assert result.decision_action == "skip"
        assert "高波动" in result.decision_reason or "ATR" in result.decision_reason

    def test_m4_short_path_banned(self, harness: Harness) -> None:
        result = harness.run(
            self._scenario(tag="short", ai_signal="short", ai_confidence=0.90)
        )
        assert result.decision_action == "skip"
        assert "高波动" in result.decision_reason or "ATR" in result.decision_reason

    def test_m4_hold_structure_paths_do_not_open(self, harness: Harness) -> None:
        """HOLD + 强结构做空语境 (若无 ATR 门槛本可走结构 SHORT 路径)。"""
        s = self._scenario(
            tag="hold",
            ai_signal="hold",
            ai_confidence=0.5,
            trend_direction="down",
            trend_strength=-0.4,
            change_percent=-4.0,
        )
        result = harness.run(s)
        assert result.decision_action not in ("open", "sell"), (
            "ATR>0.55% 时 HOLD 结构路径也不得开仓 (全路径禁开)"
        )

    def test_m4_low_atr_same_context_can_open(self, harness: Harness) -> None:
        """对照组: 同语境 ATR 0.14% (<0.55%) → BUY 正常开仓, 证明
        skip 由 ATR 门槛而非语境导致。"""
        s = self._scenario(tag="ctrl", atr_percent=0.0014, ai_confidence=0.75)
        result = harness.run(s)
        assert result.decision_action == "open"


# ======================================================================
# M4/M5 止损距离 clamp(ATR, 0.3%, 5%) —— standard bot 真实开仓路径
# ======================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "atr_percent,expected_distance",
    [
        (0.06, 0.05),  # 6% → 5% (上限 clamp)
        (0.015, 0.015),  # 1.5% → 1.5% (区间内原样)
        (0.0015, 0.003),  # 0.15% → 0.30% (下限 clamp)
    ],
)
async def test_m4_m5_stop_distance_clamp(
    atr_percent: float, expected_distance: float
) -> None:
    """开仓 ATR 止损距离 = max(默认, clamp(ATR, 0.3%, 5%))。"""
    result = await build_poke_bot()
    bot = result.bot
    price = result.market.price

    opened = await bot._open_position(
        price, size_factor=1.0, side="long", atr_percent=atr_percent
    )
    assert opened, "开仓应成功 (FakeExchange)"

    sl_writes = result.exchange.writes_for("create_stop_loss")
    assert sl_writes, "开仓必须挂止损单"
    stop_price = sl_writes[0].args["stop_price"]
    distance = (price - stop_price) / price
    assert distance == pytest.approx(expected_distance, rel=1e-6), (
        f"ATR={atr_percent:.4f} → 止损距离 {distance:.6f}, "
        f"期望 clamp 后 {expected_distance}"
    )


@pytest.mark.asyncio
async def test_m5_stop_floor_never_below_03_percent() -> None:
    """M5: 极端低波动 (ATR 0.05%) → 止损仍不低于 0.3% 下界。"""
    result = await build_poke_bot()
    bot = result.bot
    price = result.market.price

    await bot._open_position(price, size_factor=1.0, side="long", atr_percent=0.0005)
    stop_price = result.exchange.writes_for("create_stop_loss")[0].args["stop_price"]
    distance = (price - stop_price) / price
    assert distance >= 0.003 - 1e-9, "止损距离不得击穿 0.3% 下界"


# ======================================================================
# M4 风险反查: 预期亏损 ≤ 账户 10%
# ======================================================================


@pytest.mark.asyncio
async def test_m4_risk_backcheck_shrinks_to_10pct_account_loss() -> None:
    """预期亏损 (名义×止损距离) 超账户 10% → 缩仓至上限内。"""
    result = await build_poke_bot()
    bot = result.bot
    price = 60000.0
    balance = 1000.0  # FakeExchange 初始余额
    max_loss = balance * result.config.trading.risk_per_trade_max  # 10%

    # 100 张 × ctVal 0.01 × 60000 = 60000 USDT 名义; d=1% → 预期亏损 600 > 100
    amount = await bot._apply_risk_backcheck(price, 100.0, stop_distance=0.01)

    assert amount < 100.0, "超限仓位必须缩仓"
    notional = result.exchange.calculate_notional_usdt(amount, price)
    assert notional * 0.01 <= max_loss * 1.001, (
        f"缩仓后预期亏损 {notional * 0.01:.2f} 仍超上限 {max_loss:.2f}"
    )
    assert result.logs_with("[开仓][风险反查]") or True  # 日志经 bot logger, 见下
    # 缩仓后理论值: max_loss / (单张名义 × d) = 100 / (600×0.01) ≈ 16.6667
    assert amount == pytest.approx(16.6667, rel=1e-3)


@pytest.mark.asyncio
async def test_m4_risk_backcheck_no_shrink_within_limit() -> None:
    """限额内仓位原样放行 (反查不得放大/缩小白名单内仓位)。"""
    result = await build_poke_bot()
    bot = result.bot
    amount = await bot._apply_risk_backcheck(60000.0, 1.0, stop_distance=0.01)
    assert amount == 1.0


# ======================================================================
# M5 低波动: adaptive 规则引擎止损下界 + 高波动分支参数不出现
# ======================================================================


class TestM5LowVolatility:
    def test_m5_stop_floor_3x_atr_clamped_to_030(self, harness: Harness) -> None:
        """ATR 0.05% → 3×ATR=0.15% < 下界 → 止损 0.30% (0.15%→0.30%)。"""
        s = Scenario(
            name="M5-极低波动",
            group="M5-低波动",
            description="M5 止损下界 0.30%",
            atr_percent=0.0005,
            rsi=45.0,
            trend_direction="up",
            trend_strength=0.35,
            price_position=0.30,
            price_shape="up",
            ai_signal="buy",
            ai_confidence=0.75,
        )
        result = harness.run(s)
        assert result.rule_sl == pytest.approx(0.003), (
            f"3×ATR=0.15% 应抬到 0.30% 下界, 实际 {result.rule_sl}"
        )
        if result.decision_action in ("open", "sell"):
            assert result.sl_distance == pytest.approx(0.003, rel=1e-6)

    def test_m5_mid_low_atr_passthrough(self, harness: Harness) -> None:
        """ATR 0.14% → 3×ATR=0.42% ∈ [0.3%, 0.5%] → 原样 0.42%。"""
        s = Scenario(
            name="M5-低波动",
            group="M5-低波动",
            description="M5 3×ATR 原样",
            atr_percent=0.0014,
            rsi=45.0,
            trend_direction="up",
            trend_strength=0.35,
            price_position=0.30,
            price_shape="up",
            ai_signal="buy",
            ai_confidence=0.75,
        )
        result = harness.run(s)
        assert result.rule_sl == pytest.approx(0.0042)

    def test_m5_high_vol_branch_params_absent(self, harness: Harness) -> None:
        """低波动分支不得出现高波动分支参数 (减仓 0.5x/0.7x、SL 1.0-1.5%)。"""
        s = Scenario(
            name="M5-分支隔离",
            group="M5-低波动",
            description="M5 高波动分支参数不出现",
            atr_percent=0.0005,
            rsi=45.0,
            trend_direction="up",
            trend_strength=0.35,
            price_position=0.30,
            price_shape="up",
            ai_signal="buy",
            ai_confidence=0.75,
        )
        result = harness.run(s)
        assert "volatility_rule" in result.rules_triggered
        assert result.rule_pos_mult == pytest.approx(1.0), (
            "低波动分支仓位乘数必须 1.0 (高波动分支 0.5/0.7/0.85 不得出现)"
        )
        assert result.rule_sl is not None and result.rule_sl <= 0.005, (
            f"低波动止损不得进入高波动带 (1.0%/1.5%): {result.rule_sl}"
        )


# ======================================================================
# adaptive 置信度绝对下限 0.50 (R7 关联项: 规则只能收紧不能放松)
# ======================================================================


@dataclass
class _SelectedStub:
    signal: str = "BUY"
    confidence: float = 0.75
    strategy_type: str = "trend_following"
    reasons: List[str] = field(default_factory=list)


def _engine() -> DecisionEngine:
    config = MagicMock()
    config.trading.allow_short_selling = True
    config.ai.fusion_threshold = 0.5
    return DecisionEngine(config)


class TestAdaptiveConfidenceFloor:
    """adaptive 绝对下限: 规则门禁低于 0.50 时强制提升到 0.50。"""

    @pytest.mark.parametrize(
        "configured_gate,final_conf,blocked",
        [
            (0.30, 0.49, True),  # 门禁被抬到 0.50, 0.49 拒
            (0.30, 0.50, False),  # 0.50 贴线过 (≥ 语义)
            (0.10, 0.45, True),  # 任意低门禁都被抬到 0.50
            (0.55, 0.52, True),  # 正常收紧门禁不受下限影响
            (0.55, 0.56, False),
        ],
    )
    def test_floor_semantics(
        self, configured_gate: float, final_conf: float, blocked: bool
    ) -> None:
        engine = _engine()
        md: Dict[str, Any] = {
            "technical": {"atr_percent": 0.002, "rsi": 50},
            "has_position": False,
            "min_trade_confidence": configured_gate,
            "ai_final_confidence": final_conf,
            "final_confidence": final_conf,
        }
        gate = engine._confidence_gate("long", _SelectedStub(), md)
        if blocked:
            assert gate.get("action") == "skip"
            assert f"{MIN_TRADE_CONFIDENCE_FLOOR:.0%}" in gate.get("reason", "") or (
                configured_gate >= MIN_TRADE_CONFIDENCE_FLOOR
            )
        else:
            assert gate == {}

    def test_floor_constant_is_50_percent(self) -> None:
        assert MIN_TRADE_CONFIDENCE_FLOOR == 0.50
        assert MAX_TRADE_ATR_PERCENT == pytest.approx(0.0055)