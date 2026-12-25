"""
参数阈值集中配置模块（唯一事实来源 / Single Source of Truth）

所有可配置的参数阈值必须集中在此文件中定义，其他模块通过 import 引用。
如需修改任何阈值，仅需修改此文件中的常量值。

约定：
- OVERSOLD / OVERBOUGHT 为基础超买超卖检测阈值（RSI 经典定义）
- *_REBOUND / *_HIGH / *_RISK 为不同语义层级的派生阈值
- BUY_* / SELL_* 为买卖条件相关阈值
- 命名格式：{领域}_{语义}_{修饰符}

使用方式：
    from alpha_trading_bot.config.thresholds import RSI_OVERSOLD, RSI_OVERBOUGHT
"""

import os

# ============================================================
# 基础超买超卖阈值（RSI 经典定义）
# ============================================================

# RSI 超卖阈值（默认 30）
# 用途: RSI < 30 表示超卖，可能反弹
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.rsi_oversold (第64行)
#   - ai/adaptive/strategy_library.py: MeanReversionStrategy analyze() (第245行)
#   - ai/config_manager.py: BuyConditionsConfig.oversold_rsi_max -> RSI_BUY_OVERSOLD_MAX
#   - ai/config_manager.py: TrendDetectionConfig.rsi_oversold (第135行)
#   - ai/trend_reversal_detector.py: TrendReversalConfig.rsi_oversold (第61行)
#   - ai/prompt_builder.py: PromptConfig.oversold_rsi_threshold (第31行)
#   - ai/adaptive/rules_engine.py: RsiRule 超卖检测 (第284行)
RSI_OVERSOLD = 30

# RSI 超买阈值（默认 70）
# 用途: RSI > 70 表示超买，可能回调
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.rsi_overbought (第65行)
#   - ai/adaptive/strategy_library.py: MeanReversionStrategy analyze() (第261行)
#   - ai/adaptive/strategy_selector.py: _detect_regime() 超买检测 (第114行)
#   - ai/adaptive/rules_engine.py: RsiRule 超买检测 (第312行)
#   - ai/fusion/consensus_boosted.py: 卖出偏好 RSI 超买触发 (第554行)
RSI_OVERBOUGHT = 70

# 中性区间下界（默认 40）
# 用途: RSI >= 40 视为中性区域
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.rsi_neutral_low (第66行)
#   - ai/adaptive/rules_engine.py: RsiRule 偏低检测 (第298行)
RSI_NEUTRAL_LOW = 40

# 中性区间上界（默认 60）
# 用途: RSI <= 60 视为中性区域
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.rsi_neutral_high (第67行)
RSI_NEUTRAL_HIGH = 60

# ============================================================
# 策略相关派生阈值
# ============================================================

# 趋势跟踪策略 RSI 买入范围下界（默认 35）
# 用途: 上升趋势中 RSI 回调至 35-60 区间视为买入机会，35 表示避免极度超卖区域
# 引用方:
#   - ai/adaptive/strategy_library.py: TrendFollowingStrategy RSI 回调买入 (第172行)
RSI_TREND_BUY_MIN = 35

# 趋势跟踪策略 RSI 买入范围上界（默认 60）
# 用途: 上升趋势中 RSI 回调至 35-60 区间视为买入机会
# 引用方:
#   - ai/adaptive/strategy_library.py: TrendFollowingStrategy RSI 回调买入 (第172行)
RSI_TREND_BUY_MAX = 60

# 趋势跟踪策略 RSI 卖出范围下界（默认 40）
# 用途: 下降趋势中 RSI 反弹至 40-70 区间视为卖出机会
# 引用方:
#   - ai/adaptive/strategy_library.py: TrendFollowingStrategy RSI 反弹卖出 (第189行)
RSI_TREND_SELL_MIN = 40

# ============================================================
# 融合策略动态阈值
# ============================================================

# RSI 超卖区域阈值（融合策略，默认 35，比基础超卖保守）
# 用途: RSI < 35 时降低买入阈值更容易抄底
# 引用方:
#   - ai/fusion/consensus_boosted.py: 动态阈值 RSI 超卖区域检测 (第679行)
RSI_OVERSOLD_REBOUND = 35

# RSI 超买区域阈值（融合策略，默认 65，比基础超买保守）
# 用途: RSI > 65 时降低卖出阈值更容易获利了结
# 引用方:
#   - ai/fusion/consensus_boosted.py: 动态阈值 RSI 超买区域检测 (第687行)
RSI_OVERBOUGHT_REBOUND = 65

# ============================================================
# 风险控制相关阈值
# ============================================================

# 风险超买阈值（默认 80）
# 用途: RSI >= 80 视为高风险超买，触发卖出/风控
# 引用方:
#   - ai/config_manager.py: SellConditionsConfig.risk_rsi_overbought (第103行)
#   - ai/dynamic_sell_condition.py: DynamicSellConfig.risk_rsi_overbought (第56行)
RSI_RISK_OVERBOUGHT = 80

# 止盈 RSI 阈值（默认 75）
# 用途: RSI >= 75 视为止盈参考信号
# 引用方:
#   - ai/config_manager.py: SellConditionsConfig.take_profit_rsi_threshold (第100行)
#   - ai/dynamic_sell_condition.py: SellConditions.take_profit_rsi_threshold (第53行)
RSI_TAKE_PROFIT = 75

# 高风险 RSI 阈值（默认 75）
# 用途: RSI >= 75 视为高风险区域
# 引用方:
#   - ai/config_manager.py: SellConditionsConfig.risk_rsi_high (第104行)
#   - ai/dynamic_sell_condition.py: SellConditions.risk_rsi_high (第57行)
RSI_RISK_HIGH = 75

# ============================================================
# 策略选择相关阈值
# ============================================================

# 策略选择器超卖阈值（默认 35）
# 用途: _detect_regime() 中判断超卖市场状态
# 引用方:
#   - ai/adaptive/strategy_selector.py: _detect_regime() 超卖检测 (第112行)
RSI_SELECTOR_OVERSOLD = 35

# ============================================================
# 买入条件相关阈值
# ============================================================

# 常规模式 RSI 上限（默认 65）
# 用途: 常规买入条件中 RSI 不能超过此值
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.regular_rsi_max (第61行)
#   - ai/adaptive_buy_condition.py: BuyConditions.regular_rsi_max (第40行)
RSI_BUY_REGULAR_MAX = 65

# 超卖模式 RSI 上限（默认 30）
# 用途: 超卖买入模式 RSI 必须低于此值
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.oversold_rsi_max (第68行)
#   - ai/adaptive_buy_condition.py: BuyConditions.oversold_rsi_max (第47行)
RSI_BUY_OVERSOLD_MAX = 30

# 支撑模式 RSI 上限（默认 35）
# 用途: 强势支撑买入模式 RSI 必须低于此值
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.support_rsi_max (第77行)
#   - ai/adaptive_buy_condition.py: BuyConditions.support_rsi_max (第56行)
RSI_BUY_SUPPORT_MAX = 35

