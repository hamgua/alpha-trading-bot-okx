# -*- coding: utf-8 -*-
"""随机波动模拟——用合成行情测试交易规则质量。

生成 6 类随机行情 (上升/阴跌/震荡/暴跌插针/V反/高波动), 每个场景多个随机种子,
逐小时驱动真实规则组件:
  1. AdaptiveBuyCondition.should_buy (技术买入六模式 + 模式选择)
  2. 趋势跟踪独立通道触发条件 (calculate_trend + 24h涨跌 ±2% + RSI 排除带)
  3. B1 犹豫带放宽资格 (can_buy 且置信度 ≥ 阈值)

每次触发后模拟持仓 24h, 用 ATR 止损口径衡量 MAE/MFE, 评估规则入场质量。
仅供研究, 不参与实盘。

用法:
    python scripts/simulate_rule_fluctuations.py [--seeds 3] [--hours 168]
"""

import argparse
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from alpha_trading_bot.ai.adaptive_buy_condition import (  # noqa: E402
    AdaptiveBuyCondition,
)
from alpha_trading_bot.utils.technical import (  # noqa: E402
    calculate_all_indicators,
    calculate_trend,
)

# ---- 与 .env 对齐的规则参数 ----
TREND_CHANGE_PCT = 2.0  # 趋势通道 24h 涨跌门槛 %
TREND_LONG_RSI_CEIL = 70.0  # RSI 高于此值禁多
TREND_SHORT_RSI_FLOOR = 30.0  # RSI 低于此值禁空
TREND_EXTREME_DIST_PCT = 0.005  # 区间端点 0.5% 内禁追
RELIEF_MIN_BUY_CONF = 0.70  # B1 犹豫带放宽的技术置信度下限 (2026-12-04)
HOLD_BAND = (0.55, 0.65)  # AI HOLD 犹豫带 (模拟)

WARMUP = 60  # 指标预热K线数
WINDOW = 100  # 指标计算窗口


# ============================================================
# 随机行情生成 (6 类场景)
# ============================================================
def gen_path(scenario: str, rng: random.Random, n: int) -> List[Dict[str, float]]:
    """生成 n 根小时K线 (open/high/low/close)。"""
    candles: List[Dict[str, float]] = []
    price = 60000.0
    anchor = price
    for i in range(n):
        drift = vol = 0.004
        if scenario == "uptrend":
            drift, vol = 0.0015, 0.004
        elif scenario == "downtrend":  # 阴跌
            drift, vol = -0.0015, 0.004
        elif scenario == "sideways":  # 震荡 (均值回归)
            drift = -0.05 * (price / anchor - 1)
            vol = 0.003
        elif scenario == "crash":  # 平稳 + 偶发暴跌插针
            drift = 0.0002
            vol = 0.003
            if rng.random() < 0.01:  # 1% 概率插针
                drift = -0.06
                vol = 0.02
        elif scenario == "v_bottom":  # 前半段下跌, 后半段反弹
            drift = -0.004 if i < n // 2 else 0.004
            vol = 0.006
        elif scenario == "highvol":  # 高波动
            drift, vol = 0.0, 0.012
        ret = rng.gauss(drift, vol)
        o = price
        c = max(price * (1 + ret), 1.0)
        hi = max(o, c) * (1 + abs(rng.gauss(0, vol / 2)))
        lo = min(o, c) * (1 - abs(rng.gauss(0, vol / 2)))
        candles.append({"open": o, "high": hi, "low": lo, "close": c})
        price = c
    return candles


