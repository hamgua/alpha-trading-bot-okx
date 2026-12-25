# Alpha Trading Bot OKX

基于模块化架构的OKX加密货币交易机器人，支持AI驱动的自动化交易策略，提供标准模式与ML自适应模式双引擎。

> 当前版本：**v3.120.319**（2026-12）

## 特性

### 🚀 核心架构
- **双运行模式** - `standard` 标准模式（TradingBot v1，生产默认）/ `adaptive` 自适应模式（AdaptiveTradingBot v2，含 ML 学习），通过 `BOT_MODE` 或 `--mode` 切换
- **精简重构** - v3.100 完成架构精简（~15,200行 → 核心精简），移除历史包袱模块，聚焦信号-决策-执行主链路
- **异步处理** - 所有网络请求异步执行，提升性能
- **阈值集中管理** - `config/thresholds.py` 作为唯一事实来源（Single Source of Truth），所有参数阈值集中定义
- **状态持久化** - 高水位、日限计数、止损棘轮、决策日志均持久化，进程重启不重置、不产生"重启即清零"漏洞

### 🤖 AI信号增强
- **多AI提供商支持** - 自建模型（qwen_self_built，qwen4-35b-a3b-fp8；deepseek_v41_flash，deepseek-v41-flash-unbound）、DeepSeek、Kimi、OpenAI、Qwen、Gemini、MiniMax
- **自建模型接入** - `qwen_self_built` 渠道走自建 ninfer 推理端点，默认替代 DeepSeek；provider ID 渠道化命名，旧名全链路别名兼容
- **双模型融合决策** - `deepseek_v41_flash` 与 `qwen_self_built` 同端点（test-models.xxfcloud.com）、共用 `QWEN_SELF_BUILT_API_KEY`，可组合 `AI_MODE=fusion` + `AI_FUSION_PROVIDERS=qwen_self_built,deepseek_v41_flash` 双模型独立置信度加权决策（默认配置不变，启用走 env）
- **AI信号融合** - consensus / consensus_boosted / weighted / majority / confidence 五种融合策略，支持按提供商加权
- **降级信号阻断** - AI 降级 reasoning 信号的 BUY 可被阻断为 HOLD（kill-switch 可关）
- **R/R 动态门禁** - 风险收益比感知：方向一致高 R/R 时放宽开仓置信度门禁（犹豫带），持仓浮亏时平仓门禁下移加速离场
- **Prompt 统一治理** - 矛盾口径清理、置信度带/R&R 参数化、LLM 决策理由可观测、prompt 与执行层 R/R 口径对齐
- **Jev 快车道（TypeSafe System One）** - 快速结构化决策（70-500ms），高置信且无风险旗标时直接采用、跳过 LLM；低置信/反转风险/超时/账户故障自动升级 LLM 路径，熔断器自动开关

### 📊 交易信号通道
- **主通道** - 技术评分 + AI 信号 + 置信度门禁（`MIN_CONFIDENCE_OPEN`）+ R/R 门禁，支持趋势对齐确认（trend_confirmation）
- **超卖抄底独立通道** - RSI 超卖 + 贴近 24h 低点触发，半仓、限频、动量守卫（1h 崩塌不接飞刀），弥补主流水线折扣叠加导致的底部漏单
- **高潮做空独立通道** - 24h 高点区 + 超买 + 做空 R/R 门禁独立开空，支持 HTF（4h）逆趋势禁空
- **趋势跟踪独立通道** - SMA10/20 1h 趋势 + 24h 涨跌幅门槛顺势开仓，止损=摆动点±0.5×ATR，10R 安全止盈，让利润奔跑；高波动（ATR 门槛）蒙特卡洛验证禁开
- **市场结构判断** - `market_structure.py` 提供结构方向对齐标注，逆势侧 R/R 仅参照
- **持续下跌检测 / 趋势反转检测** - 专用检测器捕捉下跌延续与反转拐点

### 🛡️ 完善风控体系
- **回撤停机总闸** - 权益相对持久化高水位回撤 ≥30% 禁止新开仓；支持手动恢复（`RISK_RESUME`）与条件式自动恢复（回撤回落到线内且停机满稳定期自动清闩，防 V 型反弹抖动）
- **单笔风险上限** - 止损触发预期亏损 ≤ 账户 10%，超限自动缩仓
- **决策日志（Decision Journal）** - 记录各层信号 + T+4h/24h 结果，支撑亏损归因与策略回放
- **执行层置信度门禁** - 开仓 0.65 / 平仓 0.70 双门禁；平仓门禁低于开仓（离场应比开仓容易），亏损态可下移
- **交易频率控制** - 每日开仓上限、平仓后冷却、同向信号连续周期确认、重启后首周期只同步不交易
- **追踪止损（让利润奔跑）** - 浮盈 ≥1R 移保本，≥2R 起 3×ATR(1h) 追踪，只收紧不放松；手续费感知（锁定净浮盈 ≥2×往返手续费后才收紧）
- **止盈 R/R 保护** - 止盈距离/止损距离下限（默认 ≥1.0）防止结构性亏损，ATR 外扩上限防止 TP 被拉过头无法兑现
- **趋势仓反手保护** - 新仓 N 分钟内反向 AI 信号需高置信 + 1h 技术趋势确认才允许平仓，防止趋势仓被 2-4 分钟内反手打掉
- **时钟偏移预检** - 启动时对时，偏移 >25s 拒绝启动，避免签名/成交异常