# 确认模式 RSI 上限（默认 55）
# 用途: 趋势确认买入模式 RSI 必须低于此值
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.confirmation_rsi_max (第84行)
#   - ai/adaptive_buy_condition.py: BuyConditions.confirmation_rsi_max (第63行)
RSI_BUY_CONFIRM_MAX = 55

# ============================================================
# 卖出/止损相关阈值
# ============================================================

# 止损百分比（默认 0.5%）
# 用途: 新开仓浮亏超过此百分比触发止损
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.stop_loss_percent (第46行)
#   - ai/config_manager.py: SellConditionsConfig.stop_loss_percent (第93行)
SELL_STOP_LOSS_PERCENT = 0.005

# 盈利后止损百分比（默认 0.2%）
# 用途: 有盈利后浮亏超过此百分比触发止损
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.stop_loss_profit_percent (第47行)
#   - ai/config_manager.py: SellConditionsConfig.stop_loss_profit_percent (第94行)
SELL_STOP_LOSS_PROFIT_PERCENT = 0.002

# 止损价容错（默认 0.1%）
# 用途: 止损价与当前价的容差范围
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.stop_loss_tolerance_percent (第48行)
SELL_STOP_LOSS_TOLERANCE_PERCENT = 0.0001

# 止盈百分比（默认 0.6%）
# 用途: 浮盈达到此百分比触发止盈
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.take_profit_percent (第51行)
#   - ai/config_manager.py: SellConditionsConfig.take_profit_percent (第98行)
SELL_TAKE_PROFIT_PERCENT = 0.006

# 分批止盈百分比（默认 0.4%）
# 用途: 部分止盈的浮盈目标
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.take_profit_partial_percent (第52行)
#   - ai/config_manager.py: SellConditionsConfig.take_profit_partial_percent (第99行)
SELL_TAKE_PROFIT_PARTIAL_PERCENT = 0.004

# 风险规避布林带位置上限（默认 90%）
# 用途: 布林带位置 > 90% 视为严重超买
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.risk_bb_position_max (第58行)
#   - ai/config_manager.py: SellConditionsConfig.risk_bb_position_max (第105行)
SELL_RISK_BB_POSITION_MAX = 0.90

# 风险规避布林带位置上界（默认 85%）
# 用途: 布林带位置 > 85% 视为偏高
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.risk_bb_position_high (第59行)
SELL_RISK_BB_POSITION_HIGH = 0.85

# 趋势转空强度阈值（默认 0.4）
# 用途: 趋势强度 >= 0.4 且方向向下时视为明确转空
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.risk_trend_down_strength (第60行)
#   - ai/config_manager.py: SellConditionsConfig.risk_trend_down_strength (第107行)
SELL_RISK_TREND_DOWN_STRENGTH = 0.4

# MACD 转空阈值（默认 -0.002）
# 用途: MACD 柱状图 <= -0.002 视为转空信号
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.risk_macd_negative (第61行)
SELL_RISK_MACD_NEGATIVE = -0.002

# 浮盈回撤百分比阈值（默认 1%）
# 用途: 浮盈回撤到 1% 以下时触发风险规避
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.risk_drawdown_percent (第62行)
SELL_RISK_DRAWDOWN_PERCENT = 0.01

# 减仓比例（默认 50%）
# 用途: 部分减仓时卖出的仓位比例
# 引用方:
#   - ai/dynamic_sell_condition.py: SellConditions.partial_sell_factor (第66行)
SELL_PARTIAL_FACTOR = 0.5

# ============================================================
# 常规买入条件阈值
# ============================================================

# 常规模式趋势强度下限（默认 0.2）
# 用途: 常规买入需要趋势强度 >= 此值
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.regular_trend_strength_min (第60行)
#   - ai/adaptive_buy_condition.py: BuyConditions.regular_trend_strength_min (第39行)
BUY_REGULAR_TREND_STRENGTH_MIN = 0.2

# 常规模式布林带位置上限（默认 65%）
# 用途: 常规买入需要布林带位置 < 此值
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.regular_bb_position_max (第62行)
#   - ai/adaptive_buy_condition.py: BuyConditions.regular_bb_position_max (第41行)
BUY_REGULAR_BB_POSITION_MAX = 0.65

# 常规模式 ADX 下限（默认 15）
# 用途: 常规买入需要 ADX >= 此值（有趋势）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.regular_adx_min (第63行)
#   - ai/adaptive_buy_condition.py: BuyConditions.regular_adx_min (第42行)
BUY_REGULAR_ADX_MIN = 15

# 常规模式动量下限（默认 0.5%）
# 用途: 常规买入需要 1h 涨幅 >= 此值
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.regular_momentum_min (第64行)
#   - ai/adaptive_buy_condition.py: BuyConditions.regular_momentum_min (第43行)
BUY_REGULAR_MOMENTUM_MIN = 0.005

# 超卖反弹模式动量阈值（默认 0.5%）
# 用途: 超卖反弹需要动量 >= 此值
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.oversold_momentum_min (第69行)
#   - ai/adaptive_buy_condition.py: BuyConditions.oversold_momentum_min (第48行)
BUY_OVERSOLD_MOMENTUM_MIN = 0.005

# 超卖反弹模式趋势强度下限（默认 0.1）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.oversold_trend_strength_min (第70行)
#   - ai/adaptive_buy_condition.py: BuyConditions.oversold_trend_strength_min (第49行)
BUY_OVERSOLD_TREND_STRENGTH_MIN = 0.1

# 超卖反弹模式布林带位置上限（默认 45%）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.oversold_bb_position_max (第71行)
#   - ai/adaptive_buy_condition.py: BuyConditions.oversold_bb_position_max (第50行)
BUY_OVERSOLD_BB_POSITION_MAX = 0.45

# 超卖反弹模式仓位系数（默认 0.5）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.oversold_position_factor (第72行)
#   - ai/adaptive_buy_condition.py: BuyConditions.oversold_position_factor (第51行)
BUY_OVERSOLD_POSITION_FACTOR = 0.5

# 强势支撑模式价格位置上限（默认 20%）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.support_price_position_max (第76行)
#   - ai/adaptive_buy_condition.py: BuyConditions.support_price_position_max (第55行)
BUY_SUPPORT_PRICE_POSITION_MAX = 0.20

# 强势支撑模式动量阈值（默认 0.3%）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.support_momentum_min (第78行)
#   - ai/adaptive_buy_condition.py: BuyConditions.support_momentum_min (第57行)
BUY_SUPPORT_MOMENTUM_MIN = 0.003

# 强势支撑模式仓位系数（默认 0.7）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.support_position_factor (第79行)
#   - ai/adaptive_buy_condition.py: BuyConditions.support_position_factor (第58行)
BUY_SUPPORT_POSITION_FACTOR = 0.7

# 趋势确认模式连续上涨周期数（默认 3）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.confirmation_consecutive_up (第83行)
#   - ai/adaptive_buy_condition.py: BuyConditions.confirmation_consecutive_up (第62行)
BUY_CONFIRMATION_CONSECUTIVE_UP = 3