def build_market_data(candles: List[Dict[str, float]], t: int) -> Dict[str, Any]:
    """用项目真实指标函数构造 market_data (t 为当前K线索引)。"""
    seg = candles[max(0, t - WINDOW + 1) : t + 1]
    closes = [c["close"] for c in seg]
    highs = [c["high"] for c in seg]
    lows = [c["low"] for c in seg]
    ind = calculate_all_indicators(closes, highs, lows, closes)
    trend = calculate_trend(closes)
    direction = {"up": "up", "down": "down"}.get(trend["direction"], "sideways")
    day = candles[max(0, t - 23) : t + 1]
    change_24h = closes[-1] / day[0]["open"] - 1 if day[0]["open"] > 0 else 0.0
    hourly = [
        closes[j] / closes[j - 1] - 1
        for j in range(max(1, len(closes) - 10), len(closes))
    ]
    hi24, lo24 = max(highs), min(lows)
    price_pos = (closes[-1] - lo24) / (hi24 - lo24) if hi24 > lo24 else 0.5
    return {
        "price": closes[-1],
        "recent_change_percent": hourly[-1] if hourly else 0.0,
        "change_percent": change_24h,
        "daily_change_percent": change_24h * 100,
        "price_history": closes,
        "hourly_changes": hourly,
        "technical": {
            "rsi": ind.get("rsi", 50),
            "macd_hist": ind.get("macd_histogram", 0),
            "bb_position": ind.get("bb_position", 0.5),
            "adx": ind.get("adx", 20),
            "atr_percent": ind.get("atr_percent", 0.005),
            "trend_direction": direction,
            "trend_strength": trend["strength"],
            "price_position": price_pos,
        },
    }


# ============================================================
# 规则触发检测
# ============================================================
def trend_channel_trigger(md: Dict[str, Any]) -> str:
    """趋势跟踪独立通道触发判断 (做多/做空/空)。口径对齐实盘模块0。"""
    tech = md["technical"]
    rsi = tech["rsi"]
    chg_pct = md["change_percent"] * 100
    trend = calculate_trend(md["price_history"])
    pos = tech["price_position"]
    # 区间端点禁追 (突破极值放行: pos≈1 且涨 / pos≈0 且跌 视为突破)
    at_extreme_hi = pos > 1 - TREND_EXTREME_DIST_PCT * 20 and chg_pct > 0
    at_extreme_lo = pos < TREND_EXTREME_DIST_PCT * 20 and chg_pct < 0
    if (
        trend["direction"] == "up"
        and chg_pct >= TREND_CHANGE_PCT
        and rsi <= TREND_LONG_RSI_CEIL
    ):
        return "long" if not at_extreme_hi else ""
    if (
        trend["direction"] == "down"
        and chg_pct <= -TREND_CHANGE_PCT
        and rsi >= TREND_SHORT_RSI_FLOOR
    ):
        return "short" if not at_extreme_lo else ""
    return ""


def evaluate_entry(candles, t, side, atr_pct, trend_stop=False):
    """触发后模拟持仓24h: 返回 (mae, mfe, hit_sl)。

    止损口径:
    - 自适应买入 (trend_stop=False): max(1×ATR, 0.2%)
    - 趋势通道 (trend_stop=True, 对齐实盘模块0): 24h 摆动点 ∓ 0.5×ATR,
      距离上限 2.5% (TREND_FOLLOW_MAX_STOP_PCT)
    """
    entry = candles[t]["close"]
    if trend_stop:
        day = candles[max(0, t - 23) : t + 1]
        swing = (
            min(c["low"] for c in day)
            if side == "long"
            else max(c["high"] for c in day)
        )
        atr_abs = entry * atr_pct
        if side == "long":
            sl_dist = min(entry - (swing - 0.5 * atr_abs), entry * 0.025)
        else:
            sl_dist = min((swing + 0.5 * atr_abs) - entry, entry * 0.025)
        sl_dist = max(sl_dist, entry * 0.001)  # 最小止损距离保底
    else:
        sl_dist = max(entry * atr_pct, entry * 0.002)
    stop = entry - sl_dist if side == "long" else entry + sl_dist
    mae = mfe = 0.0
    hit_sl = False
    for j in range(t + 1, min(t + 25, len(candles))):
        c = candles[j]
        if side == "long":
            mae = min(mae, (c["low"] - entry) / entry)
            mfe = max(mfe, (c["high"] - entry) / entry)
            if c["low"] <= stop:
                hit_sl = True
                break
        else:
            mae = min(mae, (entry - c["high"]) / entry)
            mfe = max(mfe, (entry - c["low"]) / entry)
            if c["high"] >= stop:
                hit_sl = True
                break
    return mae, mfe, hit_sl