### ⚙️ 订单执行
- **OKX 原始接口辅助** - 绕开 ccxt unified API 隐式 `load_markets`，raw endpoint 集中执行器 + 线程池
- **postOnly 限价开仓** - 实盘开仓默认 postOnly，降低 taker 手续费
- **部分成交处理** - 开仓部分成交数量对齐、成交确认轮询、移动止损重试兜底
- **平仓安全序列** - 先撤保护单再下市价单、孤儿算法单清理、平仓失败止损重建
- **盈亏对账** - 成交盈亏对账持久化、账单兜底归因、机会审计（blocked opportunity）与 AI 健康监控

### 🧠 ML 自适应系统（adaptive 模式）
- **市场环境感知** - `market_regime.py` 实时检测 8 种市场状态
- **策略库与选择器** - 多策略库 + 动态策略选择 + 规则引擎
- **贝叶斯参数优化** - 基于 Optuna 的后台参数优化 + 配置热更新
- **ML 学习闭环** - 无交易也可学习：信号回测、自适应权重优化、A/B 测试框架、性能追踪、监控面板
- **机会审计器** - 记录被拦截/错过的机会，驱动参数迭代

### 📈 可观测性
- **运行时指标** - `utils/observability.py` 轻量指标（提供商请求成功率、fallback 调用等）
- **决策可解释** - LLM 决策理由、信号诊断链路（原始置信度 → 各层调整 → 最终置信度）全程日志
- **日志系统** - 按日轮转（保留 30 天），敏感信息脱敏输出
- **回放与模拟工具** - 趋势通道回放、波动率蒙特卡洛场景模拟、影子对比报告、决策日志报告

## 快速开始

### 环境要求

- Python 3.9+
- OKX 账户 API Key（建议先用模拟盘/测试模式验证）

### 安装

```bash
# 克隆项目
git clone https://github.com/alphatrading/alpha-trading-bot-okx.git
cd alpha-trading-bot-okx

# 创建虚拟环境
python -m venv venv
source venv/bin/activate  # Linux/Mac
# venv\Scripts\activate  # Windows

# 安装依赖
pip install -e .

# 安装开发依赖（测试/格式化/类型检查）
pip install -e ".[dev]"
```

### 配置

1. 复制环境变量文件：
```bash
cp .env.example .env
```

2. 编辑 `.env` 文件，填入你的API密钥：
```
OKX_API_KEY=your_api_key
OKX_SECRET=your_secret
OKX_PASSWORD=your_password
```

3. 按需配置 AI 提供商密钥（`DEEPSEEK_API_KEY` / `KIMI_API_KEY` / `QWEN_SELF_BUILT_API_KEY` 等），详见下方"配置说明"。

### 使用

#### 统一入口（推荐）

```bash
# 标准模式（TradingBot v1，生产默认）
python main.py
python main.py --mode standard

# 自适应模式（AdaptiveTradingBot v2，含 ML 学习）
python main.py --mode adaptive

# 通过环境变量切换
BOT_MODE=adaptive python main.py

# 实盘（谨慎使用！需同时满足实盘三条件）
TEST_MODE=false
REAL_TRADING_CONFIRMED=true
RUNTIME_ENVIRONMENT=prod
python main.py --mode standard
```

#### Docker 部署

```bash
docker compose up -d
```

镜像挂载 `.env`（只读）、`logs/` 与 `data_json/` 目录，日志按日轮转并限制大小。

#### 运维脚本

```bash
scripts/okx_readonly_check.py        # OKX 只读连通性检查
scripts/okx_sandbox_smoke.py         # OKX 模拟盘冒烟测试
scripts/analyze_logs.py              # 交易日志分析
scripts/decision_journal_report.py   # 决策日志报告
scripts/replay_trend_channel.py      # 趋势通道回放
scripts/jev_fast_lane_report.py      # Jev 快车道报告
scripts/shadow_comparison_report.py  # 影子模式对比报告
scripts/run_volatility_scenario_report.py  # 波动率蒙特卡洛场景模拟
```

