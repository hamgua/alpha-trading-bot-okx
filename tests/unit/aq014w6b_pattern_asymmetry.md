# AQ-014 W6b 期望表"待人工确认的模式不对称"记录 (仅记录不修)

> 状态: **AQ-015 修复批次已处置**。a/c/d 三项已按授权修复并把对应
> xfail 翻绿为正式断言（提交号见各提交信息，均带 AQ-015 项号）：
> a → AQ-015 B4⑫-a（集成层 ATR 开仓门禁）、c → AQ-015 B5⑫（结构
> SHORT 补 24h 逆势门禁）、d → AQ-015 B4⑫-d（结构一致性门槛对齐
> AQ-012A，取更严格一侧 0.0）。b 已获总控授权（对
> bot._effective_open_confidence_gate 返回前钳制到
> MIN_TRADE_CONFIDENCE_FLOOR=0.50，保留 min_confidence_open=0 关闭
> 语义，单独提交翻绿），待 bot.py 串行写入窗口（交易工程 B2/B3 完成
> 后由总控通知开工），测试暂保留 xfail 登记。
> 以下各项"现状"描述保留为历史记录（基线 main 0698e9c）。

基线: main 0698e9c (v4.1.0)。

## a. standard 主通道无 ATR 开仓门禁

- adaptive 侧: `decision_engine._make_buy_decision/_make_short_decision`
  在 `atr_percent > MAX_TRADE_ATR_PERCENT (0.55%)` 时 skip
  （"高波动市场禁止开仓/禁止做空"）。
- standard 侧: `bot._execute_signal` 主路径（BUY/SHORT 开仓分支）只查
  置信度门禁 / 每日上限 / 回撤总闸，**不查 ATR**。
- 影响: 高波动行情下 AI 原生 BUY/SHORT 仍可经 standard 主通道开仓
  （独立通道的趋势跟踪侧已有对齐门禁，主通道没有）。
- 待确认: standard 主通道是否应对齐 0.55% ATR 禁开口径。

## b. standard 无 0.50 绝对下限

- adaptive 侧: `decision_engine._confidence_gate` 将规则门禁强制抬到
  `MIN_TRADE_CONFIDENCE_FLOOR = 0.50`（规则只能收紧不能放松）。
- standard 侧: `bot._effective_open_confidence_gate` 直接读
  `min_confidence_open`（env 可下调到任意值，含 < 0.50），无绝对下限。
- 影响: 若运维将 `MIN_CONFIDENCE_OPEN` 配到 0.50 以下，standard 主通道
  将失去"抛硬币下限"保护。
- 待确认: standard 侧是否引入同源 0.50 下限（或明确 standard 依赖配置
  治理而非代码下限）。

## c. adaptive 结构 SHORT / bearish SHORT 缺 24h 逆势门禁

- `decision_engine._short_entry_trend_block`（24h 涨幅 > 1.5% 禁新开空）
  只被常规 SHORT 决策与 missed-opportunity 路径调用。
- 结构覆盖路径（`market_structure_short` / `bearish_structure_short` /
  `market_structure_long` 对称分支）不查该门禁。
- 缓解因素: 市场结构分析器自身有 24h/4h 一致性门槛（±3.0%，见 d），
  24h +4% 时 short 建议本应被降级为 none——但该门槛严格度与逆势门禁
  不同（3.0% vs 1.5%），存在 1.5%~3.0% 的放行窗口。
- 待确认: 结构覆盖路径是否补挂 `_short_entry_trend_block`。

## d. 结构一致性 ±3.0% 与 AQ-012A 严格度不同

- `MarketStructureAnalyzer._generate_trading_advice`（market_structure.py
  L591-592）: long 建议需 24h > -3.0%，short 建议需 24h < +3.0%。
- AQ-012A 翻转门禁（integrator，`ADAPTIVE_FLIP_MAX_DAILY_DECLINE`）:
  默认 0.0%，即 24h 任何负涨跌都禁止 HOLD→BUY 技术翻转。
- 影响: 同为"逆势拦截"，结构侧容忍 ±3.0%，翻转侧零容忍；两套口径
  各自演进，语义边界不一致（例如 24h -2% 时结构 long 建议保留，而
  翻转 BUY 被禁）。
- 待确认: 是否统一严格度，或在文档中固化"两套口径属有意分层"。

## 关联测试

- `tests/unit/test_aq014w6b_pattern_asymmetry.py`（4 项 xfail + 1 项
  现状锚定）
- 周期级/组件级正反向断言见 `tests/harness_scenarios/` 与
  `tests/unit/test_aq014w6b_adaptive_m4_m5.py`。