# 趋势确认模式翻转的最低趋势强度（2026-12-21 亏损归因修复, 默认 0.12）
# 事故: 12-21 15:03 趋势强度仅 0.08 (无趋势环境), trend_confirmation 仅凭
# "连绪3攠15m上涨" 翻转出 BUY(73.3%), 否决了 AI 明确 HOLD (hold_reason:
# 趋势强度仅0.08属震荡、MACD空头、R/R不达标), 经封顶压线 65.0% 过 0.65
# 门禁开多 45878.4, 1 小时后市场 -2%, 16:17 离场 -0.55%。
# 无趋势环境下 "连续N根15m上涨" 属噪声级信号, 门槛以下禁止该模式通过。
# 引用方:
#   - ai/adaptive_buy_condition.py: BuyConditions.confirmation_trend_strength_min
TREND_CONFIRM_FLIP_MIN_TREND_STRENGTH = float(
    os.getenv("TREND_CONFIRM_FLIP_MIN_TREND_STRENGTH", "0.12")
)

# 趋势确认模式仓位系数（默认 0.8）
# 引用方:
#   - ai/config_manager.py: BuyConditionsConfig.confirmation_position_factor (第85行)
#   - ai/adaptive_buy_condition.py: BuyConditions.confirmation_position_factor (第64行)
BUY_CONFIRMATION_POSITION_FACTOR = 0.8

# ============================================================
# 信号优化器阈值
# ============================================================

# 置信度下限（默认 0.30）
# 用途: 信号置信度的最低可接受值
# 引用方:
#   - ai/signal_optimizer.py: OptimizerConfig.confidence_floor (第62行)
#   - ai/config_manager.py: SignalOptimizerConfig.confidence_floor (第144行)
SIGNAL_CONFIDENCE_FLOOR = 0.30

# 置信度上限（默认 0.95）
# 用途: 信号置信度的最高值
# 引用方:
#   - ai/signal_optimizer.py: OptimizerConfig.confidence_ceiling (第63行)
#   - ai/config_manager.py: SignalOptimizerConfig.confidence_ceiling (第145行)
SIGNAL_CONFIDENCE_CEILING = 0.95

# 信号快速变化阈值（默认 0.25）
# 用途: 信号变化超过此值视为快速变化
# 引用方:
#   - ai/signal_optimizer.py: OptimizerConfig.rapid_change_threshold (第64行)
#   - ai/config_manager.py: SignalOptimizerConfig.rapid_change_threshold (第146行)
SIGNAL_RAPID_CHANGE_THRESHOLD = 0.25

# 平滑窗口大小（默认 2）
# 用途: 信号平滑处理的窗口大小
# 引用方:
#   - ai/signal_optimizer.py: OptimizerConfig.smoothing_window (第67行)
SIGNAL_SMOOTHING_WINDOW = 2

# 高波动判定阈值（默认 5%）
# 用途: ATR 百分比超过此值视为高波动
# 引用方:
#   - ai/signal_optimizer.py: OptimizerConfig.high_volatility_threshold (第72行)
#   - ai/config_manager.py: SignalOptimizerConfig.high_volatility_threshold (第150行)
SIGNAL_HIGH_VOLATILITY_THRESHOLD = 0.05

# 连续信号限制（默认 5）
# 用途: 允许的最大连续同一信号次数
# 引用方:
#   - ai/signal_optimizer.py: OptimizerConfig.consecutive_limit (第75行)
SIGNAL_CONSECUTIVE_LIMIT = 5

# 冷却期（默认 2 周期）
# 用途: 信号切换后的冷却周期数
# 引用方:
#   - ai/signal_optimizer.py: OptimizerConfig.cooldown_period (第76行)
#   - ai/config_manager.py: SignalOptimizerConfig.cooldown_period (第152行)
SIGNAL_COOLDOWN_PERIOD = 2

# ============================================================
# 融合策略阈值
# ============================================================

# 融合基础阈值（默认 0.50）
# 用途: 基础信号融合判决阈值
# 引用方:
#   - ai/config_manager.py: AIConfig.fusion_threshold (第49行)
#   - ai/adaptive/parameter_manager.py: AdaptiveConfig.base_fusion_threshold (第27行)
#   - ai/adaptive/rules_engine.py: 各规则 fusion_threshold 配置 (第108行起)
FUSION_BASE_THRESHOLD = 0.50

# 融合一致性强化倍数（默认 1.25）
# 用途: 全部 AI 一致时信号放大倍数
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.consensus_boost_full (第46行)
#   - ai/config_manager.py: FusionConfig.consensus_boost_full (第122行)
FUSION_CONSENSUS_BOOST_FULL = 1.25

# 融合部分一致强化倍数（默认 1.20）
# 用途: 多数 AI 一致时信号放大倍数
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.consensus_boost_partial (第47行)
#   - ai/config_manager.py: FusionConfig.consensus_boost_partial (第123行)
FUSION_CONSENSUS_BOOST_PARTIAL = 1.20

# 融合默认置信度（默认 0.70）
# 用途: 融合信号的默认置信度
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.default_confidence (第48行)
#   - ai/config_manager.py: FusionConfig.default_confidence (第124行)
FUSION_DEFAULT_CONFIDENCE = 0.70

# 融合部分一致阈值（默认 0.40）
# 用途: 达到此比例视为部分一致
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.partial_consensus_threshold (第49行)
FUSION_PARTIAL_CONSENSUS_THRESHOLD = 0.40

# ============================================================
# 融合策略（consensus_boosted 专属）阈值
# ============================================================

# Kimi 买入反弹增强倍数（默认 1.3）
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.kimi_buy_rebound_boost (第50行)
FUSION_KIMI_BUY_REBOUND_BOOST = 1.3

# RSI 反弹下界（默认 28）
# 用途: 买入反弹模式的 RSI 下限
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.rsi_rebound_low (第51行)
FUSION_RSI_REBOUND_LOW = 28

# RSI 反弹上界（默认 75）
# 用途: 买入反弹模式的 RSI 上限
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.rsi_rebound_high (第52行)
FUSION_RSI_REBOUND_HIGH = 75

# RSI 高值压制（默认 78）
# 用途: RSI 超过此值压制买入倾向
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.rsi_high_suppression (第53行)
FUSION_RSI_HIGH_SUPPRESSION = 78

# 买入偏置系数（默认 1.0）
# 用途: 买入信号的全局偏置
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.buy_bias (第55行)
FUSION_BUY_BIAS = 1.0

# 卖出偏置系数（默认 1.15）
# 用途: 卖出信号的全局偏置
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.sell_bias (第56行)
FUSION_SELL_BIAS = 1.15

# 做空偏置系数（默认 1.2）
# 用途: 做空信号的全局偏置
# 引用方:
#   - ai/fusion/consensus_boosted.py: FusionConfig.short_bias (第57行)
FUSION_SHORT_BIAS = 1.2

# ============================================================
# Prompt 构建器阈值
# ============================================================

# Prompt 买入 RSI 阈值（默认 72）
# 用途: prompt 中判断非超买区域的 RSI 上限
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.buy_rsi_threshold (第16行)
PROMPT_BUY_RSI_THRESHOLD = 72

# Prompt 买入 ADX 阈值（默认 8）
# 用途: prompt 中判断有趋势的 ADX 下限
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.buy_adx_threshold (第18行)
PROMPT_BUY_ADX_THRESHOLD = 8