## 项目结构

```
alpha_trading_bot/
├── __init__.py                    # 包导出（Config/TradingBot/main）
├── main.py                        # 模块入口
├── startup.py                     # 启动引导（实盘确认/环境校验）
├── core/                          # 核心交易模块（~11,700行）
│   ├── bot.py                     # TradingBot 标准模式主类（15分钟周期+随机偏移）
│   ├── adaptive_bot.py            # AdaptiveTradingBot 自适应模式主类 v2.0
│   ├── decision_engine.py         # 决策引擎（R/R 门禁/市场结构/仓位建议）
│   ├── trading_state_machine.py   # 交易状态机
│   ├── signal_processor.py        # 信号处理（翻转/置信度调整）
│   ├── position_manager.py        # 仓位管理
│   ├── position_recovery.py       # 持仓恢复（重启对账）
│   ├── position_close_audit.py    # 平仓审计（真实 PnL 归因）
│   ├── opportunity_audit.py       # 机会审计（拦截/错过机会记录）
│   ├── stop_loss_manager.py       # 止损管理（棘轮/追踪止损）
│   ├── adaptive_stop_loss.py      # 自适应止损
│   ├── take_profit_calculator.py  # 止盈计算（R 倍数/ATR 外扩）
│   ├── drawdown_guard.py          # 回撤停机总闸（高水位持久化+自动恢复）
│   ├── decision_journal.py        # 决策日志（T+4h/24h 结果追踪）
│   ├── trading_scheduler.py       # 交易调度（周期/偏移）
│   ├── cycle_timing.py            # 周期时序
│   ├── state_persistence.py       # 状态持久化
│   ├── param_applier.py           # 参数热应用
│   ├── strategy_weight_manager.py # 策略权重管理
│   ├── ml_optimization_task.py    # ML 优化后台任务
│   └── managers/                  # 管理器子模块
│       ├── risk_manager.py        # 风险管理
│       ├── parameter_manager.py   # 参数管理
│       ├── strategy_manager.py    # 策略管理
│       ├── market_regime_manager.py # 市场环境管理
│       └── learning_manager.py    # 学习管理
├── ai/                            # AI信号模块（~19,300行）
│   ├── client.py                  # AI 客户端（重试/超时/降级）
│   ├── providers.py               # AI 提供商注册与配置
│   ├── integrator.py              # AI 信号集成
│   ├── prompt_builder.py          # Prompt 构建（置信度带/R&R 参数化）
│   ├── prompt_optimizer.py        # Prompt 优化
│   ├── prompt_context.py          # Prompt 上下文
│   ├── response_parser.py         # AI 响应解析
│   ├── risk_reward_calculator.py  # R/R 计算（结构方向对齐标注）
│   ├── signal_optimizer.py        # 信号优化器
│   ├── high_price_buy_optimizer.py # 高位买入优化器
│   ├── adaptive_buy_condition.py  # 自适应买入条件
│   ├── dynamic_sell_condition.py  # 动态卖出条件
│   ├── btc_price_detector.py      # BTC 价格区间检测
│   ├── market_structure.py        # 市场结构判断
│   ├── sustained_decline_detector.py # 持续下跌检测
│   ├── trend_reversal_detector.py # 趋势反转检测
│   ├── backtest_validator.py      # 回测验证器
│   ├── config_manager.py          # AI 配置管理
│   ├── provider_utils.py          # 提供商工具
│   ├── fusion/                    # AI 融合策略
│   │   ├── base.py                # 融合基类
│   │   ├── consensus.py           # 共识融合
│   │   ├── consensus_boosted.py   # 增强共识融合（主用）
│   │   ├── weighted.py            # 加权融合
│   │   ├── majority.py            # 多数表决
│   │   └── confidence.py          # 置信度优先
│   ├── jev/                       # Jev 快车道（TypeSafe System One）
│   │   ├── fast_lane.py           # 熔断器 + 级联决策
│   │   ├── typesafe_client.py     # TypeSafe 客户端
│   │   ├── questions.py           # 结构化问题
│   │   └── config.py              # 快车道配置
│   ├── ml/                        # 机器学习模块
│   │   ├── trend_detector.py      # 趋势检测
│   │   ├── weight_optimizer.py    # 权重优化
│   │   ├── adaptive_weight_optimizer.py # 自适应权重优化
│   │   ├── adaptive_fusion.py     # 自适应融合
│   │   ├── signal_backtest.py     # 信号回测
│   │   ├── ml_data_manager.py     # ML 数据管理
│   │   ├── performance_tracker.py # 性能追踪
│   │   ├── ab_test_framework.py   # A/B 测试框架
│   │   ├── monitoring_dashboard.py # 监控面板
│   │   └── learning_integrator.py # 学习集成
│   ├── adaptive/                  # 自适应策略模块
│   │   ├── market_regime.py       # 8 种市场状态检测
│   │   ├── strategy_library.py    # 策略库
│   │   ├── strategy_selector.py   # 策略选择器
│   │   ├── rules_engine.py        # 规则引擎
│   │   ├── performance_tracker.py # 性能追踪
│   │   ├── parameter_manager.py   # 参数管理
│   │   └── risk_manager.py        # 自适应风控
│   └── optimizer/                 # 参数优化模块
│       ├── bayesian_optimizer.py  # 贝叶斯优化（Optuna）
│       ├── backtest_engine.py     # 回测引擎
│       └── config_updater.py      # 配置热更新
├── exchange/                      # 交易所交互（~2,400行）
│   ├── client.py                  # OKX 客户端（ccxt 封装）
│   ├── okx_raw.py                 # OKX 原始接口辅助（instId 转换等）
│   ├── raw_executor.py            # raw endpoint 集中执行器
│   ├── account_service.py         # 账户服务（余额/权益）
│   ├── instrument_service.py      # 合约信息（ctVal/精度）
│   ├── market_data.py             # 行情数据（K线/ticker）
│   ├── order_service.py           # 订单服务
│   └── models/                    # 数据模型
│       ├── orders.py              # 订单模型
│       └── instruments.py         # 合约模型
├── config/                        # 配置管理（~2,100行）
│   ├── models.py                  # 配置数据模型
│   └── thresholds.py              # 参数阈值集中配置（唯一事实来源）
└── utils/                         # 工具模块
    ├── technical/                 # 技术指标包
    │   ├── momentum.py            # 动量指标（RSI/MACD）
    │   ├── trend.py               # 趋势指标（ADX/SMA/趋势分析）
    │   └── volatility.py          # 波动率指标（ATR/布林带）
    ├── observability.py           # 运行时观测指标
    ├── formatters.py              # 格式化工具
    └── trend_replay.py            # 趋势回放工具
```

