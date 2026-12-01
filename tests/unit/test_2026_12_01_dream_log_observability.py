# -*- coding: utf-8 -*-
"""2026-12-01 入梦工作流 C1/C2/C3 可观测性改动单元测试。

落盘路径（总控审核后）: tests/unit/test_2026_12_01_dream_log_observability.py
测试计划: .pi/dream/2026-12-01-log-loss-opportunity-analysis/test-plan.md

改动性质: 纯可观测性 (新增/升级回退原因日志、新增近失审计日志、样板日志
INFO→DEBUG), 不改任何判定分支、返回值、API 调用。测试双目标:
1. 新行为: 新增日志按预期条件/级别/格式恰好出现 1 行;
2. 不变式回归: 精确路径日志格式逐字不变、HOLD 无持仓仍返回
   ExecutionResult("none")、止损查询返回值不变、超卖通道 RSI≤阈值触发
   行为与既有用例一致。

风格与 tests/unit/test_trend_follow_channel.py 一致: 真实 TradingBot
(test_mode=True, 构造器无网络调用) + MagicMock exchange + 真实
PositionManager(tmp_path)。仅依赖 stdlib + pytest + pytest-asyncio,
无新增第三方依赖。
"""

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from alpha_trading_bot.config.models import Config, ExchangeConfig, TradingConfig
from alpha_trading_bot.core.bot import TradingBot
from alpha_trading_bot.core.position_manager import PositionManager
from alpha_trading_bot.core.stop_loss_manager import StopLossManager

# ---------------------------------------------------------------------------
# 关键日志文本 (与实现逐字对应, 用于 caplog 断言)
# ---------------------------------------------------------------------------
BOT_LOGGER = "alpha_trading_bot.core.bot"
SLM_LOGGER = "alpha_trading_bot.core.stop_loss_manager"

# C1
C1_FALLBACK_QUERY_FAILED = "查询算法单历史失败 → 回退启发式归因"
C1_FALLBACK_NO_STATE = "未查到交易所算法单状态"
C1_FALLBACK_NOT_FILLED = "交易所算法单状态无 filled 记录"
C1_INFERRED_MARKER = "交易所 filled 状态未确认 → 使用启发式归因 (PnL 为推断值"
C1_EXACT_SOURCE = "仓位已在交易所侧平仓, 触发源: "
C1_HEURISTIC_SOURCE = "仓位已在交易所侧平仓, 推断触发源: "
# C2
C2_NEAR_MISS = "[超卖抄底] 近失"
# C3
C3_HOLD_BOILERPLATE = "[机会评估] 当前为HOLD信号"
C3_HOLD_KEEP_INFO = "[信号执行] HOLD信号 + 无持仓 -> 不操作"
C3_SLM_ALGO = "找到现有止损单(algo)"
C3_SLM_OPEN = "找到现有止损单: "
C3_SLM_NOT_FOUND = "[止损查询] 未找到现有止损单"


# ---------------------------------------------------------------------------
# Helpers (与 test_trend_follow_channel.py 同风格)
# ---------------------------------------------------------------------------
def _make_config(**trading_kwargs: Any) -> Config:
    return Config(
        exchange=ExchangeConfig(api_key="k", secret="s", password="p"),
        trading=TradingConfig(test_mode=True, **trading_kwargs),
    )


def _make_bot(tmp_path: Path) -> TradingBot:
    """最小可测 bot: 真实构造 (test_mode 无网络) + mock exchange + tmp 状态目录。"""
    config = _make_config()
    bot = TradingBot(config)
    bot.position_manager = PositionManager(config, data_dir=tmp_path)
    bot._exchange = MagicMock()
    bot._exchange.get_algo_order_history = AsyncMock(return_value=[])
    bot._open_position = AsyncMock(return_value=True)
    return bot


def _records_at_level(caplog: pytest.LogCaptureFixture, levelno: int) -> List[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == levelno]


def _filled_history_factory() -> Any:
    """get_algo_order_history side_effect: 任意 algo_id 均返回 filled 状态。"""

    def _factory(symbol: str, algo_id: str = "", limit: int = 20, ord_types=None):
        return [
            {
                "id": algo_id,
                "info": {
                    "algoId": algo_id,
                    "state": "filled",
                    "avgPx": "58673.0",
                    "slTriggerPx": "58673",
                    "tpTriggerPx": "57500",
                },
            }
        ]

    return _factory