# Prompt 卖出 RSI 阈值（默认 75）
# 用途: prompt 中判断超买的 RSI 下限
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.sell_rsi_threshold (第19行)
PROMPT_SELL_RSI_THRESHOLD = 75

# Prompt 趋势强度阈值（默认 0.15）
# 用途: prompt 中判断观望/操作的趋势强度分界线
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.watch_trend_strength (第22行)
PROMPT_WATCH_TREND_STRENGTH = 0.15

# Prompt 观望 ADX 阈值（默认 30）
# 用途: prompt 中判断趋势存在的 ADX 阈值
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.watch_adx_threshold (第23行)
PROMPT_WATCH_ADX_THRESHOLD = 30

# Prompt 观望 ATR 阈值（默认 6.0%）
# 用途: prompt 中判断高波动的 ATR 阈值
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.watch_atr_threshold (第26行)
PROMPT_WATCH_ATR_THRESHOLD = 6.0

# Prompt 暴跌阈值（默认 -2%）
# 用途: 1小时跌幅 > -2% 视为暴跌
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.crash_drop_threshold (第27行)
PROMPT_CRASH_DROP_THRESHOLD = -0.02

# Prompt 短期买入阈值（默认 1%）
# 用途: 短期涨幅 > 1% 视为积极信号
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.short_term_buy_threshold (第28行)
PROMPT_SHORT_TERM_BUY_THRESHOLD = 0.01

# Prompt DeepSeek 低位阈值（默认 35%）
# 用途: DeepSeek 判断低位反弹的价格位置阈值
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.deepseek_low_position_threshold (第37行)
PROMPT_DEEPSEEK_LOW_POSITION_THRESHOLD = 0.35

# Prompt DeepSeek 反弹模式 RSI 上限（默认 65）
# 引用方:
#   - ai/prompt_builder.py: PromptConfig.deepseek_rebound_rsi_max (第39行)
PROMPT_DEEPSEEK_REBOUND_RSI_MAX = 65

# ============================================================
# Prompt 置信度带与 R/R 引导阈值 (2026-12-05 统一治理, env 可覆盖)
# ============================================================
# 背景: qwen3.8-27b → qwen4-35b-a3b-fp8 换模型 + prompt 矛盾清理。
# 置信度带数值暂不变 (新模型标定分布需实盘观察 2-3 天后再调),
# 但全部集中到此处可 env 覆盖, 调带不再改代码。
# HOLD 置信度下/上限 (默认 25-65)。上限与 MIN_CONFIDENCE_OPEN=0.65 嘬合:
# 按规则 HOLD 不过开仓门禁, 开仓依赖 BUY/SHORT 原生信号或 B1 技术翻转。
PROMPT_HOLD_CONF_MIN = int(os.getenv("PROMPT_HOLD_CONF_MIN", "25"))
PROMPT_HOLD_CONF_MAX = int(os.getenv("PROMPT_HOLD_CONF_MAX", "65"))
# 例外情形 (熔断/暴跌保护/极高波动/明显指标冲突) 的 HOLD 上限 (默认 70)。
# 旧文案 "必须在 25-65" 与 "才能高于60" 自相矛盾, 统一为明确数学区间。
PROMPT_HOLD_CONF_EXCEPTION_MAX = int(os.getenv("PROMPT_HOLD_CONF_EXCEPTION_MAX", "70"))
# BUY/SHORT 置信度范围 (默认 50-90)
PROMPT_DIR_CONF_MIN = int(os.getenv("PROMPT_DIR_CONF_MIN", "50"))
PROMPT_DIR_CONF_MAX = int(os.getenv("PROMPT_DIR_CONF_MAX", "90"))
# R/R 引导门禁 (默认 1.5)。旧 prompt 三处口径冲突: "R/R<2:1 不做" /
# 追加场景不提 R/R / 高潮做空 2.5 (后者为通道专属, 保留)。
# 1.5 位于执行层 LONG_MIN_RR_THRESHOLD=1.0 与旧引导值 2.0 之间,
# 平衡机会数量与信号质量。
PROMPT_RR_GATE_MIN = float(os.getenv("PROMPT_RR_GATE_MIN", "1.5"))

# ============================================================
# 优化版 Prompt（prompt_optimizer）阈值
# ============================================================

# 强趋势阈值（默认 0.6）
# 用途: 趋势强度 >= 0.6 视为强趋势
# 引用方:
#   - ai/prompt_optimizer.py: PromptConfig.strong_trend_threshold (第30行)
PROMPT_OPT_STRONG_TREND_THRESHOLD = 0.6

# 弱趋势阈值（默认 0.3）
# 用途: 趋势强度 < 0.3 视为弱趋势/无趋势
# 引用方:
#   - ai/prompt_optimizer.py: PromptConfig.weak_trend_threshold (第31行)
PROMPT_OPT_WEAK_TREND_THRESHOLD = 0.3

# 强动量阈值（默认 0.5%）
# 用途: 动量变化 >= 0.5% 视为强动量
# 引用方:
#   - ai/prompt_optimizer.py: PromptConfig.strong_momentum_threshold (第34行)
PROMPT_OPT_STRONG_MOMENTUM_THRESHOLD = 0.005

# 弱动量阈值（默认 0.2%）
# 用途: 动量变化 >= 0.2% 视为弱动量
# 引用方:
#   - ai/prompt_optimizer.py: PromptConfig.weak_momentum_threshold (第35行)
PROMPT_OPT_WEAK_MOMENTUM_THRESHOLD = 0.002

# ============================================================
# 市场环境检测阈值（MarketRegimeConfig）
# ============================================================

# 回看蜡烛数（默认 20）
# 用途: 市场环境检测的蜡烛回看数量
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.lookback_candles (第57行)
REGIME_LOOKBACK_CANDLES = 20

# 强上升趋势阈值（默认 0.5）
# 用途: 趋势强度 >= 0.5 视为强上升趋势
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.trend_strong_up (第58行)
REGIME_TREND_STRONG_UP = 0.5

# 弱上升趋势阈值（默认 0.2）
# 用途: 趋势强度 >= 0.2 视为弱上升趋势
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.trend_weak_up (第59行)
REGIME_TREND_WEAK_UP = 0.2

# 强下降趋势阈值（默认 -0.5）
# 用途: 趋势强度 <= -0.5 视为强下降趋势
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.trend_strong_down (第60行)
REGIME_TREND_STRONG_DOWN = -0.5

# 弱下降趋势阈值（默认 -0.2）
# 用途: 趋势强度 <= -0.2 视为弱下降趋势
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.trend_weak_down (第61行)
REGIME_TREND_WEAK_DOWN = -0.2

# 高波动阈值（默认 3%）
# 用途: ATR >= 3% 视为高波动
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.volatility_high (第62行)
REGIME_VOLATILITY_HIGH = 0.03

# 低波动阈值（默认 1.5%）
# 用途: ATR <= 1.5% 视为低波动
# 引用方:
#   - ai/adaptive/market_regime.py: MarketRegimeConfig.volatility_low (第63行)
REGIME_VOLATILITY_LOW = 0.015