顶层目录：

```
├── main.py                        # 统一入口（standard/adaptive 双模式）
├── scripts/                       # 运维/分析/回放脚本
├── tests/unit/                    # 单元测试（115 个测试文件）
├── markdown/                      # 运维文档（安全轮换手册/架构说明等）
├── openspec/                      # 规格管理（spec-driven 变更）
├── docs/                          # 设计文档与调优决策记录
├── examples/                      # 使用示例
├── docker-compose.yml             # Docker 部署
└── .env.example                   # 环境变量模板（含详细注释）
```

## 项目规模

- **总代码行数**: 约 36,500 行 Python 代码（110 个模块文件）
- **核心模块**:
  - AI系统: 19,300+行（多提供商 + 融合 + Jev 快车道 + ML + 自适应 + 优化器）
  - 核心交易: 11,700行（双模式主类 + 决策引擎 + 风控 + 审计 + 持久化）
  - 交易所层: 2,400行（ccxt + OKX raw 双通道）
  - 配置: 2,100行（模型 + 阈值集中配置）
- **测试**: 115 个单元测试文件，约 1,300+ 个测试函数
- **代码质量**: mypy 严格类型检查 + black 格式化 + flake8；规格驱动开发（openspec）
- **设计原则**: 阈值单一事实来源、亏损证据驱动调参（每次参数调整均有日志回放/蒙特卡洛验证依据）、每次变更配套回滚开关

## 配置说明

完整配置项及注释见 [.env.example](.env.example)。以下按类别摘要。

### 🔑 交易所配置
- `OKX_API_KEY` / `OKX_SECRET` / `OKX_PASSWORD`: OKX API 凭证
- `OKX_SYMBOL`: 交易对符号（默认 `BTC/USDT:USDT`）
- `OKX_LEVERAGE`: 杠杆倍数（默认 10）

### ⏱️ 交易周期配置
- `CYCLE_MINUTES`: 交易周期（默认 15 分钟）
- `RANDOM_OFFSET_RANGE`: 随机时间偏移范围（默认 180 秒 = ±3 分钟，模拟人为交易行为）
- `ORDER_CONFIRM_TIMEOUT_SECONDS`: 市价单成交确认超时（默认 5 秒）
- `ORDER_CONFIRM_POLL_INTERVAL_SECONDS`: 成交状态轮询间隔（默认 0.25 秒）

