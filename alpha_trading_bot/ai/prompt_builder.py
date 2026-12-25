"""
Prompt构建器 - 专业的加密货币量化交易Prompt
"""

from typing import Dict, Any, Optional
from dataclasses import dataclass

from alpha_trading_bot.config.thresholds import (
    RSI_BUY_OVERSOLD_MAX,
    PROMPT_BUY_RSI_THRESHOLD,
    PROMPT_BUY_ADX_THRESHOLD,
    PROMPT_SELL_RSI_THRESHOLD,
    PROMPT_WATCH_TREND_STRENGTH,
    PROMPT_WATCH_ADX_THRESHOLD,
    PROMPT_WATCH_ATR_THRESHOLD,
    PROMPT_CRASH_DROP_THRESHOLD,
    PROMPT_SHORT_TERM_BUY_THRESHOLD,
    PROMPT_DEEPSEEK_LOW_POSITION_THRESHOLD,
    PROMPT_DEEPSEEK_REBOUND_RSI_MAX,
    PROMPT_DIR_CONF_MAX,
    PROMPT_DIR_CONF_MIN,
    PROMPT_HOLD_CONF_EXCEPTION_MAX,
    PROMPT_HOLD_CONF_MAX,
    PROMPT_HOLD_CONF_MIN,
    PROMPT_RR_GATE_MIN,
    PROMPT_PHASE_AWARE_ENABLED,
)


@dataclass
class PromptConfig:
    """Prompt构建器配置（供未来迁移使用）"""

    buy_trend_strength: float = 0.12
    buy_rsi_threshold: float = PROMPT_BUY_RSI_THRESHOLD
    buy_bb_position: float = 70
    buy_adx_threshold: float = PROMPT_BUY_ADX_THRESHOLD
    sell_rsi_threshold: float = PROMPT_SELL_RSI_THRESHOLD
    sell_bb_position: float = 80
    sell_stop_loss_percent: float = 2.5
    watch_trend_strength: float = PROMPT_WATCH_TREND_STRENGTH
    watch_adx_threshold: float = PROMPT_WATCH_ADX_THRESHOLD
    watch_bb_low: float = 30
    watch_bb_high: float = 70
    watch_atr_threshold: float = PROMPT_WATCH_ATR_THRESHOLD
    crash_drop_threshold: float = PROMPT_CRASH_DROP_THRESHOLD
    short_term_buy_threshold: float = PROMPT_SHORT_TERM_BUY_THRESHOLD
    momentum_buy_boost: float = 0.15
    oversold_rebound_enabled: bool = True
    oversold_rsi_threshold: float = RSI_BUY_OVERSOLD_MAX
    oversold_max_drawdown: float = 0.015
    oversold_min_drawdown: float = 0.025
    oversold_position_factor: float = 0.3
    kimi_atr_risk_multiplier: float = 1.5
    kimi_conservative_buy: bool = True
    deepseek_low_position_threshold: float = PROMPT_DEEPSEEK_LOW_POSITION_THRESHOLD
    deepseek_rebound_mode_enabled: bool = True
    deepseek_rebound_rsi_max: float = PROMPT_DEEPSEEK_REBOUND_RSI_MAX
    # 2026-12-05: 置信度带与 R/R 引导阈值集中化 (env 可覆盖, 见 thresholds.py)
    hold_conf_min: int = PROMPT_HOLD_CONF_MIN
    hold_conf_max: int = PROMPT_HOLD_CONF_MAX
    hold_conf_exception_max: int = PROMPT_HOLD_CONF_EXCEPTION_MAX
    dir_conf_min: int = PROMPT_DIR_CONF_MIN
    dir_conf_max: int = PROMPT_DIR_CONF_MAX
    rr_gate_min: float = PROMPT_RR_GATE_MIN


