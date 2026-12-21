# 回撤总闸自动恢复 + 技术翻转门禁死锁修复 设计（2026-12-21）

## 意图与背景

2026-12-14 ~ 12-21 日志归因：8 天 1072 周期零交易，三层拦截串联：

1. **回撤停机闩**（`core/drawdown_guard.py`）：12-07 权益回撤 ≥30% 上闩，
   持久化于 `data/trading_state/drawdown_baseline.json`，仅能 `RISK_RESUME=1`
   人工解锁。当前回撤已回落至 5.0%，锁持续 14 天，拦截 264 次独立通道开仓。
2. **门禁死锁**：`TECHNICAL_FLIP_CONFIDENCE_CAP=0.60`（thresholds.py）
   < `MIN_CONFIDENCE_OPEN=0.65`，技术翻转 BUY 数学上永远无法过门禁
   （7 天 46 个 BUY 全被拦，32 个 gap 恰为 5pt）。
3. AI 单 provider 恒 HOLD（本次不改，另行处理）。

用户目标：**无人值守自动运行**，不需要人工干预解锁。

## 目标 / 非目标

- 目标 A：停机后满足条件自动解锁，回撤再次 ≥30% 时自动重新上闩。
- 目标 B：解除 0.60 封顶 vs 0.65 门禁的死锁，使技术得分真实 ≥65% 的
  翻转 BUY 可成交。
- 非目标：不改 AI provider / prompt / 融合模式；不改门禁数值本身（0.65）；
  不改高水位持久化语义；不做分级仓位恢复（后续有需要再加）。

## 方案（用户已确认：方案 1 条件式自动解锁 + 回落线 10%）

考虑过的替代方案：
- 纯时间解锁（停满 N 天自动恢复）：与回撤状况无关，可能在下跌途中放行，弃。
- 分级恢复（解锁后半仓运行 N 天）：需穿透三个开仓通道，改动面大，弃。

### A. DrawdownGuard 自动恢复

`check(equity)` 中，处于停机状态且同时满足：

- `drawdown <= auto_resume_max_drawdown`（默认 0.10），且
- `now - halted_since >= auto_resume_min_hours`（默认 72h，防抖动：
  跌 30% → 短暂反弹即重开）

→ 自动清除停机闩并落盘，记 WARNING。高水位保留；解锁后若回撤再 ≥30%
照常重新上闩（断路器语义不变）。

- 构造参数：`auto_resume: bool`、`auto_resume_max_drawdown: float`、
  `auto_resume_min_hours: float`；`DrawdownStatus` 增加 `auto_resumed: bool`。
- 配置：`TradingConfig.risk_drawdown_auto_resume/_max_dd/_min_hours`，
  env `DRAWDOWN_AUTO_RESUME`（默认 true）/ `DRAWDOWN_AUTO_RESUME_MAX_DD`（0.10）
  / `DRAWDOWN_AUTO_RESUME_MIN_HOURS`（72）。
- 手动 `RISK_RESUME=1` 路径保留不变。
- 更新模块 docstring 与"恢复需 RISK_RESUME=1 + 重启"相关日志文案。

### B. 技术翻转封顶 0.60 → 0.65

`TECHNICAL_FLIP_CONFIDENCE_CAP` 改为 `float(os.getenv(..., "0.65"))`，
与 `MIN_CONFIDENCE_OPEN=0.65` 对齐（`<` 判定，0.65 恰好放行）。

安全性说明：11-24 亏损回放案例（翻转 61.8% 过放宽门禁亏损）在新配置下
**仍被拦截**（61.8% < 0.65 门禁）；本修改只放行技术流水线真实达到 ≥65%
的翻转信号，规则加成制造的中低置信度信号依旧过不了门禁。

受影响的既有测试（按新语义更新断言）：
- `tests/unit/test_bottom_capture_fixes.py`：封顶断言 0.60 → 0.65。
- `tests/unit/test_20261124_exit_fixes.py::test_flip_with_rule_bonus_capped`：
  61.8% 用例改为 ≥0.65 的输入验证封顶生效；61.8% 断言"不再封顶、由门禁拦截"。

## 风险

- 策略若仍失效，自动解锁后可能再亏至 30% 重新停机；每次触发间隔拉长，
  且 72h 稳定期 + 10% 回落线已大幅收窄该窗口。用户已接受此代价。
- 翻转 BUY 放行区间 0.60~0.65 属历史摩擦区，上线后关注每日开仓计数
  （DAILY_OPEN_LIMIT=6 仍生效）与 [机会审计] 日志。

## 验证

- `pytest tests/unit/test_drawdown_guard.py`（含新增自动恢复用例）
- `pytest tests/unit/test_bottom_capture_fixes.py tests/unit/test_20261124_exit_fixes.py`
- 全量 `pytest tests/unit` + `mypy` 相关文件。