### 🤖 AI 配置
- `AI_MODE`: AI 决策模式（single 单AI / fusion 多AI融合；2026-11 起建议 fusion，单 AI 保守易漏底）
- `AI_DEFAULT_PROVIDER`: 默认提供商（qwen_self_built / deepseek_v41_flash / deepseek / kimi / openai / qwen / gemini / minimax）
- `AI_FUSION_PROVIDERS`: 参与融合的提供商列表（逗号分隔；双模型示例 `qwen_self_built,deepseek_v41_flash`）
- `AI_FUSION_STRATEGY`: 融合策略（consensus / consensus_boosted / weighted / majority / confidence）
- `AI_FUSION_WEIGHTS`: 各提供商权重（格式 `provider:weight,...`，未列出默认 1.0）
- `AI_FUSION_THRESHOLD`: 融合阈值（0.0-1.0，默认 0.6）
- `AI_BLOCK_DEGRADED_BUY`: 降级 reasoning 信号 BUY 阻断为 HOLD（默认 true，kill-switch）
- 提供商密钥: `DEEPSEEK_API_KEY` / `KIMI_API_KEY` / `OPENAI_API_KEY` / `QWEN_API_KEY` / `GEMINI_API_KEY`（或 `GOOGLE_API_KEY`，优先级更高）/ `MINIMAX_API_KEY` / `QWEN_SELF_BUILT_API_KEY`（自建 ninfer 端点，旧名 `QWEN38_API_KEY` 兼容；`deepseek_v41_flash` 同端点复用此密钥）
- `AI_MAX_TOKENS_QWEN_SELF_BUILT`: 自建推理模型 max_tokens（默认 8000；`deepseek_v41_flash` 默认同为 8000，可用 `AI_MAX_TOKENS_DEEPSEEK_V41_FLASH` 覆盖）
- `AI_TIMEOUT_QWEN_SELF_BUILT_SECONDS`: 自建模型单次请求超时（默认 45 秒；`deepseek_v41_flash` 默认同为 45 秒，可用 `AI_TIMEOUT_DEEPSEEK_V41_FLASH_SECONDS` 覆盖）

#### Jev 快车道（TypeSafe System One）

AI 信号支持 Jev（TypeSafe "System One" 模型）快车道：Jev 先做快速结构化决策
（70–500ms，返回类型化值 + 概率分布 + 置信度），高置信且无风险旗标时直接采用、
跳过 LLM；低置信/反转风险旗标/超时/账户故障时自动升级现有 LLM 路径（并把
Jev 初读注入 LLM prompt 作为上下文）。熔断器在账户欠费/封停时自动关闭快车道
（全部流量回落纯 LLM），故障恢复后自动探测恢复。

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `AI_FAST_LANE` | `off` | `off`/`shadow`/`on` 三档 |
| `TYPESAFE_API_KEY` | - | TypeSafe API Key（`AI_FAST_LANE != off` 时必填） |
| `TYPESAFE_MODEL` | `jev-1.13.0` | 建议 pin 固定版本 |
| `JEV_TIMEOUT` | `5.0` | 快车道超时（秒） |
| `JEV_CONF_BUY` / `JEV_CONF_SELL` / `JEV_CONF_HOLD` | `0.75`/`0.75`/`0.50` | 采用置信阈值（非对称） |
| `JEV_RISK_NOUL_GATE` | `0.70` | 反转风险超此值强制升级 LLM |
| `JEV_CB_FAILURES` / `JEV_CB_COOLDOWN` / `JEV_CB_AUTH_COOLDOWN` | `3`/`600`/`21600` | 熔断参数 |

建议上线节奏：`off`（默认）→ `shadow`（观察 Jev 与 LLM 一致率与延迟，
决策仍走 LLM）→ `on`（真快车道）。随时 `AI_FAST_LANE=off` 一键回退。

#### Prompt 置信度门禁
- `PROMPT_HOLD_CONF_MIN` / `PROMPT_HOLD_CONF_MAX`: HOLD 置信度区间（默认 25-65）
- `PROMPT_HOLD_CONF_EXCEPTION_MAX`: 例外情形 HOLD 上限（默认 70）
- `PROMPT_DIR_CONF_MIN` / `PROMPT_DIR_CONF_MAX`: BUY/SHORT 置信度区间（默认 50-90）
- `PROMPT_RR_GATE_MIN`: prompt R/R 引导门禁（默认 1.5；执行层硬门槛 `LONG_MIN_RR=1.0`）