def _effective_history_factory() -> Any:
    """get_algo_order_history side_effect: 任意 algo_id 返回 effective (非 filled)。"""

    def _factory(symbol: str, algo_id: str = "", limit: int = 20, ord_types=None):
        return [{"id": algo_id, "info": {"algoId": algo_id, "state": "effective"}}]

    return _factory


def _md_oversold(
    rsi: float,
    low: float = 57960.7,
    price: Optional[float] = None,
    recent_drop: float = 0.0,
) -> Dict[str, Any]:
    """超卖抄底通道 market_data (low = 24h 低点)。"""
    return {
        "price": low if price is None else price,
        "low": low,
        "recent_drop_percent": recent_drop,
        "technical": {"rsi": rsi},
    }


def _today() -> str:
    import datetime

    return datetime.datetime.now().strftime("%Y-%m-%d")


def _setup_short_position(bot: TradingBot, entry: float = 60000.0) -> None:
    """造一笔短仓: entry=60000, 止损 60300, 止盈 57000。"""
    pm = bot.position_manager
    pm.update_position(0.01, entry, "BTC/USDT:USDT", side="short")
    pm.set_stop_order("SL123", 60300.0)
    pm.set_take_profit_order("TP456", 57000.0)


# ===========================================================================
# C1: 保护单归因回退显式化 (bot.py _query_protection_fill_attribution /
#     _log_protection_order_fill)
# ===========================================================================
class TestC1ProtectionFillAttribution:
    """C1: 三种回退路径各输出 1 行 INFO 回退原因; 精确命中路径不变。"""

    @pytest.mark.asyncio
    async def test_c1_01_exact_hit_returns_fill_and_log_format_unchanged(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C1-01 正常: 交易所 filled → 返回 (触发源, 成交价), 日志格式不变。"""
        bot = _make_bot(tmp_path)
        bot._exchange.get_algo_order_history = AsyncMock(
            return_value=[
                {
                    "id": "SL123",
                    "info": {
                        "algoId": "SL123",
                        "state": "filled",
                        "avgPx": "58673.0",
                        "slTriggerPx": "58673",
                    },
                }
            ]
        )
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            result = await bot._query_protection_fill_attribution("SL123", None)
        assert result == (
            "止损单 (algoId=SL123 已成交, 触发价 58673.0, 成交价 58673.0)",
            58673.0,
        )
        # 精确命中路径: 该方法不输出任何新增的回退/推断 INFO (精确口径不污染)
        info_msgs = _records_at_level(caplog, logging.INFO)
        assert info_msgs == []
        assert not any(C1_INFERRED_MARKER in m for m in info_msgs)

    @pytest.mark.asyncio
    async def test_c1_02_fallback_when_query_raises(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C1-02 异常: 查询抛异常 → INFO 回退原因 + 返回 None (不中断主流程)。"""
        bot = _make_bot(tmp_path)
        bot._exchange.get_algo_order_history = AsyncMock(
            side_effect=RuntimeError("network down")
        )
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            result = await bot._query_protection_fill_attribution("SL123", "TP456")
        assert result is None
        hits = [
            m
            for m in _records_at_level(caplog, logging.INFO)
            if C1_FALLBACK_QUERY_FAILED in m
        ]
        assert len(hits) == 1
        assert "network down" in hits[0]

    @pytest.mark.asyncio
    async def test_c1_03_fallback_when_no_state_returned(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C1-03 边界: 查询成功但无状态 (空历史) → INFO 回退原因 + 返回 None。"""
        bot = _make_bot(tmp_path)  # get_algo_order_history → []
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            result = await bot._query_protection_fill_attribution("SL123", "TP456")
        assert result is None
        hits = [
            m
            for m in _records_at_level(caplog, logging.INFO)
            if C1_FALLBACK_NO_STATE in m
        ]
        assert len(hits) == 1
        assert "止损单=SL123, 止盈单=TP456" in hits[0]

    @pytest.mark.asyncio
    async def test_c1_04_fallback_when_state_not_filled(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C1-04 边界: 状态非 filled (effective) → INFO 回退原因 + 返回 None。"""
        bot = _make_bot(tmp_path)
        bot._exchange.get_algo_order_history = AsyncMock(
            side_effect=_effective_history_factory()
        )
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            result = await bot._query_protection_fill_attribution("SL123", "TP456")
        assert result is None
        hits = [
            m
            for m in _records_at_level(caplog, logging.INFO)
            if C1_FALLBACK_NOT_FILLED in m
        ]
        assert len(hits) == 1
        assert "止损单=effective, 止盈单=effective" in hits[0]

    @pytest.mark.asyncio
    async def test_c1_05_heuristic_path_logs_inferred_value_marker(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C1-05 正常: 查询未命中 → 启发式归因 + 新增 "PnL 为推断值" 标记行。"""
        bot = _make_bot(tmp_path)
        _setup_short_position(bot, entry=60000.0)
        bot._query_protection_fill_attribution = AsyncMock(return_value=None)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            await bot._log_protection_order_fill(60350.0)
        info_msgs = _records_at_level(caplog, logging.INFO)
        markers = [m for m in info_msgs if C1_INFERRED_MARKER in m]
        assert len(markers) == 1
        heuristic = [
            m
            for m in info_msgs
            if C1_HEURISTIC_SOURCE in m and "止损单 (触发价 60300.0)" in m
        ]
        assert len(heuristic) == 1
        # (60000-60350)/60000*100 = -0.58%
        assert "约 -0.58% (入场 60000.0)" in heuristic[0]

    @pytest.mark.asyncio
    async def test_c1_06_exact_path_via_log_fill_keeps_old_format(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C1-06 回归: 精确命中经 _log_protection_order_fill, 旧日志格式逐字不变,
        且不输出推断标记/回退行。"""
        bot = _make_bot(tmp_path)
        _setup_short_position(bot, entry=60000.0)
        bot._exchange.get_algo_order_history = AsyncMock(
            side_effect=_filled_history_factory()
        )
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            await bot._log_protection_order_fill(59000.0)
        info_msgs = _records_at_level(caplog, logging.INFO)
        exact = [
            m
            for m in info_msgs
            if C1_EXACT_SOURCE in m
            and "止损单 (algoId=SL123 已成交, 触发价 58673.0, 成交价 58673.0)" in m
        ]
        assert len(exact) == 1
        # (60000-58673)/60000*100 = +2.21%
        assert "约 +2.21% (入场 60000.0)" in exact[0]
        # 精确口径: 无推断标记、无任何回退行
        assert not any(C1_INFERRED_MARKER in m for m in info_msgs)
        assert not any(C1_FALLBACK_QUERY_FAILED in m for m in info_msgs)
        assert not any(C1_FALLBACK_NO_STATE in m for m in info_msgs)
        assert not any(C1_FALLBACK_NOT_FILLED in m for m in info_msgs)

    @pytest.mark.asyncio
    async def test_c1_07_log_fill_no_position_is_noop(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C1-07 边界: 无持仓时 _log_protection_order_fill 提前返回, 零归因日志。"""
        bot = _make_bot(tmp_path)  # 新 PM, 无持仓
        bot._query_protection_fill_attribution = AsyncMock(return_value=None)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            await bot._log_protection_order_fill(60000.0)
        info_msgs = _records_at_level(caplog, logging.INFO)
        assert not any(C1_INFERRED_MARKER in m for m in info_msgs)
        assert not any(C1_HEURISTIC_SOURCE in m for m in info_msgs)
        assert not any(C1_EXACT_SOURCE in m for m in info_msgs)


# ===========================================================================
# C2: 超卖抄底近失审计 (bot.py _maybe_oversold_bottom_buy)
# 阈值默认值: oversold_buy_rsi_max=20.0, oversold_buy_near_low_pct=0.01,
# oversold_buy_min_1h_change=-0.05
# ===========================================================================
class TestC2OversoldNearMiss:
    """C2: RSI 略超阈值 (≤+2.0) 且价格位于 24h 低点区 → 恰好 1 行 INFO 近失;
    其余情况行为与日志完全不变。"""

    @pytest.mark.asyncio
    async def test_c2_01_near_miss_at_rsi_threshold_plus_002(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C2-01 正常: RSI=20.02 (阈值+0.02) 且贴 24h 低点 → 近失 INFO。"""
        bot = _make_bot(tmp_path)
        md = _md_oversold(rsi=20.02, low=57960.7)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            res = await bot._maybe_oversold_bottom_buy(md, 57960.7)
        assert res is None
        bot._open_position.assert_not_called()
        near_miss = [
            m for m in _records_at_level(caplog, logging.INFO) if C2_NEAR_MISS in m
        ]
        assert len(near_miss) == 1
        assert "RSI=20.02 超阈值 20.0 (差 0.02)" in near_miss[0]
        assert "价格 57960.7 位于 24h 低点 57960.7 区内 → 未触发" in near_miss[0]

    @pytest.mark.asyncio
    async def test_c2_02_near_miss_at_rsi_threshold_plus_2_0_inclusive(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C2-02 边界: RSI=22.0 (=阈值+2.0, `<=` 含等号) → 近失 INFO 仍触发。"""
        bot = _make_bot(tmp_path)
        md = _md_oversold(rsi=22.0, low=57960.7)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            res = await bot._maybe_oversold_bottom_buy(md, 57960.7)
        assert res is None
        bot._open_position.assert_not_called()
        near_miss = [
            m for m in _records_at_level(caplog, logging.INFO) if C2_NEAR_MISS in m
        ]
        assert len(near_miss) == 1
        assert "RSI=22.00 超阈值 20.0 (差 2.00)" in near_miss[0]

    @pytest.mark.asyncio
    async def test_c2_03_silent_at_rsi_threshold_plus_2_01(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C2-03 边界: RSI=22.01 (出窗) → 静默 (任何级别均无近失记录)。"""
        bot = _make_bot(tmp_path)
        md = _md_oversold(rsi=22.01, low=57960.7)
        with caplog.at_level(logging.DEBUG, logger=BOT_LOGGER):
            res = await bot._maybe_oversold_bottom_buy(md, 57960.7)
        assert res is None
        bot._open_position.assert_not_called()
        assert not any(C2_NEAR_MISS in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_c2_04_silent_when_price_outside_low_zone(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C2-04 正常: RSI 略超但价格不在 24h 低点区 (58000 > 57000×1.01) → 静默。"""
        bot = _make_bot(tmp_path)
        md = _md_oversold(rsi=20.02, low=57000.0, price=58000.0)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            res = await bot._maybe_oversold_bottom_buy(md, 58000.0)
        assert res is None
        bot._open_position.assert_not_called()
        assert not any(C2_NEAR_MISS in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_c2_05_silent_when_price_just_above_zone_boundary(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C2-05 边界: 价格恰好高出低点区边界 (low×1.01 + 0.5) → 静默。"""
        bot = _make_bot(tmp_path)
        low = 57960.7
        price = low * (1 + 0.01) + 0.5
        md = _md_oversold(rsi=20.5, low=low, price=price)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            res = await bot._maybe_oversold_bottom_buy(md, price)
        assert res is None
        bot._open_position.assert_not_called()
        assert not any(C2_NEAR_MISS in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_c2_06_near_miss_at_exact_zone_boundary(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C2-06 边界: 价格恰好 = low×1.01 (`<=` 含等号) → 近失 INFO 仍触发。"""
        bot = _make_bot(tmp_path)
        low = 57960.7
        price = low * (1 + 0.01)
        md = _md_oversold(rsi=20.5, low=low, price=price)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            res = await bot._maybe_oversold_bottom_buy(md, price)
        assert res is None
        bot._open_position.assert_not_called()
        near_miss = [
            m for m in _records_at_level(caplog, logging.INFO) if C2_NEAR_MISS in m
        ]
        assert len(near_miss) == 1

    @pytest.mark.asyncio
    async def test_c2_07_rsi_exactly_at_threshold_still_triggers_channel(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C2-07 回归: RSI=20.0 恰好=阈值 (`rsi > rsi_max` 为 False) →
        通道照常触发开仓 (行为不变), 且不打近失日志。"""
        bot = _make_bot(tmp_path)
        md = _md_oversold(rsi=20.0, low=57960.7)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            res = await bot._maybe_oversold_bottom_buy(md, 57960.7)
        assert res is not None
        assert res.action == "open_long_oversold"
        bot._open_position.assert_awaited_once()
        kwargs = bot._open_position.call_args.kwargs
        assert kwargs["size_factor"] == 0.5
        assert kwargs["origin"] == "oversold"
        assert bot._oversold_buy_counts[_today()] == 1
        assert not any(C2_NEAR_MISS in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_c2_08_rsi_below_threshold_momentum_guard_unchanged(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C2-08 回归: RSI=19.9 (≤阈值) 且 1h 动量崩塌 (-6% ≤ 守卫 -5%) →
        既有 P1-6 动量守卫 INFO 与跳过行为不变。"""
        bot = _make_bot(tmp_path)
        md = _md_oversold(rsi=19.9, low=57960.7, recent_drop=-0.06)
        with caplog.at_level(logging.INFO, logger=BOT_LOGGER):
            res = await bot._maybe_oversold_bottom_buy(md, 57960.7)
        assert res is None
        bot._open_position.assert_not_called()
        guards = [
            m
            for m in _records_at_level(caplog, logging.INFO)
            if "技术条件满足但1h涨跌幅" in m and "→ 跳过" in m
        ]
        assert len(guards) == 1
        assert not any(C2_NEAR_MISS in r.getMessage() for r in caplog.records)


# ===========================================================================
# C3: 日志卫生 (样板日志 INFO→DEBUG, 返回值不变)
# ===========================================================================
class TestC3LogLevelHygiene:
    """C3: 样板文本降 DEBUG 后, INFO 桶不出现 / DEBUG 桶出现; 返回值不变。"""

    @pytest.mark.asyncio
    async def test_c3_01_hold_boilerplate_demoted_to_debug_and_none_result(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C3-01 正常+回归: HOLD 无持仓 → ExecutionResult("none") 不变;
        样板文本只在 DEBUG; 相邻关键 INFO 保留。"""
        bot = _make_bot(tmp_path)
        with caplog.at_level(logging.DEBUG, logger=BOT_LOGGER):
            res = await bot._execute_signal("HOLD", 60000.0, has_position=False)
        assert res.action == "none"  # 回归不变式: HOLD 无持仓返回 none
        debug_msgs = _records_at_level(caplog, logging.DEBUG)
        info_msgs = _records_at_level(caplog, logging.INFO)
        assert any(C3_HOLD_BOILERPLATE in m for m in debug_msgs)
        assert not any(C3_HOLD_BOILERPLATE in m for m in info_msgs)
        # 相邻的 "[信号执行] HOLD信号 + 无持仓 -> 不操作" 保持 INFO (仅样板降级)
        assert any(C3_HOLD_KEEP_INFO in m for m in info_msgs)

    def _make_slm(
        self, algo_orders: List[Any], open_orders: List[Any]
    ) -> StopLossManager:
        exchange = MagicMock()
        exchange.get_algo_orders = AsyncMock(return_value=algo_orders)
        exchange.get_open_orders = AsyncMock(return_value=open_orders)
        return StopLossManager(exchange, _make_config(), MagicMock())

    @pytest.mark.asyncio
    async def test_c3_02_slm_algo_stop_found_demoted_to_debug(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C3-02 正常+回归: algo 单命中 → 返回值不变 ("ALGO_1"),
        命中日志降 DEBUG。"""
        slm = self._make_slm(
            [{"info": {"algoId": "ALGO_1", "slTriggerPx": "59500"}}], []
        )
        with caplog.at_level(logging.DEBUG, logger=SLM_LOGGER):
            oid = await slm.get_existing_stop_order_id()
        assert oid == "ALGO_1"  # 回归不变式: 返回值仅日志级别变化
        debug_msgs = _records_at_level(caplog, logging.DEBUG)
        info_msgs = _records_at_level(caplog, logging.INFO)
        debug_hits = [
            m
            for m in debug_msgs
            if C3_SLM_ALGO in m and "ALGO_1" in m and "止损价=59500" in m
        ]
        assert len(debug_hits) == 1
        assert not any(C3_SLM_ALGO in m for m in info_msgs)

    @pytest.mark.asyncio
    async def test_c3_03_slm_open_order_found_demoted_to_debug(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C3-03 正常+回归: open-orders 命中 → 返回值不变 ("OPEN_2"),
        命中日志降 DEBUG。"""
        slm = self._make_slm(
            [],
            [{"type": "stop_loss", "info": {"algoId": "OPEN_2"}, "id": "RAW_2"}],
        )
        with caplog.at_level(logging.DEBUG, logger=SLM_LOGGER):
            oid = await slm.get_existing_stop_order_id()
        assert oid == "OPEN_2"
        debug_msgs = _records_at_level(caplog, logging.DEBUG)
        info_msgs = _records_at_level(caplog, logging.INFO)
        debug_hits = [
            m for m in debug_msgs if C3_SLM_OPEN in m and "OPEN_2 (type=stop_loss)" in m
        ]
        assert len(debug_hits) == 1
        assert not any(C3_SLM_OPEN in m for m in info_msgs)

    @pytest.mark.asyncio
    async def test_c3_04_slm_not_found_returns_none(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """C3-04 边界: 两路均无止损单 → 返回 None,
        "[止损查询] 未找到现有止损单" 保持 DEBUG (既有行为不变)。"""
        slm = self._make_slm([], [])
        with caplog.at_level(logging.DEBUG, logger=SLM_LOGGER):
            oid = await slm.get_existing_stop_order_id()
        assert oid is None
        debug_msgs = _records_at_level(caplog, logging.DEBUG)
        info_msgs = _records_at_level(caplog, logging.INFO)
        assert any(C3_SLM_NOT_FOUND in m for m in debug_msgs)
        assert not any(C3_SLM_NOT_FOUND in m for m in info_msgs)