# ============================================================
# 主流程
# ============================================================
def run_scenario(scenario: str, seed: int, hours: int) -> Dict[str, Any]:
    rng = random.Random(seed)
    candles = gen_path(scenario, rng, hours + WARMUP)
    buyer = AdaptiveBuyCondition()
    stat = {
        "cycles": 0,
        "can_buy": 0,
        "modes": Counter(),
        "relief_eligible": 0,  # can_buy 且 conf≥0.70 (B1 可翻转)
        "trend_triggers": Counter(),
        "buy_evals": [],  # (mae, mfe, hit_sl)
        "trend_evals": {"long": [], "short": []},
    }
    last_buy_t = -99
    last_trend_t = {"long": -99, "short": -99}
    for t in range(WARMUP, len(candles)):
        md = build_market_data(candles, t)
        stat["cycles"] += 1
        # 1. 自适应买入
        r = buyer.should_buy(md)
        if r.can_buy:
            stat["can_buy"] += 1
            stat["modes"][r.mode] += 1
            if r.confidence >= RELIEF_MIN_BUY_CONF:
                stat["relief_eligible"] += 1
            # 每 6 小时最多评估一次入场 (防连续K线重复计数)
            if t - last_buy_t >= 6:
                last_buy_t = t
                atr = md["technical"]["atr_percent"] or 0.005
                stat["buy_evals"].append(evaluate_entry(candles, t, "long", atr))
        # 2. 趋势通道
        side = trend_channel_trigger(md)
        if side and t - last_trend_t[side] >= 6:
            last_trend_t[side] = t
            stat["trend_triggers"][side] += 1
            atr = md["technical"]["atr_percent"] or 0.005
            stat["trend_evals"][side].append(
                evaluate_entry(candles, t, side, atr, trend_stop=True)
            )
    return stat


def fmt_evals(evals):
    if not evals:
        return "无触发"
    n = len(evals)
    sl = sum(1 for _, _, h in evals if h)
    good = sum(1 for mae, mfe, _ in evals if mfe >= 0.01 and mfe > abs(mae))
    avg_mae = sum(m for m, _, _ in evals) / n * 100
    avg_mfe = sum(f for _, f, _ in evals) / n * 100
    return (
        f"{n}次 SL命中{sl}({sl/n:.0%}) 优质入场{good}({good/n:.0%}) "
        f"均MAE{avg_mae:.2f}%/MFE{avg_mfe:.2f}%"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--hours", type=int, default=168)
    args = ap.parse_args()

    scenarios = ["uptrend", "downtrend", "sideways", "crash", "v_bottom", "highvol"]
    names = {
        "uptrend": "上升趋势",
        "downtrend": "阴跌趋势",
        "sideways": "横盘震荡",
        "crash": "暴跌插针",
        "v_bottom": "V型反转",
        "highvol": "高波动",
    }
    print(f"模拟参数: {args.seeds} 种子 × {args.hours} 小时/种子\n")
    header = (
        f"{'场景':<6} {'周期':>5} {'买入触发':>6} {'B1资格':>5} "
        f"{'趋势多':>4} {'趋势空':>4}  买入模式分布"
    )
    print(header)
    print("-" * 96)
    agg = {}
    for sc in scenarios:
        cycles = buys = relief = tl = ts = 0
        modes = Counter()
        buy_evals, t_evals = [], {"long": [], "short": []}
        for s in range(args.seeds):
            st = run_scenario(sc, seed=1000 + s, hours=args.hours)
            cycles += st["cycles"]
            buys += st["can_buy"]
            relief += st["relief_eligible"]
            tl += st["trend_triggers"]["long"]
            ts += st["trend_triggers"]["short"]
            modes += st["modes"]
            buy_evals += st["buy_evals"]
            t_evals["long"] += st["trend_evals"]["long"]
            t_evals["short"] += st["trend_evals"]["short"]
        mode_str = ", ".join(f"{k}×{v}" for k, v in modes.most_common(3)) or "-"
        print(
            f"{names[sc]:<6} {cycles:>5} {buys:>7} {relief:>6} "
            f"{tl:>5} {ts:>5} {mode_str}"
        )
        agg[sc] = (buy_evals, t_evals)
    print("\n== 触发后 24h 入场质量 (ATR止损口径) ==")
    for sc in scenarios:
        buy_evals, t_evals = agg[sc]
        print(f"\n[{names[sc]}]")
        print(f"  自适应买入: {fmt_evals(buy_evals)}")
        print(f"  趋势通道多: {fmt_evals(t_evals['long'])}")
        print(f"  趋势通道空: {fmt_evals(t_evals['short'])}")


if __name__ == "__main__":
    main()