### 🎯 止盈止损配置
- `STOP_LOSS_PERCENT`: 亏损时止损比例（默认 0.5%）
- `STOP_LOSS_PROFIT_PERCENT`: 盈利时止损比例（默认 0.2%）
- `TAKE_PROFIT_PERCENT`: 止盈比例（默认 6%）
- `TAKE_PROFIT_RR_MULTIPLE`: 止盈单 R 倍数（默认 2.0，0=不挂止盈单）
- `TAKE_PROFIT_MIN_RR_RATIO`: 止盈/止损距离下限（默认 1.0，防结构性亏损）
- `TAKE_PROFIT_MAX_ATR_MULTIPLIER`: 止盈 ATR 外扩上限（默认 4.0，防 TP 拉过头）
- `TAKE_PROFIT_MIN_NOTIONAL`: 挂止盈单最小名义金额
- `MIN_PROFIT_TO_TIGHTEN_STOP_PERCENT`: 浮盈达此比例后收紧止损
- `MIN_NET_PROFIT_TO_CLOSE_PERCENT`: 追踪止损最小净浮盈门槛（0=不启用）
- `STOP_LOSS_TOLERANCE_PERCENT`: 止损价容错比例
- `TAKER_FEE_RATE`: 单边 taker 手续费率（默认 0.0005，追踪止损手续费感知）
- `ALLOW_SHORT_SELLING`: 是否允许做空（默认 true）
- `SHORT_ENTRY_MAX_DAILY_CHANGE`: 逆势做空门禁（24h 涨幅超此值禁新开空，0=关闭）

### 🛡️ 风控与决策配置
- `DECISION_JOURNAL`: 决策日志开关（默认开启）
- `RISK_DRAWDOWN_HALT`: 回撤停机阈值（默认 0.30 = 30%）
- `DRAWDOWN_AUTO_RESUME`: 回撤总闸条件式自动恢复（默认开启）
- `DRAWDOWN_AUTO_RESUME_MAX_DD`: 自动解锁回撤回落线（默认 0.10）
- `DRAWDOWN_AUTO_RESUME_MIN_HOURS`: 停机稳定期（默认 72 小时）
- `RISK_RESUME`: 手动恢复停机（true + 重启清除停机状态；停机期间必须保持 false）
- `RISK_PER_TRADE_MAX`: 单笔风险上限（默认 0.10 = 账户 10%）
- `MIN_CONFIDENCE_OPEN` / `MIN_CONFIDENCE_CLOSE`: 开仓/平仓执行层置信度门禁（默认 0.65 / 0.70）
- `SIGNAL_CONFIRM_CYCLES`: 同向信号连续周期确认数（1=关闭；2=连续 2 周期同向才执行）
- `STARTUP_SYNC_ONLY`: 重启后首个周期只同步不交易（默认 true）
- `DAILY_OPEN_LIMIT`: 每日最多新开仓笔数（默认 6，0=关闭）
- `POST_CLOSE_COOLDOWN_MINUTES`: 平仓后冷却分钟数（默认 15）
- `TREND_CLOSE_PROTECTION_MINUTES`: 趋势仓反手保护窗口（默认 60 分钟）
- `TREND_CLOSE_MIN_CONFIDENCE`: 趋势仓反手平仓最低置信度（默认 0.75）
- `GATE_RELIEF_RR_MIN` / `GATE_RELIEF_AMOUNT` / `GATE_RELIEF_FLOOR`: R/R 感知开仓门禁放宽（高 R/R 时 0.65→0.55，下限 0.50）
- `CLOSE_RELIEF_AMOUNT` / `CLOSE_RELIEF_FLOOR`: 持仓浮亏时平仓门禁下移（0.60→0.50，下限 0.40）

### 📉 超卖抄底通道
- `OVERSOLD_BUY_ENABLED`: 通道开关（默认开启）
- `OVERSOLD_BUY_RSI_MAX`: 触发 RSI 上限（默认 25）
- `OVERSOLD_BUY_NEAR_LOW_PCT`: 贴近 24h 低点判定（默认 0.02）
- `OVERSOLD_BUY_MIN_1H_CHANGE`: 1h 动量守卫（≤此值跳过，不接飞刀）
- `OVERSOLD_BUY_POSITION_FACTOR`: 抄底仓位系数（默认 0.5 半仓）
- `OVERSOLD_BUY_DAILY_LIMIT`: 每日最多触发次数（默认 2）

### 🐻 高潮做空通道
- `CLIMAX_SHORT_ENABLED`: 通道开关（默认开启）
- `CLIMAX_SHORT_RR_MIN`: 做空 R/R 下限（默认 2.5）
- `CLIMAX_SHORT_RSI_MIN`: 1h RSI 超买门槛（默认 65）
- `CLIMAX_SHORT_NEAR_HIGH_PCT`: 高潮区判定（默认 0.02）
- `CLIMAX_SHORT_REQUIRE_HTF`: 4h 上涨禁止开空（默认 true，数据不足 fail-open）
- `CLIMAX_SHORT_POSITION_FACTOR` / `CLIMAX_SHORT_DAILY_LIMIT` / `CLIMAX_SHORT_MIN_STOP_PCT`: 仓位/限频/最小止损