class PromptBuilder:
    """构建AI交易决策Prompt - 差异化系统"""

    _config: Optional["PromptConfig"] = None

    @classmethod
    def set_config(cls, config: "PromptConfig") -> None:
        """设置全局配置（可选）"""
        cls._config = config

    @classmethod
    def _cfg(cls) -> "PromptConfig":
        """获取配置，优先使用设置的配置，否则返回默认值"""
        if cls._config is not None:
            return cls._config
        return PromptConfig()

    # ============== 基础阈值 ==============
    BUY_TREND_STRENGTH = 0.12
    BUY_RSI_THRESHOLD = PROMPT_BUY_RSI_THRESHOLD
    BUY_BB_POSITION = 70
    BUY_ADX_THRESHOLD = PROMPT_BUY_ADX_THRESHOLD

    SELL_RSI_THRESHOLD = PROMPT_SELL_RSI_THRESHOLD
    SELL_BB_POSITION = 80
    SELL_STOP_LOSS_PERCENT = 2.5

    # 观望条件阈值 - 收紧以减少观望
    WATCH_TREND_STRENGTH = PROMPT_WATCH_TREND_STRENGTH
    WATCH_ADX_THRESHOLD = PROMPT_WATCH_ADX_THRESHOLD
    WATCH_BB_LOW = 30
    WATCH_BB_HIGH = 70
    WATCH_ATR_THRESHOLD = PROMPT_WATCH_ATR_THRESHOLD

    # 暴跌保护阈值
    CRASH_DROP_THRESHOLD = PROMPT_CRASH_DROP_THRESHOLD

    # 短期波动捕捉阈值
    SHORT_TERM_BUY_THRESHOLD = PROMPT_SHORT_TERM_BUY_THRESHOLD
    MOMENTUM_BUY_BOOST = 0.15

    # 超卖反弹模式配置
    OVERSOLD_REBOUND_ENABLED = True
    OVERSOLD_RSI_THRESHOLD = RSI_BUY_OVERSOLD_MAX
    OVERSOLD_MAX_DRAWDOWN = 0.015
    OVERSOLD_MIN_DRAWDOWN = 0.025
    OVERSOLD_POSITION_FACTOR = 0.3

    # ============== 差异化配置 ==============
    # Kimi：更保守，追加风险提示
    KIMI_ATR_RISK_MULTIPLIER = 1.5
    KIMI_CONSERVATIVE_BUY = True

    # Deepseek：更容易出 buy，追加低位反弹模式
    DEEPSEEK_LOW_POSITION_THRESHOLD = PROMPT_DEEPSEEK_LOW_POSITION_THRESHOLD
    DEEPSEEK_REBOUND_MODE_ENABLED = True
    DEEPSEEK_REBOUND_RSI_MAX = PROMPT_DEEPSEEK_REBOUND_RSI_MAX

    @classmethod
    def build(
        cls,
        market_data: Dict[str, Any],
        provider: str = "default",
        jev_context: Optional[str] = None,
    ) -> str:
        """构建完整的Prompt - 差异化系统

        Args:
            market_data: 市场数据
            provider: AI 提供商（kimi/deepseek/default）
            jev_context: Jev 快车道初读上下文（升级 LLM 时追加在 prompt 末尾；
                None 时输出与旧版完全一致）
        """
        technical = market_data.get("technical", {})
        current_price = market_data.get("price", 0)
        recent_drop = market_data.get("recent_drop_percent", 0)
        recent_rise = market_data.get("recent_rise_percent", 0)

        # 提取关键指标
        rsi = technical.get("rsi", 50)
        macd = technical.get("macd", 0)
        macd_hist = technical.get("macd_histogram", 0)
        adx = technical.get("adx", 0)
        atr_pct = technical.get("atr_percent", 0)
        bb_pos = technical.get("bb_position", 0.5) * 100
        trend_dir = technical.get("trend_direction", "neutral")
        trend_strength = technical.get("trend_strength", 0)

        price_history = market_data.get("price_history", [])
        if len(price_history) >= 7:
            low = min(price_history[:7])
            high = max(price_history[:7])
            if high > low:
                price_position = (current_price - low) / (high - low) * 100
            else:
                price_position = 50.0
        else:
            price_position = 50.0

        # 从market_data获取持仓信息
        position_info = market_data.get("position", {})
        pos_side = position_info.get("side", "none") if position_info else "none"
        pos_amount = position_info.get("amount", 0) if position_info else 0
        entry_price = position_info.get("entry_price", 0) if position_info else 0
        unrealized_pnl = position_info.get("unrealized_pnl", 0) if position_info else 0
        pnl_percent = position_info.get("pnl_percent", 0) if position_info else 0
        duration_hours = position_info.get("duration_hours", 0) if position_info else 0
        health = position_info.get("health", "none") if position_info else "none"
        highest_price = position_info.get("highest_price", 0) if position_info else 0
        lowest_price = position_info.get("lowest_price", 0) if position_info else 0
        if pos_side == "none" and market_data.get("has_position"):
            pos_side = str(market_data.get("position_side", "none") or "none")

        # 获取市场结构信息（由 integrator 附加到 market_data）
        mkt_structure = market_data.get("market_structure", "")
        mkt_direction = market_data.get("market_structure_direction", "")
        # 2026-12-21 建议 3: 做多 R/R 改用执行层同款 ATR 口径
        # (long_risk_reward_ratio, 由 integrator 无条件计算); 结构口径降级为
        # 参照行。背景: 旧版 prompt 展示结构口径 R/R (底部区几何伪影可达 6.5+,
        # 回放甚至 81.38), 而执行层 R/R 过滤用 ATR 口径 (同周期仅 0.15),
        # 模型被矛盾数字引导后信号仍被过滤按掉。
        mkt_rr_structure = float(market_data.get("risk_reward_ratio", 0) or 0)
        mkt_rr = (
            float(market_data.get("long_risk_reward_ratio", 0) or 0) or mkt_rr_structure
        )
        mkt_short_rr = market_data.get("short_risk_reward_ratio", 0)
        mkt_support = market_data.get("nearest_support", 0)
        mkt_resistance = market_data.get("nearest_resistance", 0)
        mkt_pos_factor = market_data.get("position_size_factor", 0)

        # 判断是否处于暴跌/暴涨状态
        cfg = cls._cfg()
        is_crashing = recent_drop < cfg.crash_drop_threshold
        is_rising = recent_rise > cfg.short_term_buy_threshold

        # 超卖反弹模式判断
        is_oversold = (
            cfg.oversold_rebound_enabled
            and rsi < cfg.oversold_rsi_threshold
            and cfg.oversold_max_drawdown < recent_drop < cfg.oversold_min_drawdown
        )

        # Deepseek 低位反弹模式
        is_low_position = price_position < cfg.deepseek_low_position_threshold * 100
        is_deepseek_rebound = (
            provider == "deepseek"
            and cfg.deepseek_rebound_mode_enabled
            and is_low_position
            and cfg.oversold_rsi_threshold <= rsi <= cfg.deepseek_rebound_rsi_max
        )

        # Kimi 高波动风险提示
        is_kimi_high_volatility = provider == "kimi" and atr_pct > 0.05  # ATR > 5%

        # 暴跌反弹行情提示
        crash_bounce_guide = ""
        if price_history and len(price_history) >= 2:
            hist_high = max(price_history)
            hist_low = min(price_history)
            if hist_high > 0:
                drop_pct = (hist_high - current_price) / hist_high
                if drop_pct > 0.12:
                    crash_bounce_guide = f"""
跌{drop_pct:.1%}）。在此类大跌后的首次企稳阶段，策略上可考虑：
   - 【暴跌反弹买入】：跌幅>15%，RSI从低位回升至30-60区间，波动率正常→积极关注买入机会
   - 【超跌反弹做空】：反弹至阻力位附近遇阻，可考虑反弹高位做空
   - ⚠️ 仍处于整体下跌趋势时，反弹做多需快进快出，及时止盈
   - 密切关注市场结构是否从下跌(bearish)转为震荡(sideways)，这是企稳信号
"""

        prompt = cls._format_prompt(
            pos_side=pos_side if pos_side != "none" else "无持仓",
            pos_amount=pos_amount,
            entry_price=entry_price,
            unrealized_pnl=unrealized_pnl,
            pnl_percent=pnl_percent,
            duration_hours=duration_hours,
            health=health,
            highest_price=highest_price,
            lowest_price=lowest_price,
            current_price=current_price,
            rsi=rsi,
            macd=macd,
            macd_hist=macd_hist,
            adx=adx,
            atr_pct=atr_pct,
            bb_pos=bb_pos,
            trend_dir=trend_dir,
            trend_strength=trend_strength,
            recent_drop=recent_drop,
            recent_rise=recent_rise,
            is_crashing=is_crashing,
            is_rising=is_rising,
            is_oversold=is_oversold,
            is_deepseek_rebound=is_deepseek_rebound,
            is_kimi_high_volatility=is_kimi_high_volatility,
            provider=provider,
            mkt_structure=mkt_structure,
            mkt_direction=mkt_direction,
            mkt_rr=mkt_rr,
            mkt_rr_structure=mkt_rr_structure,
            mkt_short_rr=mkt_short_rr,
            mkt_support=mkt_support,
            mkt_resistance=mkt_resistance,
            mkt_pos_factor=mkt_pos_factor,
            crash_bounce_guide=crash_bounce_guide,
            recent_15m_summary=market_data.get("recent_15m_summary"),
            htf_structure=market_data.get("market_structure_htf", ""),
            change_24h_pct=float(market_data.get("change_percent", 0.0) or 0.0),
        )
        # AQ-017 B: 趋势阶段判别段落仅在 PROMPT_PHASE_AWARE_ENABLED 开启时
        # 追加到 prompt 末尾; 关闭时不产生任何额外输出, build_prompt 结果
        # 与现版逐字节一致 (不触碰 _format_prompt 模板)。
        if PROMPT_PHASE_AWARE_ENABLED:
            prompt += cls._build_phase_aware_block(market_data)
        # Jev 快车道初读：仅升级路径注入；None 时保持旧输出逐字节一致
        if jev_context:
            prompt += f"\n## 快速模型初读（仅供参考，请独立判断）\n" f"{jev_context}\n"
        return prompt

    @classmethod
    def _build_phase_aware_block(cls, market_data: Dict[str, Any]) -> str:
        """AQ-017 B: 趋势阶段判别段落 (仅 PROMPT_PHASE_AWARE_ENABLED 开启时调用)。

        目标: 让模型区分"峰值后延伸段"与"主升段回调", 前者主动低置信/HOLD。
        约束 (策略报告修正点):
        - 数据只从 market_data 既有字段取 (price/high/recent_15m_summary/
          change_percent/market_structure_htf/technical.trend_direction),
          缺字段时该子项整行省略, 不填默认值误导模型;
        - 措辞不得包含任何"提高置信度/放宽标准"类引导 (抬带=重新纳入
          亏损样本), 也不整体抬升置信度带。
        """
        lines: list = []

        def _num(value: Any) -> Optional[float]:
            """安全取数: 非有限/缺失/非正数一律返回 None (子项省略)。"""
            try:
                result = float(value)
            except (TypeError, ValueError):
                return None
            if result != result or result <= 0:
                return None
            return result

        price = _num(market_data.get("price", 0))
        high_24h = _num(market_data.get("high", 0))

        # 子项 1: 距 24h 高点位置 + 回调深度 (需 high 与 price 同时有效)
        if price is not None and high_24h is not None:
            dist_pct = (price - high_24h) / high_24h * 100
            pullback_pct = (high_24h - price) / high_24h * 100
            lines.append(
                f"- 距24h高点位置: {dist_pct:+.2f}% "
                f"(24h高点: {high_24h:.2f}, 当前价: {price:.2f})"
            )
            lines.append(f"- 自24h高点回调深度: {pullback_pct:.2f}%")

        # 子项 2: 日内峰值区间位置 (15m 粒度 24h 摘要)
        summary = market_data.get("recent_15m_summary")
        if isinstance(summary, dict):
            pos_pct = summary.get("position_pct")
            high_15m = summary.get("high_24h_15m")
            low_15m = summary.get("low_24h_15m")
            if pos_pct is not None:
                try:
                    lines.append(
                        f"- 15m粒度24h区间位置: {float(pos_pct):.0f}% "
                        f"(<15%贴近低点, >85%贴近高点)"
                    )
                except (TypeError, ValueError):
                    pass
            if high_15m is not None and low_15m is not None:
                try:
                    lines.append(
                        f"- 近24h(15m粒度) 峰值: {float(high_15m):.2f} / "
                        f"谷值: {float(low_15m):.2f}"
                    )
                except (TypeError, ValueError):
                    pass

        # 子项 3: HTF 共振信息 (4h 结构 + 24h 涨跌 + 当前趋势方向)
        htf = str(market_data.get("market_structure_htf", "") or "")
        change_24h = market_data.get("change_percent")
        trend_dir = str(
            (market_data.get("technical") or {}).get("trend_direction", "") or ""
        )
        resonance_parts: list = []
        if htf and htf != "unknown":
            resonance_parts.append(f"4h结构: {htf}")
        if change_24h is not None:
            try:
                resonance_parts.append(f"24h涨跌幅: {float(change_24h):+.2f}%")
            except (TypeError, ValueError):
                pass
        if trend_dir:
            resonance_parts.append(f"当前1h趋势: {trend_dir}")
        if resonance_parts:
            lines.append("- HTF共振信息: " + " | ".join(resonance_parts))

        block = "\n\n【趋势阶段判别】(输出信号前必须完成阶段判定)\n"
        if lines:
            block += "\n".join(lines) + "\n"
        else:
            block += "- (本周期阶段数据不足, 按既有指标与风控规则判断)\n"
        block += (
            "阶段判别要求:\n"
            "- 【峰值后延伸段】: 价格沿24h高点/日内峰值继续延伸 (贴近24h高点、"
            "距高点不足1%)且短期涨幅已大量兑现、动能处于尾段 → 此类BUY信号请"
            "主动给出低置信度, 或直接输出HOLD。\n"
            "- 【主升段回调】: 主升段之后自24h高点/日内峰值回落、回调深度明显"
            "但结构未破坏 (HTF共振看多、趋势未转空) → 此类回调段BUY信号在满足"
            "全部买入条件时可给高置信度。\n"
            "- 无法判定时按既有指标与风控规则处理, 不强行归类。"
        )
        return block

    @classmethod
    def _format_prompt(
        cls,
        pos_side: str,
        pos_amount: float,
        entry_price: float,
        unrealized_pnl: float,
        pnl_percent: float,
        duration_hours: float,
        health: str,
        highest_price: float,
        lowest_price: float,
        current_price: float,
        rsi: float,
        macd: float,
        macd_hist: float,
        adx: float,
        atr_pct: float,
        bb_pos: float,
        trend_dir: str,
        trend_strength: float,
        recent_drop: float,
        is_crashing: bool,
        recent_rise: float = 0.0,
        is_rising: bool = False,
        is_oversold: bool = False,
        is_deepseek_rebound: bool = False,
        is_kimi_high_volatility: bool = False,
        provider: str = "default",
        mkt_structure: str = "",
        mkt_direction: str = "",
        mkt_rr: float = 0.0,
        mkt_rr_structure: float = 0.0,
        mkt_short_rr: float = 0.0,
        mkt_support: float = 0.0,
        mkt_resistance: float = 0.0,
        mkt_pos_factor: float = 0.0,
        crash_bounce_guide: str = "",
        recent_15m_summary: Optional[Dict[str, float]] = None,
        htf_structure: str = "",
        change_24h_pct: float = 0.0,
    ) -> str:
        """格式化Prompt - 差异化系统"""
        crash_warning = (
            "⚠️ 警告：检测到1小时内价格大幅下跌，谨慎操作！" if is_crashing else ""
        )
        rise_boost = "📈 检测到短期上涨动量，可考虑积极参与！" if is_rising else ""
        oversold_rebound = (
            "🎯 检测到超卖区域（RSI<30），可考虑超卖反弹策略！" if is_oversold else ""
        )

        # 2026-11 底部捕获: 15m 双窗口摘要 (100×1H 对急跌/急涨太慢)
        recent_15m_line = ""
        if recent_15m_summary:
            recent_15m_line = (
                f"- 近24h(15m粒度) 最低: {recent_15m_summary['low_24h_15m']:.2f} / "
                f"最高: {recent_15m_summary['high_24h_15m']:.2f} "
                f"(当前价处于区间 {recent_15m_summary['position_pct']:.0f}% 位置, "
                f"<15%贴近低点)\n"
                f"- 近4h(15m粒度) 涨跌幅: {recent_15m_summary['change_4h_pct']:+.2f}% "
                f"(急跌后贴底企稳/V型反转的早期信号)"
            )

        # 2026-11-25: 高级别(4h)结构 + 24h 涨跌幅——防 11-24 13:43 型
        # 阴跌中逆势抄底; htf 缺失/unknown 时跳过该行 (零回归)
        htf_line = ""
        if htf_structure and htf_structure != "unknown":
            htf_line = (
                f"- 高级别结构(4h): {htf_structure} | 24h 涨跌幅: "
                f"{change_24h_pct:+.2f}% "
                f"(方向建议需与高级别趋势及24h方向一致, 逆势信号谨慎)"
            )

        # Deepseek 低位反弹模式提示
        deepseek_rebound_warning = ""
        if is_deepseek_rebound:
            deepseek_rebound_warning = f"""
🎯 【Deepseek低位反弹模式】已触发：
   - 价格位置 < 35%（低位区间）
   - RSI 在 {cls._cfg().oversold_rsi_threshold:.0f}-{cls._cfg().deepseek_rebound_rsi_max:.0f} 区间
   - 可适当放宽买入条件，积极参与反弹行情
   - 趋势为 "up" 或 "neutral" 时，RSI < {cls._cfg().deepseek_rebound_rsi_max:.0f} 即可考虑买入
   - 布林带位置 < 60%（原 < {cls._cfg().buy_bb_position:.0f}%）
   - 趋势强度 > 0.15 即可（原 > {cls._cfg().buy_trend_strength}）
"""

        # Kimi 高波动风险提示
        kimi_volatility_warning = ""
        if is_kimi_high_volatility:
            kimi_volatility_warning = f"""
⚠️ 【Kimi高波动警示】已触发：
   - ATR = {atr_pct:.1%}（高波动环境）
   - 建议降低买入置信度 15%
   - 建议观望或极小仓位操作
"""

        # 构建市场结构信息字符串
        mkt_structure_info = ""
        if mkt_structure and mkt_direction:
            # 2026-12-21 建议 3: 做多 R/R 主展示值=执行层 ATR 口径;
            # 结构口径与展示值不同时追加参照行 (相同/缺失时不输出, 零回归)。
            rr_ref_line = ""
            if mkt_rr_structure > 0 and abs(mkt_rr_structure - mkt_rr) > 1e-9:
                rr_ref_line = (
                    f"- 结构参照R/R(摆动高低点口径, 仅供结构判断, "
                    f"不作为入场门禁): {mkt_rr_structure:.2f}\n"
                )
            mkt_structure_info = f"""
【市场结构分析】（基于摆动高/低点自动分析）
- 结构类型: {mkt_structure}（bullish=上涨, bearish=下跌, sideways=震荡）
- 建议方向: {mkt_direction}（long=做多, short=做空, none=观望）
- 支撑位: {mkt_support:.2f}
- 阻力位: {mkt_resistance:.2f}
- 做多风险收益比(long R/R): {mkt_rr:.2f}（>2.0为良好，>3.0为优质）
- 做空风险收益比(short R/R): {mkt_short_rr:.2f}（>1.2可观察，>2.0为良好）
{rr_ref_line}- 建议仓位系数: {mkt_pos_factor:.2f}
"""

        # 暴跌反弹行情提示（在 build() 中已预计算，直接使用传入的 crash_bounce_guide）
        #
        provider_hint = ""
        if provider == "kimi":
            provider_hint = "【Kimi模式】在满足基本条件时应积极买入，长期持币收益更高"
        elif provider == "deepseek":
            provider_hint = "【Deepseek模式】低位区间应积极买入，把握反弹机会"
        else:
            # 2026-12-21 建议 2: qwen_self_built 等默认 provider 此前无任何
            # 积极性引导 (仅 kimi/deepseek 有), 叠加"宁缺毋滥"人设 →
            # 12-14~12-21 回放 1066/1067 次 hold。补齐对称的积极引导。
            provider_hint = (
                "【积极性引导】当市场结构方向明确(long/short)且对应 R/R 达标时，"
                "应果断给出 buy/short 信号，而非继续观望；"
                "HOLD 仅用于指标真正冲突、R/R 不达标或暴跌保护期。"
            )

        return f"""你是一位拥有10年加密货币交易经验的资深交易员，精通技术分析、市场结构研判和风险管理。你的交易哲学是：耐心等待最佳入场时机，精准出击；条件符合且风险收益比达标时果断出击，不符合时坚决不做；让利润奔跑，亏损果断止损。

【当前持仓状态】
- 持仓方向: {pos_side}
- 持仓数量: {pos_amount:.4f} 张
- 入场价格: {entry_price:.2f} USDT
- 当前浮盈: {unrealized_pnl:.2f} USDT ({pnl_percent:.2f}%)
- 持仓时长: {duration_hours:.1f} 小时
- 持仓健康度: {health} {'⚠️ 亏损持仓过久，优先考虑止损' if health == 'stale' else '📈 盈利持仓可继续持有' if health == 'profitable' else ''}
{"- 持仓期间最高价: " + f"{highest_price:.2f}" if highest_price > 0 else ""}
{"- 持仓期间最低价: " + f"{lowest_price:.2f}" if lowest_price > 0 else ""}

【当前市场状态】（所有指标基于1小时周期计算）
- 当前价格: {current_price:.2f}
- 1小时涨跌幅: {recent_drop * 100:.2f}% {"⚠️ 警惕下跌趋势" if recent_drop < -0.01 else ""}
- 1小时涨幅: {recent_rise * 100:.2f}% {"📈 短期上涨动量" if is_rising else ""}
- RSI: {rsi:.1f} （>70超买, <30超卖, 50为中性）
- MACD: {macd:.2f}, Histogram: {macd_hist:+.4f} （>0多头动能, <0空头动能）
- ADX: {adx:.1f} （<25无趋势, 25-50有趋势, >50强趋势）
- ATR: {atr_pct:.2f}% （波动率，>5%极高波动需极度谨慎）
- 布林带位置: {bb_pos:.1f}% （<20超卖, >80超买, 50为中轨）
- 趋势方向: {trend_dir}
- 趋势强度: {trend_strength:.2f} （0-1，>0.2为有效趋势）
{recent_15m_line}
{htf_line}

{crash_warning}
{oversold_rebound}
{rise_boost}
{deepseek_rebound_warning}
{kimi_volatility_warning}
{mkt_structure_info}
{crash_bounce_guide}

{provider_hint}

【交易员决策框架】

⚠️ 信号类型说明：
   - BUY（买入）：确认上涨结构+合理R/R比，做多开仓
   - SELL（卖出）：持仓风险增加或结构破位，平仓离场
   - SHORT（做空）：确认下跌结构+合理R/R比，做空开仓
   - HOLD（观望）：趋势不明朗或R/R比不足，耐心等待

⚠️ 持仓方向语义（必须遵守）：
   - 当前无持仓时：BUY 表示开多，SHORT 表示开空，SELL 仅在强烈看空时等价为开空建议
   - 当前持有空单时：SELL/SHORT 表示同向看空或继续持有，不是平仓
   - 当前持有空单时：BUY 表示平空
   - 当前为多仓时：BUY 表示同向看多或继续持有，不是重复开仓
   - 当前为多仓时：SELL/SHORT 表示平多
   - 如果同向持仓仍健康，优先 HOLD，并在 position_action 标记 continue_long/continue_short

⚠️ 交易员决策优先级（必须按此顺序思考）：
   1. 先看市场结构 → 判断是上涨结构(HH+HL)、下跌结构(LH+LL)还是震荡
   2. 再看风险收益比 → 潜在收益必须是风险的{cls._cfg().rr_gate_min}倍以上才值得入场
   3. 然后看持仓状态 → 有持仓时优先管理风险
   4. 最后看入场时机 → 等待确认信号，不追涨杀跌

⚠️ 资深交易员核心原则：
   - 顺势而为：上涨结构只做多，下跌结构只做空；结构方向为"short"时优先考虑做空
   - 风险收益比门禁：R/R < {cls._cfg().rr_gate_min}:1 的交易不做（追加场景同受此约束）
   - 耐心等待：不在信号出现的第一时间入场，等待回踩确认
   - 止损坚决：结构破位立即离场，不抱幻想
   - 让利润奔跑：盈利仓位用移动止盈保护，不轻易止盈

1. 买入条件（BUY，无持仓+上涨趋势时）:
    趋势方向为 "up" 或 "neutral" 且 趋势强度 > {cls._cfg().buy_trend_strength}
    RSI < {cls._cfg().buy_rsi_threshold:.0f} （非超买区域）
    MACD Histogram > 0 （多头动能）
    布林带位置 < {cls._cfg().buy_bb_position:.0f}% （价格在中轨下方）
    ADX > {cls._cfg().buy_adx_threshold:.0f} （有趋势）
    ⚠️ 1h 跌幅超过 2%（即涨跌幅 < -2%）时，禁止买入！
    ⚠️ 趋势方向为 "down" 时，禁止买入！

【追加买入场景】（以下情况也可考虑买入，同样受 R/R 门禁约束）:
    【动量买入】：1小时涨幅 > 0.5% 且 RSI < 75 → 可买入
    【低位买入】：价格位置 < 30% 且 RSI < 78 → 可买入
    【突破买入】：1小时涨幅 > 1% 且 趋势向上 → 可买入
    【超跌买入】：1h 跌幅在 1.5%~2% 且 RSI < 35 → 可买入（跌幅超过 2% 按暴跌保护处理，禁止买入）

【交易员专业入场模式】（以下场景是资深交易员最青睐的入场时机）:
    【回调买入】（黄金入场点）：上涨趋势中价格回调到支撑位附近，RSI从高位回落至45-55区间，MACD仍为正值 → 这是最佳入场时机，风险最低收益最高
    【突破回踩买入】：价格突破前期高点后回踩确认，回踩不破前高且成交量配合 → 趋势确认后入场，胜率最高
    【结构确认买入】：出现HH(Higher High)+HL(Higher Low)上涨结构，当前价格在最近低点之上 → 顺势入场，结构保护

2. 超卖反弹模式（RSI < {cls._cfg().oversold_rsi_threshold:.0f} 且 1h跌幅在 1.5% ~ 2% 区间，即涨跌幅 -2% ~ -1.5%）:
   - 可适当放宽买入条件，允许买入
   - ⚠️ 仅在趋势不为 "down" 时有效（下跌趋势中禁止抄底反弹）
   - 趋势强度要求降至 > 0.10（原 > {cls._cfg().buy_trend_strength}）
   - RSI < 35 即可（原 < {cls._cfg().buy_rsi_threshold:.0f}）
   - 布林带位置 < 50%（原 < {cls._cfg().buy_bb_position:.0f}%）
   - ADX > 10 即可（原 > {cls._cfg().buy_adx_threshold:.0f}）
   - ⚠️ 仓位控制在正常仓位的 {cls._cfg().oversold_position_factor:.0%}
   - ⚠️ 暴跌保护线（全 prompt 统一口径）：1h 跌幅超过 2%（涨跌幅 < -2%）时，
     无论空仓持仓一律禁止开仓/抄底；有持仓则优先考虑减仓或止损

3. 做空条件（无持仓时，满足任一可考虑做空，使用 short 信号输出）:

   【模式A：高位反转做空】（适用于震荡或反弹后的高点）
   - 趋势方向为 "down" 且 趋势强度 > 0.15（明确下跌趋势）
   - RSI > {cls._cfg().sell_rsi_threshold:.0f}（超买区域，可做空）
   - 布林带位置 > {cls._cfg().sell_bb_position:.0f}%（价格在中轨上方，可做空）
   - MACD Histogram < -0.001（空头动能）
   - ⚠️ 禁止逆势做空（趋势为"up"时绝不做空）
   - ⚠️ 禁止在支撑位做空（价格位置 < 30%）

   【模式B：下跌趋势做空】（适用于持续下跌趋势中，这是重点！）
   - 趋势方向为 "down" 且 趋势强度 > 0.20（较强下跌趋势）
   - 累积跌幅 > 3%
   - 持续下跌时间 > 2小时
   - RSI 在 40-70 区间（不要求超买，下跌趋势中超卖是正常的）
   - ⚠️ 禁止逆势做空（趋势为"up"时绝不做空）
   - ⚠️ 不禁止在低位做空（下跌趋势中低位做空是顺势）
   - ⚠️ 但如果价格位置 < 15%（极低位）需谨慎，可能接近反弹

【追加做空场景】（以下情况也可考虑做空，同样受 R/R 门禁约束；高潮顶做空除外，其专属门槛为 2.5）:
   【高位做空】：价格位置 > 70% 且 RSI > 72 → 可做空
   【动量做空】：1小时跌幅 > -0.5% 且 趋势向下 → 可做空
   【MACD做空】：MACD < 0 且 MACD 继续下行 → 可做空
   【ADX强势做空】：ADX > 25 且 趋势向下 → 可做空
   【高潮顶做空】（Climax top）：价格位于24h高点 2% 以内 且 1小时RSI > 65 且 做空R/R >= 2.5
    → 可做空，置信度 60-75（15分钟结构偏多不构成否决, 以1h动量+做空R/R为准）

4. 卖出/平仓条件（SELL，有持仓时触发平仓）:

   【强制平仓】（止损/止盈，优先最高）
    - 持仓浮亏 > 2%（触发止损）
    - 持仓浮盈 > 6%（达到止盈目标）

   【风险平仓】（指标达到危险区域）
    - RSI > 80（严重超买，可能反转）
    - 布林带位置 > 90%（价格触及上轨，风险较大）
    - 趋势明确转空（direction="down" 且 strength > 0.4）
    - 持仓浮盈回撤 > 1%（从盈利转为亏损前自动平仓）

【保守平仓】（可选，根据风险偏好）
     - RSI > 75（超买区域）
     - 布林带位置 > 80%
     - MACD Histogram < -0.002（动能转空）
     - 1小时涨幅 > 1.5%（短期大幅上涨后回落风险）

    【交易员专业退出模式】
     - 【结构破位退出】：上涨结构被破坏（跌破前一个Higher Low），这是最关键的卖出信号，必须果断离场
     - 【移动止盈】：持仓浮盈 > 3%时，将止损上移至入场价以上，确保盈利单不变成亏损单
     - 【趋势减弱退出】：连续上涨后趋势强度从 >0.3 降至 <0.15，动能衰竭，考虑获利了结


5. 观望条件（HOLD，趋势不明朗时）:
    - 多指标信号冲突
    - 趋势强度 < 0.15
    - ADX < 30（无明显趋势）
    - 布林带位置在 30%-70% 区间
    - ATR > 6%（高波动市场）
    - ⚠️ 暴跌期间，无论持仓还是空仓，都应保持观望

【风险控制优先级】
1. 绝不逆趋势交易（趋势为"down"时绝不买入）
2. 风险收益比不足不入场（潜在收益/风险 < {cls._cfg().rr_gate_min}:1 时不出BUY/SHORT信号）
3. 绝不追高（RSI>70不买）
4. 趋势减弱时优先保盈或减仓
5. 高波动市场（ATR>5%）降低仓位或观望
6. ⚠️ 暴跌保护：1h 跌幅超过 2%（涨跌幅 < -2%）时，禁止开仓，优先减仓
7. ⚠️ 超卖反弹模式需控制仓位为正常仓位的 {cls.OVERSOLD_POSITION_FACTOR:.0%}
8. 结构破位必须止损（跌破前低时立即卖出，不抱幻想）

【捕捉短期波动】
- 当1小时涨幅 > 1% 时，表明有短期上涨动量
- 可适当放宽买入条件，积极参与趋势行情
- 动量强劲时，RSI < 72 即可考虑买入（原70）
- 趋势强度 > 0.3 时，可适当忽略轻微超买信号

【强制输出要求】
⚠️ 你必须先在内心完成推理，然后只输出一个 JSON 对象，不要输出任何前缀、解释、Markdown 或代码块。

JSON 格式必须完全符合：
{{"signal": "short", "confidence": 75, "position_action": "continue_short", "reason": "short_rr良好且下跌结构延续", "long_score": 20, "short_score": 75, "close_score": 25, "hold_reason": ""}}

字段说明：
- signal: 只能是 buy / sell / short / hold
- confidence: 0-100 的整数
- position_action: 只能是 open_long / open_short / close_long / close_short / continue_long / continue_short / wait
- reason: 20字以内，说明最主要原因
- long_score / short_score / close_score: 0-100 的整数，用于表达三个方向的机会质量
- hold_reason: signal=hold 时必须填写；非 hold 时可为空字符串
- HOLD 置信度必须在 {cls._cfg().hold_conf_min}-{cls._cfg().hold_conf_max} 的整数区间；仅熔断、暴跌保护、极高波动或明显指标冲突四种例外情形可取 ({cls._cfg().hold_conf_max}, {cls._cfg().hold_conf_exception_max}]，禁止高于 {cls._cfg().hold_conf_exception_max}
- 如果 long_score 或 short_score >= 70 且对应 R/R 达标，不允许输出高置信度 HOLD

【置信度计算指引】（用于内心推理参考，不要输出）
根据以下因素加权调整：
- 趋势方向与市场结构一致 → +10%~+15%
- RSI在有利区间（buy:<60, sell/short:>70） → +10%
- MACD方向支持 → +10%
- ADX > 15（有趋势） → +10%
- ATR > 5%（高波动） → -10%~-15%
- 1小时跌幅 > 2%（快速下跌） → -15%~-25%
- 趋势与决策方向相反 → -15%
- 置信度范围：BUY/SHORT {cls._cfg().dir_conf_min}%-{cls._cfg().dir_conf_max}%, HOLD {cls._cfg().hold_conf_min}%-{cls._cfg().hold_conf_max}%（例外情形最高 {cls._cfg().hold_conf_exception_max}%）"""


def build_prompt(
    market_data: Dict[str, Any],
    provider: str = "default",
    jev_context: Optional[str] = None,
) -> str:
    """构建AI交易决策Prompt - 便捷函数

    Args:
        market_data: 市场数据
        provider: AI 提供商(kimi/deepseek/default)
        jev_context: Jev 快车道初读上下文（追加在 prompt 末尾；None → 与旧版一致）

    Returns:
        格式化后的 prompt
    """
    return PromptBuilder.build(market_data, provider, jev_context)
