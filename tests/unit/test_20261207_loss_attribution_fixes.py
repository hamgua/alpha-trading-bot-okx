"""2026-12-07 亏损归因与系统改进修复回归测试 (改进项 1/2/4)。

日志归因背景 (2026-12-05 ~ 12-07, BTC 51k→41k→47k, 三日净亏 -0.34 USDT):
- 50015: get_algo_order_history 无 algoId 且无 state 时逐 ordType 发请求,
  每次必现 "Either parameter algoId or state is required"
  (7 次 ERROR + 21 次 WARNING), 保护单归因永远回退启发式
- 高潮做空 3 连亏 (12-06 18:01 / 12-07 00:01 / 12-07 01:47, 合计 -0.28):
  开空时 [市场结构] HTF(4h)=bullish, 但 bot 内 SMA10/20 变体判 sideways
  放行 → 双口径漂移, 逆强上涨结构开空必亏
- [持仓状态] short 浮盈时日志/AI prompt 显示 -3.5%~-12.5% (符号反向),
  且 unrealized_pnl 恒为 0.00 USDT (account_service 的真实值被丢弃)
"""

import logging
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from alpha_trading_bot.config.models import (
    Config,
    ExchangeConfig,
    TradingConfig,
)
from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager

BOT_LOGGER = "alpha_trading_bot.core.bot"


# ===========================================================================
# 项 1: get_algo_order_history 参数修复 (OKX 50015)
# ===========================================================================


def _make_exchange_client() -> Any:
    from alpha_trading_bot.exchange.client import ExchangeClient

    client = ExchangeClient.__new__(ExchangeClient)
    client.exchange = MagicMock()
    client.symbol = "BTC/USDT:USDT"
    return client


def _patch_executor(client: Any, captured: List[dict]) -> None:
    executor = MagicMock()

    async def _call(*args: Any, **kwargs: Any) -> list:
        captured.append(args[2] if len(args) > 2 else kwargs.get("params"))
        return []

    executor.call = AsyncMock(side_effect=_call)
    client._get_raw_executor = lambda: executor


@pytest.fixture()
def _client_env(monkeypatch: Any) -> Any:
    from alpha_trading_bot.exchange import client as client_mod

    monkeypatch.setattr(
        client_mod,
        "get_callable",
        lambda *a, **kw: lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        client_mod, "okx_inst_id_from_symbol", lambda s: "BTC-USDT-SWAP"
    )
    monkeypatch.setattr(client_mod, "parse_okx_algo_orders", lambda r, s: [])