### 📈 趋势跟踪通道
- `TREND_FOLLOW_ENABLED`: 主开关（false 一键回滚）
- `TREND_FOLLOW_CHANGE_PCT`: 24h 涨跌幅门槛（默认 2.0%）
- `TREND_FOLLOW_SHORT_RSI_FLOOR` / `TREND_FOLLOW_LONG_RSI_CEIL`: RSI 禁追区间（默认 30 / 70）
- `TREND_FOLLOW_EXTREME_DISTANCE_PCT`: 区间端点禁追（默认 0.5%，突破极值放行）
- `TREND_FOLLOW_REQUIRE_HTF_ALIGNMENT`: 4h HTF 对齐要求（默认 true，数据不足 fail-open）
- `TREND_FOLLOW_STOP_ATR_BUFFER` / `TREND_FOLLOW_MAX_STOP_PCT`: 止损 = 摆动点 ±0.5×ATR，上限 2.5%
- `TREND_FOLLOW_MAX_ATR_PERCENT`: 高波动禁开（ATR(1h)% > 0.55% 跳过，蒙特卡洛验证依据）
- `TREND_FOLLOW_SAFETY_TP_R`: 10R 安全止盈（正常由追踪止损离场）
- `TREND_FOLLOW_DAILY_LIMIT` / `TREND_FOLLOW_POSITION_FACTOR`: 每方向每日 2 次 / 半仓

### 🎯 追踪止盈（让利润奔跑）
- `TRAILING_STOP_ENABLED`: 主开关（false 一键回滚）
- `TRAILING_BREAKEVEN_AT_R`: 浮盈 1R 移保本（默认 1.0）
- `TRAILING_ACTIVATE_AT_R`: 浮盈 2R 启动 ATR 追踪（默认 2.0）
- `TRAILING_ATR_MULT`: 追踪距离 3.0×ATR(1h)（默认 3.0）

### ⚙️ 执行配置
- `USE_POST_ONLY_ENTRY`: 实盘开仓 postOnly 限价单（默认 true）
- `ENTRY_SPREAD_PCT`: 开仓限价点差容忍（默认 0.1%）

### 🖥️ 运行模式配置
- `TEST_MODE`: 测试模式（true=真实行情+策略逻辑但不真实下单）
- `REAL_TRADING_CONFIRMED`: 实盘二次确认（实盘时必须 true）
- `RUNTIME_ENVIRONMENT`: 运行环境（dev/test/staging/prod，实盘仅允许 prod/production）
- `BOT_MODE`: 运行模式（standard=标准模式 / adaptive=ML 自适应模式）
- `TRADING_STATE_DIR`: 交易状态目录（可选，默认自动隔离）

### 📝 系统配置
- `LOG_LEVEL`: 日志级别（DEBUG/INFO/WARNING/ERROR，默认 INFO）

### 密钥轮换与泄漏处置

- 轮换流程文档：`markdown/SECURITY_KEY_ROTATION_RUNBOOK.md`
- 关键要求：
  - 发现泄漏后立即吊销旧 key 并切换新 key
  - 必要时通过 `AI_MODE` / `AI_DEFAULT_PROVIDER` / `AI_FUSION_PROVIDERS` 快速回滚
  - 轮换记录必须包含时间线与影响范围

## 开发

### 运行测试
```bash
pip install -e ".[dev]"
pytest

# 运行单个测试文件
pytest tests/unit/test_20261221_trend_flip_guard.py

# 带覆盖率
pytest --cov=alpha_trading_bot --cov-report=term-missing
```

### 代码格式化
```bash
black alpha_trading_bot/
isort alpha_trading_bot/ --profile black
```

### 类型检查
```bash
mypy alpha_trading_bot/
```

### 规格驱动开发
项目使用 `openspec/` 管理变更规格（`openspec/specs/` 为当前规格，`openspec/changes/archive/` 为历史变更），重大功能与修复均先有设计文档（`docs/`）再实施。

## 注意事项

⚠️ **风险提示**：
- 加密货币交易存在高风险，可能导致资金损失
- 首次使用请务必在测试模式下运行（`TEST_MODE=true`），并配合 `scripts/okx_sandbox_smoke.py` 做模拟盘验证
- 建议先进行充分的回测和模拟交易
- 合理设置风险控制参数（回撤总闸、单笔风险上限、置信度门禁）
- 每个独立通道（抄底/做空/趋势）都有独立开关和限频，建议逐个灰度开启
- 不要投入超过承受能力的资金

## 贡献

欢迎提交Issue和Pull Request！

## 许可证

MIT License - 详见 [LICENSE](LICENSE) 文件

## 更新日志

