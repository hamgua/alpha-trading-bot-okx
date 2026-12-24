"""参数化 K 线生成器 (AQ-014 W1 harness)。

产出口径与 ``alpha_trading_bot/exchange/market_data.py`` 真实输出对齐
(以之为 schema): 生成的是 OKX raw K线 (``[ts, o, h, l, c, vol]``) 与
ticker 原始字段, 由 FakeExchange 暴露为 ``public_get_market_candles`` /
``public_get_market_ticker``, 再经真实 ``MarketDataService.get_market_data()``
计算 technical/price_history/recent_drop_percent 等字段 —— 因此 schema
天然与生产一致, 不存在手工字典漂移。

支持形态 (任务书第 3 条):
- up        单边上涨
- down      单边下跌
- flat      横盘
- crash     闪崩 (急跌若干根)
- gap       向下缺口 (开盘价远低于前收盘)
- extreme_rsi  极端 RSI (强单边, RSI→100 或 →0)

时间轴与 FakeClock 对齐: 构造时传入 ``base_time`` (虚拟起点), 历史段
最后一根收盘时刻 == base_time; 之后每 advance() 一根 1h。bot 周期内
datetime.now() 推进慢于 K线推进 (15min/周期 vs 1h/根), 但入场时间戳
取的是虚拟 now, 账单 ts 取 K线时间 —— runner 保证第一根"未来"K线的
ts >= base_time, 使 _extract_close_fill_from_bills 的 entry_ts 过滤
(容差 5s) 不产生假阴性。

确定性: 全部噪声来自 seeded random.Random, 无系统时间/随机源依赖。
"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

HOUR_MS = 3_600_000
FIFTEEN_MIN_MS = 900_000

# 形态名 → (每根收盘变动方向函数)
KNOWN_PHASES = ("up", "down", "flat", "crash", "gap", "extreme_rsi")


@dataclass(frozen=True)
class Bar:
    """一根 1h K线 (OKX raw 口径: ts 毫秒, 其余 float)。"""

    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float

    def as_row(self) -> List[float]:
        return [
            float(self.ts),
            self.open,
            self.high,
            self.low,
            self.close,
            self.volume,
        ]


class SyntheticMarket:
    """参数化 K 线生成器。

    Args:
        phases: [(形态, 根数), ...] 依序拼接的行情脚本。历史段 = 最前面
            ``history_bars`` 根 (含), 之后的根由 advance() 逐根释放。
        base_price: 起始价格。
        bar_pct: up/down/flat/crash 每根主体幅度 (小数, 如 0.003=0.3%)。
        crash_pct: crash 形态每根跌幅 (缺省 = bar_pct × 4)。
        gap_pct: gap 形态缺口幅度 (缺省 = bar_pct × 6)。
        wick: 上下影线幅度 (小数)。
        history_bars: 历史段根数 (指标需要 ≥50 根 1h 收盘)。
        base_time: 虚拟时间起点; 历史段最后一根收盘时刻 == base_time。
        seed: 噪声随机种子 (默认 42, 保证可复现)。
    """

    def __init__(
        self,
        phases: Sequence[Tuple[str, int]],
        base_price: float = 60000.0,
        bar_pct: float = 0.003,
        crash_pct: Optional[float] = None,
        gap_pct: Optional[float] = None,
        wick: float = 0.0005,
        history_bars: int = 120,
        base_time: Optional[datetime] = None,
        seed: int = 42,
    ) -> None:
        for name, count in phases:
            if name not in KNOWN_PHASES:
                raise ValueError(f"未知 K 线形态: {name} (可选: {KNOWN_PHASES})")
            if count < 1:
                raise ValueError(f"形态 {name} 根数必须 ≥1")
        if history_bars < 60:
            raise ValueError("history_bars 必须 ≥60 (指标计算需要)")

        self._rng = random.Random(seed)
        self._base_price = float(base_price)
        self._bar_pct = float(bar_pct)
        self._crash_pct = float(crash_pct if crash_pct is not None else bar_pct * 4)
        self._gap_pct = float(gap_pct if gap_pct is not None else bar_pct * 6)
        self._wick = float(wick)
        base_time = base_time or datetime(2026, 1, 1)
        self.base_time = base_time  # runner 用它对齐 FakeClock 起点

        # 展开脚本为完整 bar 列表
        all_bars: List[Bar] = []
        price = self._base_price
        prev_close = price
        # 历史段最后一根收盘时刻 == base_time → 首根 ts 反推。
        # (AQ-014 W1-r2 修复: 旧实现按全部 bar 总数反推, 未来段落在
        # base_time 之前 → 账单 ts < entry_ts 被生产 _extract_close_fill
        # 的时间过滤全部丢弃)
        total_bars = sum(count for _, count in phases)
        _hist = min(history_bars, total_bars)
        first_ts = int(
            (base_time - timedelta(hours=_hist - 1)).timestamp() * 1000
        )
        for name, count in phases:
            for i in range(count):
                # AQ-014 W1-r2 修复: ts 用全局 bar 序号 (旧实现用阶段内
                # 序号 i, 多阶段时后续阶段的 K线时间戳回卷到历史区间)
                ts = first_ts + len(all_bars) * HOUR_MS
                bar, prev_close = self._make_bar(
                    name, i, ts, price, prev_close
                )
                all_bars.append(bar)
                price = bar.close

        self._bars = all_bars
        self._history_bars = min(history_bars, len(all_bars))
        self._cursor = self._history_bars  # 下一根待释放的 1h bar
        # 当前价 = 已释放最后一根收盘 (AQ-014 W1-r2 修复: 旧实现固定取
        # _bars[_history_bars-1], 不随 advance 推进 → 撮合/快照用陈旧价)
        self._last_close = self._bars[self._history_bars - 1].close
        # 15m 子序列: 每根 1h 细分 4 根 (线性插值 + 影线), 与 1h 同步推进
        self._bars_15m: List[Bar] = []
        for bar in all_bars:
            self._bars_15m.extend(self._subdivide_15m(bar))
        self._cursor_15m = self._history_bars * 4

    # ------------------------------------------------------------------
    # 生成逻辑
    # ------------------------------------------------------------------

    def _jitter(self, scale: float = 0.15) -> float:
        """有界相对噪声 (±scale×bar_pct 量级), 让指标不至于完全退化。"""
        return self._rng.uniform(-scale, scale) * self._bar_pct

    def _make_bar(
        self,
        name: str,
        index: int,
        ts: int,
        price: float,
        prev_close: float,
    ) -> Tuple[Bar, float]:
        pct = self._bar_pct
        if name == "up":
            drift = pct * (1 + self._jitter())
        elif name == "down":
            drift = -pct * (1 + self._jitter())
        elif name == "extreme_rsi":
            # 强单边: 主体 2× 幅度, 影线收窄 → RSI 逼近极值
            drift = pct * 2.5
        elif name == "flat":
            drift = pct * 0.05 * (1 if index % 2 == 0 else -1)
        elif name == "crash":
            drift = -self._crash_pct
        elif name == "gap":
            drift = -self._gap_pct  # 通过开盘缺口实现 (见下)
        else:  # pragma: no cover - 构造期已校验
            raise ValueError(name)

        open_price = prev_close
        if name == "gap":
            # 缺口: 开盘直接低于前收盘 gap_pct
            open_price = prev_close * (1 - self._gap_pct)
            drift = -self._bar_pct * 0.2  # 缺口后小幅阴跌
        close = open_price * (1 + drift)
        wick_up = self._wick if name != "extreme_rsi" else self._wick * 0.3
        wick_dn = self._wick if name != "extreme_rsi" else self._wick * 0.3
        high = max(open_price, close) * (1 + wick_up)
        low = min(open_price, close) * (1 - wick_dn)
        volume = 1000.0 + abs(drift) * 100000.0
        bar = Bar(ts=ts, open=open_price, high=high, low=low, close=close, volume=volume)
        return bar, close

    def _subdivide_15m(self, bar: Bar) -> List[Bar]:
        """1h bar 线性细分为 4 根 15m (确定性, 端点保持 o/h/l/c 包络)。"""
        subs: List[Bar] = []
        step = (bar.close - bar.open) / 4.0
        for k in range(4):
            o = bar.open + step * k
            c = bar.open + step * (k + 1)
            hi = max(o, c, bar.high if k in (0, 3) else o)
            lo = min(o, c, bar.low if k in (0, 3) else o)
            subs.append(
                Bar(
                    ts=bar.ts + k * FIFTEEN_MIN_MS,
                    open=o,
                    high=max(hi, o, c),
                    low=min(lo, o, c),
                    close=c,
                    volume=bar.volume / 4.0,
                )
            )
        return subs

    # ------------------------------------------------------------------
    # 推进与读取
    # ------------------------------------------------------------------

    @property
    def price(self) -> float:
        """当前价 = 已释放的最后一根 1h 收盘 (含 exhausted 后的重复根)。"""
        return self._last_close

    @property
    def exhausted(self) -> bool:
        return self._cursor >= len(self._bars)

    def advance(self) -> Bar:
        """释放下一根 1h K线; 脚本耗尽后重复最后一根 (ts 继续推进)。"""
        if self.exhausted:
            last = self._bars[-1]
            bar = Bar(
                ts=last.ts + HOUR_MS,
                open=last.close,
                high=last.close * (1 + self._wick),
                low=last.close * (1 - self._wick),
                close=last.close,
                volume=last.volume,
            )
            self._cursor += 1
            self._bars_15m.extend(self._subdivide_15m(bar))
            self._cursor_15m += 4
            self._last_close = bar.close
            return bar
        bar = self._bars[self._cursor]
        self._cursor += 1
        self._cursor_15m += 4
        self._last_close = bar.close
        return bar

    def ohlcv(self, timeframe: str = "1h", limit: int = 100) -> List[List[float]]:
        """已释放 (含历史段) 的最近 limit 根 K线, OKX raw 行格式。"""
        if timeframe in ("15m", "15M"):
            window = self._bars_15m[: self._cursor_15m][-limit:]
            return [b.as_row() for b in window]
        window = self._bars[: self._cursor][-limit:]
        return [b.as_row() for b in window]

    def ticker(self) -> Dict[str, object]:
        """OKX ticker 原始字段 (MarketDataService._parse_okx_ticker 口径)。"""
        released = self._bars[: self._cursor]
        last_24h = released[-24:] if len(released) >= 24 else released
        last = released[-1].close
        open_24h = released[-24].close if len(released) >= 25 else released[0].open
        return {
            "last": str(last),
            "high24h": str(max(b.high for b in last_24h)),
            "low24h": str(min(b.low for b in last_24h)),
            "volCcy24h": str(sum(b.volume for b in last_24h)),
            "open24h": str(open_24h),
            "ts": str(released[-1].ts),
        }

    @property
    def bars_released(self) -> int:
        return self._cursor
