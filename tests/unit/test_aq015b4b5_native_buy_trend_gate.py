"""AQ-015 B4④: standard 原生 BUY 趋势/bearish 门禁 (strict, 非 xfail)。

W6b 周期级实跑缺陷: 24h 单边下跌日 (结构 bearish 语境), standard 主通道
AI 原生 BUY 不经任何趋势/bearish 门禁直接开多; AQ-012A 只拦技术翻转
(HOLD→BUY), 不拦 AI 原生 BUY。

修复 (AQ-015 B4④, 参照 AQ-012A 范式): integrator 步骤 1.2 对 "AI 原生
BUY" (非技术翻转产生) 增加趋势对齐门禁——判据与 AQ-012A 完全一致
(24h 涨跌 < -ADAPTIVE_FLIP_MAX_DAILY_DECLINE / 结构方向 short / 结构
因冲突降级 none), 命中即降级 BUY→HOLD 并记录 adjustment; 极端超卖豁免
与 AQ-012A 同口径; STANDARD_NATIVE_BUY_TREND_GATE_ENABLED=false 可关
(默认启用)。

测试分两层 (任务书要求):
- 组件级直调: AISignalIntegrator.process 直接驱动;
- 周期级: tests/harness/ 装置 (真实 TradingBot + FakeExchange +
  SyntheticMarket 单边下跌日), AI 用 IntegratingScriptedAIClient
  (ScriptedAIClient + 真实集成器, 与真实 AIClient.get_signal 同口径)。
"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from alpha_trading_bot.ai import integrator as integrator_module
from alpha_trading_bot.ai.integrator import AISignalIntegrator
from alpha_trading_bot.config.thresholds import (
    STANDARD_NATIVE_BUY_TREND_GATE_ENABLED,
)

from tests.harness.runner import (
    IntegratingScriptedAIClient,
    ScenarioRunner,
    build_harness_config,
)
from tests.harness.synthetic_market import SyntheticMarket


def _make_integrator() -> AISignalIntegrator:
    """全模块真实配置的集成器 (与生产 AIClient 内一致)。"""
    return AISignalIntegrator()


def _down_day_market_data(
    change_percent: float = -3.24, rsi: float = 50.0, atr: float = 0.002
) -> dict:
    """24h 单边下跌日快照 (M1 期望表反例语境)。"""
    price = 60000.0
    return {
        "price": price,
        "change_percent": change_percent,
        "technical": {
            "rsi": rsi,
            "atr_percent": atr,
            "trend_direction": "down",
            "trend_strength": 0.30,
        },
        # 阴跌形状: 从高价向当前价单调下行
        "price_history": [price * (1 + 0.002 * (20 - i)) for i in range(20)],
    }


def _stub_structure(integ: AISignalIntegrator, direction: str, note: str = "") -> None:
    """用桩替换市场结构分析, 隔离测试结构方向子门禁 (AQ-012A 同款)。"""
    analyzer = MagicMock()
    analyzer.analyze.return_value = SimpleNamespace(
        structure="bearish" if direction == "short" else "sideways",
        nearest_support=0.0,
        nearest_resistance=0.0,
        risk_reward_ratio=0.0,
        suggested_direction=direction,
        position_size_factor=0.0,
        htf_structure="unknown",
        htf_note=note,
    )
    integ.market_structure_analyzer = analyzer


@pytest.fixture()
def gate_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """门禁常量取代码默认值 (与运行环境变量解耦)。"""
    monkeypatch.setattr(
        integrator_module, "STANDARD_NATIVE_BUY_TREND_GATE_ENABLED", True
    )
    monkeypatch.setattr(integrator_module, "ADAPTIVE_FLIP_MAX_DAILY_DECLINE", 0.0)


class TestConfigDefaults:
    def test_gate_enabled_by_default(self) -> None:
        assert STANDARD_NATIVE_BUY_TREND_GATE_ENABLED is True


class TestNativeBuyTrendGateComponent:
    """组件级直调: AISignalIntegrator.process。"""

    def test_native_buy_blocked_on_24h_down_day(
        self, gate_defaults: None
    ) -> None:
        """M1 期望表反例: 24h 单边下跌日 AI 原生 BUY 降级 HOLD。"""
        integ = _make_integrator()
        md = _down_day_market_data(change_percent=-3.24)
        result = integ.process(market_data=md, original_signal="BUY", original_confidence=0.75)
        assert result.final_signal == "HOLD", (
            "24h -3.24% 下跌日 AI 原生 BUY 应被趋势对齐门禁降级 HOLD"
        )
        assert any("趋势对齐门禁" in adj for adj in result.adjustments_made), (
            f"应记录趋势对齐门禁 adjustment: {result.adjustments_made}"
        )
        assert any("AQ-015 B4④" in adj for adj in result.adjustments_made)

    def test_positive_24h_change_allows_native_buy(self, gate_defaults: None) -> None:
        """对照组: 24h 为正 → 原生 BUY 不被本门禁拦截 (零回归)。"""
        integ = _make_integrator()
        md = _down_day_market_data(change_percent=+1.5)
        md["technical"]["trend_direction"] = "up"
        md["price_history"] = [60000.0 * (1 - 0.002 * (20 - i)) for i in range(20)]
        result = integ.process(market_data=md, original_signal="BUY", original_confidence=0.75)
        assert result.final_signal == "BUY"
        assert not any("AI原生BUY趋势对齐门禁" in adj for adj in result.adjustments_made)

    def test_missing_change_percent_not_blocked(self, gate_defaults: None) -> None:
        """change_percent 缺失视为未知 → 子门禁 1 不启用 (与 AQ-012A 同口径)。"""
        integ = _make_integrator()
        md = _down_day_market_data()
        md.pop("change_percent")
        result = integ.process(market_data=md, original_signal="BUY", original_confidence=0.75)
        assert not any("AI原生BUY趋势对齐门禁" in adj for adj in result.adjustments_made)

    def test_structure_short_conflict_blocks_native_buy(
        self, gate_defaults: None
    ) -> None:
        """结构方向 short 与开多冲突 → 原生 BUY 拦截 (24h 中性语境)。"""
        integ = _make_integrator()
        _stub_structure(integ, "short")
        md = _down_day_market_data(change_percent=0.5)
        result = integ.process(market_data=md, original_signal="BUY", original_confidence=0.75)
        assert result.final_signal == "HOLD"
        assert any("AQ-015 B4④" in adj for adj in result.adjustments_made)

    def test_structure_conflict_downgrade_blocks_native_buy(
        self, gate_defaults: None
    ) -> None:
        """结构方向因冲突降级 none (htf_note 非空) → 原生 BUY 拦截。"""
        integ = _make_integrator()
        _stub_structure(integ, "none", note="1h=bullish 与 4h=bearish 冲突")
        md = _down_day_market_data(change_percent=0.5)
        result = integ.process(market_data=md, original_signal="BUY", original_confidence=0.75)
        assert result.final_signal == "HOLD"

    def test_gate_disabled_via_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """逃生门: STANDARD_NATIVE_BUY_TREND_GATE_ENABLED=false → 放行。"""
        monkeypatch.setattr(
            integrator_module, "STANDARD_NATIVE_BUY_TREND_GATE_ENABLED", False
        )
        integ = _make_integrator()
        md = _down_day_market_data(change_percent=-3.24)
        result = integ.process(market_data=md, original_signal="BUY", original_confidence=0.75)
        assert not any("AI原生BUY趋势对齐门禁" in adj for adj in result.adjustments_made)

    def test_technical_flip_not_double_blocked(
        self, gate_defaults: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """技术翻转 BUY 不归本门禁管 (AQ-012A 翻转段已拦, 避免双重拦截)。

        AQ-012A 关闭时翻转 BUY 不应再被 B4④ 原生门禁二次拦截
        (technically_flipped 排除), 保证两门禁语义边界清晰。
        """
        monkeypatch.setattr(
            integrator_module, "ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED", False
        )
        integ = _make_integrator()
        integ.adaptive_buy = MagicMock()
        integ.adaptive_buy.should_buy.return_value = SimpleNamespace(
            can_buy=True, mode="trend_confirmation", confidence=0.7333
        )
        md = _down_day_market_data(change_percent=-3.24)
        result = integ.process(market_data=md, original_signal="HOLD", original_confidence=0.58)
        assert not any("AI原生BUY趋势对齐门禁" in adj for adj in result.adjustments_made)

    def test_extreme_oversold_rebound_exempted(
        self, gate_defaults: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """极端超卖 (RSI≤10) + oversold_rebound 抄底通道豁免 (AQ-012A 同口径)。"""
        integ = _make_integrator()
        integ.adaptive_buy = MagicMock()
        integ.adaptive_buy.should_buy.return_value = SimpleNamespace(
            can_buy=True, mode="oversold_rebound", confidence=0.80
        )
        md = _down_day_market_data(change_percent=-3.24, rsi=8.0)
        result = integ.process(market_data=md, original_signal="BUY", original_confidence=0.75)
        assert not any("AI原生BUY趋势对齐门禁" in adj for adj in result.adjustments_made)


class TestAtrGateOversoldDipExemption:
    """AQ-015 风审 P2-2 锚定: ⑫-a 的 oversold_rebound 拄底豁免有意宽于
    ④/AQ-012A 的 extreme_oversold (RSI≤10) 口径。

    备案理由 (integrator.py 步骤 1.3 注释): 超卖拄底通道在
    2026-11-24 底部捕获系列修复中已被审定为 RSI 21.4 等非极端超卖
    语境下仍可通行 (自带半仓+1h 动量守卫+每日上限+ATR 止损兜底);
    收紧到 RSI≤10 会回退该已审定语义。本组测试把该差异双向锚定:
    拄底通道豁免生效 / 非拄底语境同条件仍被拦。
    """

    def _high_atr_market_data(self, rsi: float = 21.4) -> dict:
        return {
            "price": 60685.0,
            "price_history": [60600.0] * 20,
            "technical": {
                "rsi": rsi,
                "atr_percent": 0.0107,  # 1.07% > MAX_TRADE_ATR_PERCENT (0.55%)
            },
        }

    def test_oversold_rebound_exempt_without_extreme_rsi(self) -> None:
        """mode=oversold_rebound + RSI 21.4 (非极端超卖) + 高 ATR →
        原生 BUY 不被 ⑫-a 降级 (有意保留的宽口径, 与既有底部捕获
        测试语境一致)。"""
        integ = _make_integrator()
        integ.adaptive_buy = MagicMock()
        integ.adaptive_buy.should_buy.return_value = SimpleNamespace(
            can_buy=True, mode="oversold_rebound", confidence=0.40
        )
        result = integ.process(
            market_data=self._high_atr_market_data(rsi=21.4),
            original_signal="BUY",
            original_confidence=0.70,
        )
        assert result.final_signal == "BUY"
        assert not any("ATR 开仓门禁" in adj for adj in result.adjustments_made)

    def test_non_dip_mode_still_blocked_at_high_atr(self) -> None:
        """对照组: 同语境非拄底模式 (trend_confirmation) → ⑫-a 仍拦截,
        证明豁免由 oversold_rebound 通道触发而非门禁失效。"""
        integ = _make_integrator()
        integ.adaptive_buy = MagicMock()
        integ.adaptive_buy.should_buy.return_value = SimpleNamespace(
            can_buy=True, mode="trend_confirmation", confidence=0.40
        )
        result = integ.process(
            market_data=self._high_atr_market_data(rsi=21.4),
            original_signal="BUY",
            original_confidence=0.70,
        )
        assert result.final_signal == "HOLD"
        assert any("ATR 开仓门禁" in adj for adj in result.adjustments_made)


class TestPositionCloseSemanticsExempt:
    """AQ-015 风审 P2-1 反例: 持仓+平仓语义信号不被 ④/⑫-a 降级。

    bot prompt 持仓语义 (bot.py 平仓分支): 空仓+BUY=平空、多仓+
    SHORT=平多 —— 这些信号永远不会新开仓, 若被门禁降级 HOLD 会错过
    保护性离场/止盈。每个反例配同语境的无持仓对照组, 证明拦截条件
    确实在场 (门禁非空洞) 且豁免由持仓语境触发。
    """

    @pytest.mark.asyncio
    async def test_cycle_close_short_not_downgraded_on_down_day(self) -> None:
        """24h 下跌日持空 + AI 平空 BUY → 不被 ④ 降级, 正常平空。"""
        market = SyntheticMarket(
            phases=[("down", 130)],
            base_price=60000.0,
            bar_pct=0.0015,  # 24h ≈ -3.5% 负涨跌日 (④ 语境)
            base_time=datetime(2026, 1, 1),
        )
        runner = ScenarioRunner(
            market,
            ai_client=IntegratingScriptedAIClient(
                [
                    {"signal": "SHORT", "confidence": 0.9},  # 周期1: 开空
                    {"signal": "HOLD", "confidence": 0.5},  # 周期2: 持有
                    {"signal": "BUY", "confidence": 0.9},  # 周期3: 平空
                ]
            ),
            config=build_harness_config(
                min_confidence_open=0.0,
                min_confidence_close=0.0,  # 隔离考察门禁, 不考察置信度
                daily_open_limit=99,
            ),
        )
        result = await runner.run(3)
        assert not result.cycle_errors(), f"周期异常: {result.cycle_errors()}"
        # 前置: 周期1 确实开出空仓 (反例语境成立)
        assert result.cycles[0].local_has_position, "前置: 应先开出空仓"
        close_cycle = result.cycles[2]
        assert close_cycle.action == "close", (
            f"P2-1 反例: 24h 下跌日持空平空 BUY 不应被 ④ 降级 "
            f"(action={close_cycle.action}, detail={close_cycle.detail})"
        )
        assert not result.logs_with("AI原生BUY趋势对齐门禁"), (
            "持仓语境下 ④ 门禁应跳过 (只拦新开仓)"
        )

    @pytest.mark.asyncio
    async def test_cycle_close_long_not_downgraded_on_high_atr_day(self) -> None:
        """高波动日 (ATR>0.55%) 持多 + AI 平多 SHORT → 不被 ⑫-a 降级,
        正常平多。预置多仓 (FakeExchange 仓位状态直插) 避开开仓链路
        对平仓语境的干扰。"""
        from tests.harness.fake_exchange import FakeExchange

        market = SyntheticMarket(
            phases=[("flat", 122)],
            base_price=60000.0,
            bar_pct=0.003,
            wick=0.006,  # ATR ≈ 1.2% > 0.55% (⑫-a 语境), 横盘非超卖
            base_time=datetime(2026, 1, 1),
        )
        exchange = FakeExchange(market, symbol="BTC/USDT:USDT", balance=1000.0)
        # 预置多仓 (入场价=当前价, PnL≈0, 隔离止损/冷却语义)
        exchange._pos_amount = 0.02
        exchange._pos_side = "long"
        exchange._pos_entry = market.price
        runner = ScenarioRunner(
            market,
            ai_client=IntegratingScriptedAIClient(
                [{"signal": "SHORT", "confidence": 0.9}]  # 平多
            ),
            config=build_harness_config(
                min_confidence_open=0.0,
                min_confidence_close=0.0,
                daily_open_limit=99,
            ),
            exchange=exchange,
        )
        result = await runner.run(1)
        assert not result.cycle_errors(), f"周期异常: {result.cycle_errors()}"
        cycle = result.cycles[0]
        assert cycle.action == "close", (
            f"P2-1 反例: 高波动日持多平多 SHORT 不应被 ⑫-a 降级 "
            f"(action={cycle.action}, detail={cycle.detail})"
        )
        assert not result.logs_with("ATR 开仓门禁"), (
            "持仓语境下 ⑫-a 门禁应跳过 (只拦新开仓)"
        )

    @pytest.mark.asyncio
    async def test_high_atr_gate_active_without_position_control(self) -> None:
        """对照组: 同高波动语境无持仓 + AI SHORT → ⑫-a 仍拦截,
        证明上面反例的豁免确由持仓语境触发而非门禁失效。"""
        market = SyntheticMarket(
            phases=[("flat", 122)],
            base_price=60000.0,
            bar_pct=0.003,
            wick=0.006,
            base_time=datetime(2026, 1, 1),
        )
        runner = ScenarioRunner(
            market,
            ai_client=IntegratingScriptedAIClient(
                [{"signal": "SHORT", "confidence": 0.9}]
            ),
            config=build_harness_config(
                min_confidence_open=0.0,
                min_confidence_close=0.0,
                daily_open_limit=99,
            ),
        )
        result = await runner.run(1)
        assert not result.cycle_errors(), f"周期异常: {result.cycle_errors()}"
        assert result.cycles[0].action != "open_short", (
            "无持仓 + 高波动 SHORT 应被 ⑫-a 拦截 (对照组)"
        )
        assert result.logs_with("ATR 开仓门禁"), (
            "对照组应命中 ⑫-a 归因日志 (证明门禁在场)"
        )


class TestNativeBuyTrendGateCycle:
    """周期级: tests/harness/ 装置驱动 (真实 TradingBot 主通道)。"""

    @pytest.mark.asyncio
    async def test_cycle_native_buy_blocked_on_down_day(self) -> None:
        """24h 单边下跌日 + AI 原生 BUY 90% → 周期级不开多。"""
        market = SyntheticMarket(
            phases=[("down", 130)],
            base_price=60000.0,
            bar_pct=0.0008,  # 24h ≈ -1.9%: 负涨跌日, 不触发持续下跌严重阻断
            base_time=datetime(2026, 1, 1),
        )
        runner = ScenarioRunner(
            market,
            ai_client=IntegratingScriptedAIClient(
                [{"signal": "BUY", "confidence": 0.9}]
            ),
        )
        result = await runner.run(1)
        assert not result.cycle_errors(), f"周期异常: {result.cycle_errors()}"
        assert result.cycles[0].action != "open_long", (
            "M1 反例: 24h 单边下跌日 AI 原生 BUY 不得开多"
        )
        gate_logs = result.logs_with("AI原生BUY趋势对齐门禁")
        assert gate_logs, (
            "周期级应命中 AI 原生 BUY 趋势对齐门禁 "
            f"(信号={result.cycles[0].signal}, action={result.cycles[0].action})"
        )

    @pytest.mark.asyncio
    async def test_cycle_native_buy_allowed_on_up_day(self) -> None:
        """对照组: 24h 上涨日 + AI 原生 BUY → 正常开多 (零回归)。

        min_confidence_open=0 关置信度门禁以隔离考察趋势门禁 (集成层
        对单调上涨日的既有折扣链与本门禁无关)。
        """
        from tests.harness.runner import build_harness_config

        market = SyntheticMarket(
            phases=[("up", 130)],
            base_price=60000.0,
            bar_pct=0.003,  # ATR < 0.55%, 不触发 ATR 开仓门禁
            base_time=datetime(2026, 1, 1),
        )
        runner = ScenarioRunner(
            market,
            ai_client=IntegratingScriptedAIClient(
                [{"signal": "BUY", "confidence": 0.9}]
            ),
            config=build_harness_config(min_confidence_open=0.0),
        )
        result = await runner.run(1)
        assert not result.cycle_errors(), f"周期异常: {result.cycle_errors()}"
        assert result.cycles[0].action == "open_long", (
            f"对照组应正常开多: action={result.cycles[0].action}, "
            f"detail={result.cycles[0].detail}"
        )
        assert not result.logs_with("AI原生BUY趋势对齐门禁")