### v3.120.x（当前系列，2026-02 ~ 2026-12）
- 🤖 **自建模型接入与渠道化** - 接入自建 Qwen（qwen38 → `qwen_self_built`，模型升级 qwen4-35b-a3b-fp8），默认替代 DeepSeek；provider ID 渠道化命名，旧名全链路别名兼容；API 重试策略修复（超时/503 不再"尝试1次"放弃）
- ⚡ **Jev 快车道接入**（v3.120.283）- TypeSafe System One 快速决策 + LLM 兜底，三档灰度（off/shadow/on），熔断器自动开关
- 🛡️ **风控升级**（v3.120.284）- 决策日志 + 30% 回撤停机总闸（高水位持久化）+ 单笔风险反查，支持双向交易
- 📉🐻📈 **独立交易通道**（v3.120.293/295/297）- 超卖抄底通道（修复折扣堆叠导致的底部漏单）、高潮做空通道（R/R 门禁 + HTF 双口径）、趋势跟踪通道（顺势入场 + 追踪止盈：1R 保本 / 2R 起 3×ATR 只收紧），均有回放验证与一键回滚开关
- 🎯 **R/R 动态门禁**（v3.120.294/296）- 彻底移除 INVESTMENT_TYPE 投资类型机制，改为固定 R/R 门禁 + R/R 感知犹豫带放宽 + 亏损态平仓门禁下移
- 🔧 **执行安全系列修复**（v3.120.298~315）- 开仓部分成交数量对齐、平仓先撤保护单、孤儿算法单清理、止损棘轮防重锚、成交盈亏对账与回撤误判兜底、50015 归因（账单兜底）、启动对时预检（时钟偏移 >25s 拒启）
- 🧪 **高波动禁开门禁**（v3.120.305）- 蒙特卡洛模拟驱动：ATR > 0.55% 跳过趋势通道（高波动场景扫损率 72%/65%）
- 📝 **Prompt 统一治理与可观测**（v3.120.308/317/318/319）- 矛盾口径清理、置信度带/R&R 参数化、LLM 决策理由日志、R/R 结构方向对齐标注、无趋势环境翻转门槛
- 🔄 **回撤总闸条件式自动恢复**（v3.120.316）- 回撤回落 ≤10% 且停机 ≥72h 自动清闩；技术翻转置信度封顶 0.60→0.65 解除门禁死锁（无人值守）
- 📊 **交易频率调优**（v3.120.300/301/303）- 日志归因驱动：每日开仓上限放开、犹豫带放宽、超卖抄底放宽、B1 阈值实盘校准

### v3.110.x（2026-02，自适应系统 v2.0）
- 🧠 **AI驱动自适应交易系统 v2.0** - 市场环境感知（8 种状态）、策略库 + 动态选择、硬止损 + 熔断保护、自适应参数调整、贝叶斯优化、配置热更新
- 📊 **ML 自动学习闭环** - 无交易也可学习：信号回测、自适应权重优化、A/B 测试框架、性能追踪、监控面板
- 🔧 **Kimi API 稳定性增强** - 指数退避重试机制（MAX_RETRIES=3）
- 📈 **融合策略优化** - consensus_boosted 阈值/计算多轮调优，提升 BUY 信号触发率；AdaptiveBuyCondition / 高位买入优化器 / BTC 价格检测模块集成

### v3.100.x（2026-02，精简重构）
- 🏗️ **重构为精简版交易机器人** - 98% 代码精简（~15,200 行 → 核心精简），移除 AlphaPulse 等复杂模块，保留核心交易链路；移除 strategies/、data/、api/、cli/、alphapulse/ 等历史模块
- 📝 **Prompt 体系重构** - 动态置信度计算规则、单行输出约束、内心推理不外泄
- 🐛 **融合系统修复** - FusionResult 返回类型、consensus_boosted 归一化、日志信号值/阈值展示
- 📁 **日志文件输出** - logs/ 目录 + 按日轮转

### v3.41.x ~ v3.42.x（历史，2026-01，AlphaPulse 时代）
- 📡 AlphaPulse 实时监控模块（监控为主/独立运行双模式、AI 验证融合、超卖反弹检测、K 线持久化与增量更新、24h/7d 价格位置）——该模块已在 v3.100 精简重构中移除，历史详见 git log 与 `markdown/ALPHAPULSE_ARCHITECTURE.md`

### v3.4.0 ~ v3.31.x（历史）
- 🏗️ 模块化架构建立、多 AI 提供商集成与信号融合、技术指标完善、三级别投资策略（后于 v3.120.294 移除）、止盈止损系统重构、追踪止损、价格位置因子缩放、低价格位置策略等

### v3.0.0 ~ v3.3.x（历史）
- 基础交易功能、基础交易策略和风控体系、单 AI 信号支持

---

**免责声明**：本项目仅供学习和研究使用，不构成投资建议。使用本软件进行交易产生的任何损失，作者和贡献者不承担任何责任。请理性投资，注意风险。