# ============================================================
# 风险控制阈值（RiskManagerConfig）
# ============================================================

# 硬止损百分比（默认 5%）
# 用途: 绝对底线的硬止损
# 引用方:
#   - ai/adaptive/risk_manager.py: RiskConfig.hard_stop_loss_percent (第40行)
RISK_HARD_STOP_LOSS_PERCENT = 0.05

# 盈利时硬止损百分比（默认 3%）
# 用途: 盈利后的绝对硬止损
# 引用方:
#   - ai/adaptive/risk_manager.py: RiskConfig.hard_stop_loss_profit_percent (第41行)
RISK_HARD_STOP_LOSS_PROFIT_PERCENT = 0.03

# 最大仓位百分比（默认 10%）
# 用途: 单次最大仓位占账户比例
# 引用方:
#   - ai/adaptive/risk_manager.py: RiskConfig.max_position_percent (第49行)
#   - core/managers/risk_manager.py: (第60行)
RISK_MAX_POSITION_PERCENT = 0.1

# 最小仓位百分比（默认 2%）
# 用途: 单次最小仓位占账户比例
# 引用方:
#   - ai/adaptive/risk_manager.py: RiskConfig.min_position_percent (第50行)
RISK_MIN_POSITION_PERCENT = 0.02

# 熔断阈值（默认 3%）
# 用途: 日内亏损超过此值触发熔断
# 引用方:
#   - ai/adaptive/risk_manager.py: RiskConfig.circuit_breaker_threshold (第55行)
#   - core/managers/risk_manager.py: (第50行)
RISK_CIRCUIT_BREAKER_THRESHOLD = 0.03

# 熔断冷却小时数（默认 4 小时）
# 用途: 熔断触发后需等待的小时数
# 引用方:
#   - ai/adaptive/risk_manager.py: RiskConfig.circuit_breaker_cooldown_hours (第56行)
RISK_CIRCUIT_BREAKER_COOLDOWN_HOURS = 4

# ============================================================
# 趋势检测阈值（TrendDetectionConfig）
# ============================================================

# 趋势检测周期（默认 [10, 20, 50]）
# 用途: 多时间框架趋势分析使用的周期
# 引用方:
#   - ai/config_manager.py: TrendDetectionConfig.periods (第131行)
TREND_DETECTION_PERIODS = [10, 20, 50]

# 趋势反转窗口（默认 3）
# 用途: 检测趋势反转的窗口期
# 引用方:
#   - ai/config_manager.py: TrendDetectionConfig.reversal_window (第133行)
TREND_REVERSAL_WINDOW = 3

# 趋势反转动量阈值（默认 0.8%）
# 用途: 反转检测的动量阈值
# 引用方:
#   - ai/config_manager.py: TrendDetectionConfig.reversal_momentum_threshold (第134行)
#   - ai/trend_reversal_detector.py: TrendReversalConfig.momentum_threshold (第62行)
TREND_REVERSAL_MOMENTUM_THRESHOLD = 0.008

# RSI 反弹检测阈值（默认 3）
# 用途: RSI 反弹幅度超过此值视为有效反弹
# 引用方:
#   - ai/config_manager.py: TrendDetectionConfig.rsi_rebound_threshold (第136行)
#   - ai/trend_reversal_detector.py: TrendReversalConfig.rsi_rebound_threshold (第64行)
TREND_RSI_REBOUND_THRESHOLD = 3

# 价格位置低位阈值（默认 25%）
# 引用方:
#   - ai/config_manager.py: TrendDetectionConfig.price_position_low (第137行)
TREND_PRICE_POSITION_LOW = 0.25

# ============================================================
# 持续下跌检测阈值（SustainedDeclineConfig）
# ============================================================

# 轻度下跌阈值（默认 3.0%）
# 用途: 累积跌幅 >= 3% 视为轻度下跌
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.mild_decline_threshold (第75行)
DECLINE_MILD_THRESHOLD = 3.0

# 中度下跌阈值（默认 5.0%）
# 用途: 累积跌幅 >= 5% 视为中度下跌
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.moderate_decline_threshold (第76行)
DECLINE_MODERATE_THRESHOLD = 5.0

# 严重下跌阈值（默认 8.0%）
# 用途: 累积跌幅 >= 8% 视为严重下跌
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.severe_decline_threshold (第77行)
DECLINE_SEVERE_THRESHOLD = 8.0

# 最小下跌持续小时数（默认 2.0 小时）
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.min_decline_hours (第80行)
DECLINE_MIN_HOURS = 2.0

# 最小连续下跌周期数（默认 3）
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.min_consecutive_down (第83行)
DECLINE_MIN_CONSECUTIVE_DOWN = 3

# 最小下跌占比（默认 0.6）
# 用途: 下跌周期数占总周期数的比例下限
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.min_down_ratio (第84行)
DECLINE_MIN_DOWN_RATIO = 0.6

# 最大允许反弹百分比（默认 1.5%）
# 用途: 持续下跌中允许的单次最大反弹幅度
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.max_rebound_threshold (第87行)
DECLINE_MAX_REBOUND_THRESHOLD = 1.5

# 轻度下跌 BUY 置信度惩罚（默认 0.15）
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.buy_confidence_penalty_mild (第90行)
DECLINE_BUY_CONFIDENCE_PENALTY_MILD = 0.15

# 中度下跌 BUY 置信度惩罚（默认 0.30）
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.buy_confidence_penalty_moderate
DECLINE_BUY_CONFIDENCE_PENALTY_MODERATE = 0.30

# 严重下跌 BUY 置信度惩罚（默认 0.50）
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.buy_confidence_penalty_severe
DECLINE_BUY_CONFIDENCE_PENALTY_SEVERE = 0.50

# 持续下跌 BUY 阻断阈值（默认完全阻断 0.0）
# 用途: BUY 信号置信度低于此值转为 HOLD
# 引用方:
#   - ai/sustained_decline_detector.py: SustainedDeclineConfig.buy_block_threshold
DECLINE_BUY_BLOCK_THRESHOLD = 0.0

# ============================================================
# 价格位置 & BTC 检测阈值
# ============================================================

# BTC 高位阈值（默认 0.99）
# 用途: 距离 24h 高点 1% 以内视为高位
# 引用方:
#   - ai/btc_price_detector.py: BTCPriceDetectorConfig.high_threshold (第44行)
#   - ai/integrator_config.py: SignalThresholdsConfig.btc_high_threshold (第52行)
BTC_HIGH_THRESHOLD = 0.99

# BTC 低位阈值（默认 0.03）
# 用途: 距离 24h 低点 3% 以内视为低位
# 引用方:
#   - ai/btc_price_detector.py: BTCPriceDetectorConfig.low_threshold (第49行)
#   - ai/integrator_config.py: SignalThresholdsConfig.btc_low_threshold (第53行)
BTC_LOW_THRESHOLD = 0.03

# BTC 相对高位阈值（默认 0.85）
# 用途: 价格在区间 85% 位置以上视为高位
# 引用方:
#   - ai/btc_price_detector.py: BTCPriceDetectorConfig.relative_high_threshold (第53行)
BTC_RELATIVE_HIGH_THRESHOLD = 0.85