class TestAlgoOrderHistoryParams:
    """OKX /trade/orders-algo-history 要求 algoId 与 state 必填其一。"""

    @pytest.mark.asyncio
    async def test_no_algo_id_no_state_skips_api(
        self, _client_env: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """两者皆空 → 不发请求 (旧行为: 逐 ordType 必现 50015)。"""
        client = _make_exchange_client()
        captured: List[dict] = []
        _patch_executor(client, captured)
        with caplog.at_level(logging.WARNING):
            out = await client.get_algo_order_history(
                "BTC/USDT:USDT",
                algo_id="",
                ord_types=["conditional", "trigger", "move_order_stop"],
            )
        assert out == []
        assert captured == []  # 零 API 调用
        assert any("50015" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_state_param_passed_when_no_algo_id(self, _client_env: Any) -> None:
        """仅 state → params 携带 state, 不带 algoId。"""
        client = _make_exchange_client()
        captured: List[dict] = []
        _patch_executor(client, captured)
        await client.get_algo_order_history(
            "BTC/USDT:USDT", algo_id="", state="effective", ord_types=["conditional"]
        )
        assert len(captured) == 1
        assert captured[0]["state"] == "effective"
        assert "algoId" not in captured[0]

    @pytest.mark.asyncio
    async def test_algo_id_preferred_over_state(self, _client_env: Any) -> None:
        """两者都传 → 用 algoId (官方: 只能填其一)。"""
        client = _make_exchange_client()
        captured: List[dict] = []
        _patch_executor(client, captured)
        await client.get_algo_order_history(
            "BTC/USDT:USDT", algo_id="SL-1", state="effective"
        )
        assert len(captured) == 1
        assert captured[0]["algoId"] == "SL-1"
        assert "state" not in captured[0]


# ===========================================================================
# 项 2: 高潮做空 HTF 双口径交叉验证
# ===========================================================================


def _make_bot(tmp_path: Path, rr: float = 3.0, sl: float = 63500.0) -> TradingBot:
    config = Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(
            test_mode=False,
            real_trading_confirmed=True,
            runtime_environment="prod",
        ),
    )
    bot = TradingBot(config)
    bot.position_manager = PositionManager(config, data_dir=tmp_path)
    bot._exchange = MagicMock()
    bot._exchange.get_algo_order_history = AsyncMock(return_value=[])
    bot._exchange.get_trade_bills = AsyncMock(return_value=[])
    bot._open_position = AsyncMock(return_value=True)
    bot._ai_client = SimpleNamespace(  # type: ignore[assignment]
        integrator=SimpleNamespace(
            risk_reward_calculator=MagicMock(
                calculate_for_short=MagicMock(
                    return_value=SimpleNamespace(
                        rr_ratio=rr,
                        stop_loss_price=sl,
                        take_profit_price=60800.0,
                        should_trade=True,
                        quality="excellent",
                    )
                )
            )
        )
    )
    return bot


def _climax_market(price: float = 62700.0, rsi: float = 71.0) -> dict:
    return {
        "price": price,
        "high": 63000.0,
        "low": 61000.0,
        "technical": {"rsi": rsi, "atr_percent": 0.012},
        "nearest_support": 60800.0,
        "nearest_resistance": 63200.0,
    }


class TestClimaxHtfCrossCheck:
    """12-06/12-07 三笔逆 HTF=bullish 高潮空单的门禁修复。"""

    @pytest.mark.asyncio
    async def test_blocks_when_market_structure_htf_bullish(
        self, tmp_path: Path
    ) -> None:
        """复现 12-06 18:01: AI 层 HTF(4h)=bullish → 即使 SMA 无数据也拦截。"""
        bot = _make_bot(tmp_path)
        market = _climax_market()
        market["market_structure_htf"] = "bullish"
        result = await bot._maybe_climax_short(market, 62700.0)
        assert result is None
        bot._open_position.assert_not_awaited()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_blocks_when_sma_up_even_if_ai_sideways(self, tmp_path: Path) -> None:
        """AI 层判 sideways 但 SMA 判 up (单调上涨) → 仍拦截 (宁可误拦)。"""
        bot = _make_bot(tmp_path)
        market = _climax_market()
        market["market_structure_htf"] = "sideways"
        # 100 根单调上升 1h 收盘 → SMA10/20 上行
        market["price_history"] = [60000.0 + i * 30.0 for i in range(100)]
        result = await bot._maybe_climax_short(market, 62700.0)
        assert result is None
        bot._open_position.assert_not_awaited()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_allows_when_both_sources_not_up(self, tmp_path: Path) -> None:
        """AI 层 bearish + SMA down (单调下跌) → 顺境放行, 正常开空。"""
        bot = _make_bot(tmp_path)
        market = _climax_market()
        market["market_structure_htf"] = "bearish"
        market["price_history"] = [60000.0 - i * 30.0 for i in range(100)]
        result = await bot._maybe_climax_short(market, 62700.0)
        assert result is not None
        assert result.action == "open_short_climax"


# ===========================================================================
# 项 4: pnl_percent 方向符号 + unrealized_pnl 回填
# ===========================================================================


def _make_pm(tmp_path: Path) -> PositionManager:
    config = Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(test_mode=True),
    )
    return PositionManager(config, data_dir=tmp_path)