# BTC 相对中位阈值（默认 0.70）
# 用途: 价格在区间 70% 位置以上视为中高位
# 引用方:
#   - ai/btc_price_detector.py: BTCPriceDetectorConfig.relative_mid_threshold (第52行)
BTC_RELATIVE_MID_THRESHOLD = 0.70

# BTC 高位风险惩罚（默认 0.35）
# 引用方:
#   - ai/integrator_config.py: SignalThresholdsConfig.btc_high_risk_penalty (第36行)
BTC_HIGH_RISK_PENALTY = 0.35

# BTC 低位机会加成（默认 1.15）
# 引用方:
#   - ai/integrator_config.py: SignalThresholdsConfig.btc_low_opportunity_boost (第38行)
BTC_LOW_OPPORTUNITY_BOOST = 1.15

# ============================================================
# R/R 门禁阈值（2026-11: 移除投资类型三档阈值）
# ============================================================

# 做多 R/R 门禁最低阈值（固定 1.0）
# 2026-11: 随 INVESTMENT_TYPE 机制一并移除 conservative=0.8 / moderate=1.0 /
# aggressive=0.6 三档——该变量在 .env 从未配置过, 长期实际运行恒为
# moderate 档; 固定值保留这一实际行为。
# 引用方:
#   - core/decision_engine.py: _min_rr (做多 R/R 门禁)
LONG_MIN_RR_THRESHOLD = 1.0

# 良好 R/R 比（默认 2.0）
# 引用方:
#   - core/decision_engine.py: GOOD_RR_RATIO (第26行)
#   - ai/market_structure.py: StructureAnalyzerConfig.good_rr (第82行)
RR_GOOD_RATIO = 2.0

# 做空 R/R 门禁最低阈值（固定 0.6, 比做多宽松）
# 加密货币市场做空的 R/R 天然偏低（上涨趋势长期存在）
# 2026-11: 随 INVESTMENT_TYPE 机制移除 conservative=0.5 / moderate=0.6 /
# aggressive=0.4 三档 (同上, 实际运行恒为 moderate 档)。
# 引用方:
#   - core/decision_engine.py: _short_min_rr (做空 R/R 门禁)
SHORT_MIN_RR_THRESHOLD = 0.6
# ============================================================
# 实盘亏损根因修复阈值 (dream 2026-09-16-loss-root-cause)
# ============================================================
# 证据 (2026-09-09 ~ 09-13 实盘日志):
# - 5天6笔平仓, 胜率33%, 平均盈利+0.51% vs 平均亏损-0.80%
# - 所有亏损 = -0.80%: VolatilityRule 单位混淆 (0.60/0.35/0.20 与小数
#   atr_percent 比较永远不触发; atr<0.015 几乎恒触发, 固定 SL 0.8%+仓位1.2x)
# - 09-13 案例: AI HOLD(56%) 被 AdaptiveBuy 无条件翻转 BUY(42.6%),
#   规则把置信度门禁降到 40%, 低于抛硬币的置信度通过开仓


# 交易置信度绝对下限（默认 0.50 = 抛硬币）
# 低于此置信度的信号不允许开仓, 规则引擎只能收紧(更高)不能放松。
# 引用方:
#   - core/decision_engine.py: _confidence_gate (最终执行门禁)
#   - core/adaptive_bot.py: _apply_rule_threshold_to_market_data (规则阈值 clamp)
MIN_TRADE_CONFIDENCE_FLOOR = 0.50

# 规则引擎输出的 fusion_threshold 上限（默认 0.90）
# 防止规则把门禁提到无法交易。
# 引用方:
#   - core/adaptive_bot.py: _apply_rule_threshold_to_market_data
RULE_FUSION_THRESHOLD_MAX = 0.90

# 自适应买入条件翻转 HOLD→BUY 的最大 AI-HOLD 置信度（默认 0.55）
# AI 明确 HOLD (置信度 >= 0.55) 时, AdaptiveBuyCondition 不允许把信号翻转为
# BUY, 交由决策引擎的既有多重门禁裁决。仅当 AI-HOLD 模糊 (<0.55) 时才允许
# 技术规则翻转。SELL 信号永不翻转为 BUY。
# 引用方:
#   - ai/integrator.py: AdaptiveBuyCondition 处理段
ADAPTIVE_BUY_HOLD_FLIP_MAX_HOLD_CONFIDENCE = 0.55

# 自适应买入翻转守卫——高可信技术模式放宽上限（默认 0.60）
# 2026-11 日志回放: 11-21 底部 (RSI=16) AI-HOLD 置信度恰好落在 55-65% 的
# "犹豫带", 导致 oversold_rebound 抄底信号 360 次全被翻转守卫拦截, 错过
# 55.6k→60.7k 反弹。对高可信技术模式 (oversold_rebound/pullback_buy)
# 把翻转上限从 0.55 放宽到 0.60: AI 犹豫 (HOLD <0.60) 时让技术规则说话;
# 其余模式保持 0.55 不变 (零回归)。
# 引用方:
#   - ai/integrator.py: AdaptiveBuyCondition 处理段 (翻转守卫)
ADAPTIVE_BUY_STRONG_MODE_MAX_HOLD_CONFIDENCE = 0.60

# 极端超卖 RSI 上限（默认 10.0）——极端超卖翻转豁免阈值
# 2026-11-24 日志回放: 11-24 11:03 RSI(1h)=5.9, oversold_rebound 技术 BUY(53%)
# 被 AI hold(62%) 翻转守卫拦截, 8 分钟后抄底单即被扫损。RSI(1h) <= 10 属于
# 极端超卖区, 此时 AI 的中置信度 HOLD (55-70%) 多为"犹豫带噪声", 技术信号
# (已含 RSI<=20 + 24h 低点区 + 1h 动量守卫) 应允许翻转; 同时豁免 R/R < 1.0
# 的强制降级 (底部结构 R/R 常因"上方阻力远/下方支撑近"而偏低)。
# 仅对 mode=oversold_rebound 生效, 其余模式零回归。
# 引用方:
#   - ai/integrator.py: AdaptiveBuyCondition 翻转守卫 + R/R 过滤段
EXTREME_OVERSOLD_RSI_MAX = 10.0

# 2026-12-03 P1 修复 (12-01/12-02 机会审计: qwen38 置信度 50-65% 全部
# < 0.65 开仓门禁, 268/268 周期全 HOLD, 主信号通道实际失效): "犹豫带
# 放宽"翻转豁免。AI 提供商置信度标定系统性偏低时, 若技术买入条件以
# 高置信度 (≥ ADAPTIVE_BUY_RELIEF_MIN_BUY_CONFIDENCE) 通过, 且 AI HOLD
# 处于 [max_hold_conf, ADAPTIVE_BUY_RELIEF_MAX_HOLD_CONFIDENCE) 犹豫带
# (非强 HOLD), 允许技术翻转。翻转后的 BUY 仍受执行层门禁 / R/R 过滤 /
# 每日上限约束。
# **默认关闭** —— 需人工确认 (先用决策日志回放校准 AI 置信度或验证
# 放宽后信号质量), 确认后设置 ADAPTIVE_BUY_RELIEF_ENABLED=true。
# 引用方:
#   - ai/integrator.py: AdaptiveBuyCondition 翻转守卫
ADAPTIVE_BUY_RELIEF_ENABLED = (
    os.getenv("ADAPTIVE_BUY_RELIEF_ENABLED", "false").lower() == "true"
)
# 2026-12-04: 实盘 .env 已调为 0.70——12-01/02 回放证实 0.75 阈值下
# can_buy=True 最高置信度仅 73.33%, B1 犹豫带放宽两日 0 触发 (空转)。
# 代码默认保持 0.75 保守值, 生产由环境变量覆盖。
ADAPTIVE_BUY_RELIEF_MIN_BUY_CONFIDENCE = float(
    os.getenv("ADAPTIVE_BUY_RELIEF_MIN_BUY_CONFIDENCE", "0.75")
)
ADAPTIVE_BUY_RELIEF_MAX_HOLD_CONFIDENCE = float(
    os.getenv("ADAPTIVE_BUY_RELIEF_MAX_HOLD_CONFIDENCE", "0.65")
)

# 2026-12-21 19:33 亏损回放 (AQ-012A): 技术翻转趋势对齐门禁。
# 事故: 24h 跌幅 -3.24% 的下跌日, AI HOLD 58% 经 trend_confirmation
# 技术翻转 (置信度 73.33%, 3 条件通过 2 个、失败项恰为 trend_up) 翻为
# BUY; 市场结构侧已识别 "long 建议与 24h 趋势冲突" 并降级方向为 none /
# 仓位系数 0.00, 但翻转路径不参考结构方向, 以模式系数 1.00 全仓开多,
# -0.59% 亏损离场。技术翻转封顶 TECHNICAL_FLIP_CONFIDENCE_CAP=0.65 与
# 开仓门禁 min_confidence_open=0.65 相等, 贴线必过——仅靠置信度封顶
# 无法拦截此类逆势翻转, 故在翻转判定处直接设趋势对齐门禁。
# 设计参照 short_entry_max_daily_change (config/models.py) 逆势门禁:
# 默认值 + env 覆盖 + 可调阈值放宽; 区别在默认启用且语义为 "禁止"。
# 门禁语义 (引用方: ai/integrator.py 翻转段):
#   - ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED=false 整体关闭 (默认启用)
#   - 24h 涨跌 < -ADAPTIVE_FLIP_MAX_DAILY_DECLINE → 禁止翻转为 BUY
#     (change_percent 缺失/为 0 视为未知, 不启用该子门禁, 零回归)
#   - 市场结构方向为 short, 或因冲突降级为 none → 禁止翻转为 BUY
#   - 极端超卖豁免: RSI(1h) <= EXTREME_OVERSOLD_RSI_MAX 且
#     oversold_rebound 抄底通道仍允许翻转 (自带 1h 动量守卫/每日上限/
#     半仓兜底, 与翻转守卫的极端超卖豁免同口径)
# SHORT 侧对称性说明 (不在本门禁范围, 理由):
#   SHORT 翻转 (integrator 步骤 0.6) 自身要求 trend_direction==down +
#   强度≥0.25 + 短期跌幅/持续下跌 + RSI<55, 与 "24h 上涨" 场景互斥;
#   且 "24h 上涨逆势做空" 已有三层既有门禁: short_entry_max_daily_change
#   (bot.py 执行门禁, 默认 +1.5% 拦截)、decision_engine 同名门禁、市场
#   结构 24h/4h 一致性门槛 (≥+3.0% 时 short 建议降级 none → 不享受
#   R/R 放宽)。高潮做空独立通道要求 24h 高点区+超买, 与本门禁同向。
ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED = (
    os.getenv("ADAPTIVE_FLIP_TREND_ALIGNMENT_ENABLED", "true").lower() == "true"
)
# 允许的最大 24h 跌幅 (%): 24h 涨跌 < -该值 时禁止技术翻转为 BUY。
# 默认 0.0 = 任何 24h 负涨跌均禁止 (12-21 案例 -3.24% 被拦);
# 调大 (如 1.0) 可放宽为仅禁止跌幅深于 -1% 的翻转。
ADAPTIVE_FLIP_MAX_DAILY_DECLINE = float(
    os.getenv("ADAPTIVE_FLIP_MAX_DAILY_DECLINE", "0.0")
)

# AQ-015 B4⑫-d: 市场结构 24h/4h 一致性门槛与 AQ-012A 严格度对齐。
# 不对称现状 (W6b 登记 d): MarketStructureAnalyzer 内联 ±3.0% 门槛
# (long 建议需 24h > -3.0%, short 需 < +3.0%), 而 AQ-012A 翻转门禁
# 默认 0.0% (任何负 24h 涨跌即拦) —— 两套逆势口径严格度不同,
# 语义边界不一致 (例: 24h -2% 时结构 long 建议保留而翻转 BUY 被禁)。
# 对齐方向: 取更严格一侧 (与 AQ-012A 一致, 任务书指定): 默认 0.0 =
# long 建议遇任何负 24h 涨跌 / short 建议遇任何正 24h 涨跌即降级
# none (change_percent 缺失/为 0 视为未知, 门槛不启用, 零回归口径
# 与原 ±3.0 实现一致)。
# 引用方: ai/market_structure.py _generate_trading_advice (24h/4h 一致性门槛)
# 默认 0.0 与 ADAPTIVE_FLIP_MAX_DAILY_DECLINE (AQ-012A) 默认值同源对齐;
# env 可单独调整 (两套门禁各自可运维, 默认严格度一致)。
STRUCTURE_CONSISTENCY_MAX_CHANGE_PCT = float(
    os.getenv("STRUCTURE_CONSISTENCY_MAX_CHANGE_PCT", "0.0")
)

# AQ-015 B4④: AI 原生 BUY 趋势对齐门禁 (AQ-012A 的对称补全)。
# W6b 周期级实跑缺陷: 24h 单边下跌日 (结构 bearish 语境), standard
# 主通道 AI 原生 BUY 不经任何趋势/bearish 门禁直接开多; AQ-012A 只拦
# 技术翻转 (HOLD→BUY), 不拦 AI 原生 BUY。设计完全参照 AQ-012A:
# 同判据 (24h 涨跌 < -ADAPTIVE_FLIP_MAX_DAILY_DECLINE, 默认任何负值;
# 市场结构方向 short / 因冲突降级 none)、同极端超卖豁免口径、
# 默认启用 + env 可关。命中即降级 BUY→HOLD 并记录 adjustment。
# 与 R9 (decision_engine adaptive bearish/强下跌门禁) 的语义分工:
# 本门禁在 AI 信号层 (integrator, standard/adaptive 共用 AIClient 路径),
# R9 在 adaptive 决策层结构/趋势维度; 命中本门禁的信号已降为 HOLD,
# 不再进入 R9 的做多拦截分支, 无双重拦截语义混淆。
# 引用方: ai/integrator.py 步骤 1.2 (AI 原生 BUY 趋势对齐门禁)
STANDARD_NATIVE_BUY_TREND_GATE_ENABLED = (
    os.getenv("STANDARD_NATIVE_BUY_TREND_GATE_ENABLED", "true").lower() == "true"
)