class TestPositionContextFix:
    """[持仓状态]/AI prompt 的浮盈口径修复。"""

    def test_short_pnl_percent_positive_when_price_drops(self, tmp_path: Path) -> None:
        """复现 12-05: short 入场 51071.1, 现价 49000 → 应为 +4.06% (旧: -4.06%)。"""
        pm = _make_pm(tmp_path)
        pm.update_position(0.01, 51071.1, "BTC/USDT:USDT", side="short")
        ctx = pm.get_position_context(49000.0)
        assert ctx["pnl_percent"] == pytest.approx(4.0553, abs=0.001)

    def test_long_pnl_percent_negative_when_price_drops(self, tmp_path: Path) -> None:
        pm = _make_pm(tmp_path)
        pm.update_position(0.04, 44706.0, "BTC/USDT:USDT", side="long")
        ctx = pm.get_position_context(42641.0)
        assert ctx["pnl_percent"] < 0

    def test_update_from_exchange_keeps_unrealized_pnl(self, tmp_path: Path) -> None:
        """复现: 日志恒显 '未实现盈亏: 0.00 USDT' → 应回填交易所真实值。"""
        pm = _make_pm(tmp_path)
        pm.update_from_exchange(
            {
                "symbol": "BTC/USDT:USDT",
                "side": "short",
                "amount": 0.02,
                "entry_price": 44731.7,
                "unrealized_pnl": "0.18",
            }
        )
        assert pm.position is not None
        assert pm.position.unrealized_pnl == pytest.approx(0.18)
        ctx = pm.get_position_context(44700.0)
        assert ctx["unrealized_pnl"] == pytest.approx(0.18)

    def test_update_from_exchange_tolerates_bad_unrealized_pnl(
        self, tmp_path: Path
    ) -> None:
        pm = _make_pm(tmp_path)
        pm.update_from_exchange(
            {
                "symbol": "BTC/USDT:USDT",
                "side": "long",
                "amount": 0.02,
                "entry_price": 44731.7,
                "unrealized_pnl": None,
            }
        )
        assert pm.position is not None
        assert pm.position.unrealized_pnl == 0.0


# ===========================================================================
# 项 1 (bot 侧): 保护单归因兜底改用成交账单模糊匹配
# ===========================================================================


class TestBillsFallbackAttribution:
    """追踪 ID 无 filled 时, 旧全量扫描必 50015; 新路径用 /trade/bills。"""

    @pytest.mark.asyncio
    async def test_bills_fuzzy_match_attributes_stop(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        bot = _make_bot(tmp_path)
        pm = bot.position_manager
        pm.update_position(0.04, 44706.0, "BTC/USDT:USDT", side="long")
        pm.set_stop_order("SL_NEW", 43084.5)
        bot._exchange.get_trade_bills = AsyncMock(
            return_value=[
                {
                    "side": "sell",  # long 平仓方向
                    "ts": int(datetime.now().timestamp() * 1000) + 60_000,
                    "fillPx": "43000.0",  # 距止损价 43084.5 约 0.2% < 0.5%
                    "realizedPnl": "-0.65",
                    "fee": "-0.02",
                }
            ]
        )
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            result = await bot._query_protection_fill_attribution("SL_OLD", None)
        assert result is not None
        attribution, fill_px = result
        assert "止损单" in attribution
        assert fill_px == pytest.approx(43000.0)
        assert any("成交账单模糊命中" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_bills_out_of_tolerance_returns_none(self, tmp_path: Path) -> None:
        """成交价偏离本地止损/止盈价 >0.5% → 不误归因 (回退启发式)。"""
        bot = _make_bot(tmp_path)
        pm = bot.position_manager
        pm.update_position(0.04, 44706.0, "BTC/USDT:USDT", side="long")
        pm.set_stop_order("SL_NEW", 43084.5)
        bot._exchange.get_trade_bills = AsyncMock(
            return_value=[
                {
                    "side": "sell",
                    "ts": int(datetime.now().timestamp() * 1000) + 60_000,
                    "fillPx": "42641.0",  # 距 43084.5 约 1.03% > 0.5%
                }
            ]
        )
        result = await bot._query_protection_fill_attribution("SL_OLD", None)
        assert result is None

    @pytest.mark.asyncio
    async def test_bills_before_entry_ignored(self, tmp_path: Path) -> None:
        """开仓前的历史成交不参与归因。"""
        bot = _make_bot(tmp_path)
        pm = bot.position_manager
        pm.update_position(0.04, 44706.0, "BTC/USDT:USDT", side="long")
        pm.set_stop_order("SL_NEW", 43084.5)
        bot._exchange.get_trade_bills = AsyncMock(
            return_value=[
                {
                    "side": "sell",
                    "ts": 1_000_000_000_000,  # 远古时间戳
                    "fillPx": "43000.0",
                }
            ]
        )
        result = await bot._query_protection_fill_attribution("SL_OLD", None)
        assert result is None