# 技术翻转信号置信度上限（默认 0.65）
# 2026-11-24 13:43 回放: AI 原始 HOLD 55%, 技术翻转 BUY 后经
# high_price_buy_optimizer 固定 "+15% 严重超卖" 规则加成 → 61.8%,
# 越过放宽后的开仓门禁 → 60685 抄底, 25 分钟内 -0.42% 亏损离场
# (账户 -1.3%)。规则加成不应把"技术翻转"信号制造成高置信度:
# 翻转产生的 BUY/SHORT 最终置信度封顶, AI 原生信号不受限。
# 2026-12-21 死锁修复: 原值 0.60 < MIN_CONFIDENCE_OPEN 0.65, 技术翻转
# BUY 数学上永远无法过门禁 (12-14~12-21 回放: 46 个 BUY 全被拦,
# 32 个 gap 恰为 5pt, 含 12-17 底部 42.8k 反弹 +10.5% 整段错过)。
# 提至 0.65 与门禁对齐后, 11-24 的 61.8% 亏损案例仍被门禁拦截
# (61.8% < 0.65), 只放行技术流水线真实达到 ≥65% 的翻转信号。
# 引用方:
#   - ai/integrator.py: 最终结果段 (置信度封顶)
TECHNICAL_FLIP_CONFIDENCE_CAP = float(
    os.getenv("TECHNICAL_FLIP_CONFIDENCE_CAP", "0.65")
)

# BUY 信号折扣下限（累计乘数, 默认 0.70）
# 2026-11 日志回放: 11-21 23:47 技术 BUY 92% 被 R/R 勉强(-15%) +
# 与历史多数相反(-15%) 双重 0.85 叠加压到 66.5%, 低于 0.75 门禁——
# 双折扣同时生效时门禁数学性不可达 (需原始 >=103%)。修复: 技术翻转
# 产生的 BUY 信号, 流水线累计折扣不低于 0.70 乘数。
# 引用方:
#   - ai/integrator.py: 最终置信度计算 (BUY 折扣下限)
SIGNAL_DISCOUNT_FLOOR = 0.70

# 高波动禁止开仓的 ATR 上限（默认 0.55%, 即 atr_percent 小数 0.0055）
# 原值 0.55 与小数 atr_percent 比较 (55% ATR) 永不触发, 属死代码。
# 引用方:
#   - core/decision_engine.py: _make_buy_decision / _make_short_decision
MAX_TRADE_ATR_PERCENT = 0.0055

# AQ-015 B4⑫-a: ATR 开仓门禁的集成层开关 (W6b 模式不对称 a 的修复)。
# 不对称现状: adaptive 侧 decision_engine 在 atr_percent > MAX_TRADE_ATR_
# PERCENT 时禁开 (BUY/SHORT 全路径), standard 主通道 (bot._execute_signal)
# 只查置信度门禁不查 ATR。bot.py 不在本任务允许改动范围, 门禁落在集成层
# (ai/integrator.py 步骤 1.3, AIClient 共享路径) 对齐 adaptive 口径:
# atr_percent > MAX_TRADE_ATR_PERCENT 时 BUY/SHORT 降级 HOLD。
# 设计参照 AQ-012A 范式: 默认启用 + env 可关 (阈值本体复用固定常量
# MAX_TRADE_ATR_PERCENT, 与 adaptive 侧同源, 不另设可调阈值)。
# 引用方: ai/integrator.py 步骤 1.3 (ATR 开仓门禁)
STANDARD_OPEN_ATR_GATE_ENABLED = (
    os.getenv("STANDARD_OPEN_ATR_GATE_ENABLED", "true").lower() == "true"
)

# BUY 路径强下跌趋势门禁的最小趋势强度（默认 0.40）
# dream 2026-09-17-volatility-scenario-matrix / R9: _make_buy_decision 的
# bearish 拦截依赖 market_structure, 而 MarketStructureAnalyzer 基于 swing 点,
# 平滑单调下跌 (无 swing) 判 "数据不足" 回落 sideways, 导致 bearish 门禁
# 恰在最危险的平滑急跌场景失效 (场景矩阵 C5: 下跌趋势 0.4 + AI BUY 80%
# 直接开多)。修复: trend_direction=down 且 trend_strength >= 本阈值时禁止
# 开多; RSI < 30 超卖除外 (保留均值回归/超卖反弹路径)。
# 引用方:
#   - core/decision_engine.py: _make_buy_decision
BUY_DOWNTREND_BLOCK_TREND_STRENGTH = 0.40

# ============================================================
# AQ-017 A: 影子模式——确认趋势衰减语境反事实日志 (纯日志, 零交易影响)
# ============================================================

# AQ-017 A: 影子日志开关 (env SHADOW_TREND_DECAY_LOG, 默认启用)。
# 目标: 量化"确认趋势衰减语境下惩罚栈压掉了多少本可放行的信号",
# 为后续校准提供数据。开关只控制 [影子] 结构化日志行的产生与
# 惩罚项扣减值的采集, 不改变任何信号/置信度/市场数据写入。
# 引用方: ai/integrator.py process() 影子采集与日志段
SHADOW_TREND_DECAY_LOG = os.getenv("SHADOW_TREND_DECAY_LOG", "true").lower() == "true"

# AQ-017 A: candA 口径——"确认趋势衰减"语境的 24h 涨跌门槛 (%),
# 与 HTF bullish + trend_direction up 联合判定 (策略研究校准报告 candA)。
# 引用方: ai/integrator.py _emit_shadow_trend_decay_log
SHADOW_CAND_A_MIN_CHANGE_PCT = float(os.getenv("SHADOW_CAND_A_MIN_CHANGE_PCT", "2.0"))

# AQ-017 A: 影子日志 open/skip 预判使用的开仓置信度门禁。
# 默认 0.65 与 TradingConfig.min_confidence_open 默认值同源对齐
# (config/models.py), 仅用于影子行 action_if_released 预判,
# 不参与任何真实门禁。
# 引用方: ai/integrator.py _emit_shadow_trend_decay_log
SHADOW_OPEN_GATE_CONFIDENCE = float(os.getenv("SHADOW_OPEN_GATE_CONFIDENCE", "0.65"))

# ============================================================
# AQ-017 B: prompt 趋势阶段判别段落 (env 开关, 默认关闭)
# ============================================================

# AQ-017 B: 阶段判别段落开关 (env PROMPT_PHASE_AWARE_ENABLED, 默认关闭)。
# 开启后向模型提供距 24h 高点/日内峰值位置、回调深度、HTF 共振信息,
# 要求对"峰值后延伸段"信号主动低置信/HOLD, 对"主升段回调"允许高置信;
# 明确不含任何抬升置信度带/放宽标准的引导 (策略报告: 抬带=重新纳入
# 亏损样本)。关闭时 build_prompt 输出与现版逐字节一致。
# 引用方: ai/prompt_builder.py build()
PROMPT_PHASE_AWARE_ENABLED = (
    os.getenv("PROMPT_PHASE_AWARE_ENABLED", "false").lower() == "true"
)
