# AQ-015 B3 orderside 设计说明 (交合流批次)

批次: AQ-015 B3 (事项 18, P0+P1 ② hedge posSide / reduce-only / 部分成交对账)。
分支: hamgua/aq015b3-orderside, 基线 main 5e34309。

本批提交:

- `86a67fa` fix(exchange): ②a OrderService hedge posSide 意图/方向对齐
  (平仓/只减缺 posSide 按方向推导, 腿-方向矛盾显式拒单, 开仓缺腿
  fail-closed, posMode 检测失败 critical 审计 + uncertain 标记)
- `4c982e3` fix(core): ②a/②b bot.py 下单调用点贯通 (开仓带
  position_side, 标准/保护性平仓带 CLOSE intent + 被平仓腿) +
  FakeExchange private_get_account_config 端点 (总控批准越界/附加保真)
- `32c0814` test: O9/O10 strict xfail 翻绿移除 (断言保留 + 提交号注记)
- 本文档 (docs)

裁决依据: 总控 2026-12-24 批复 —— O9/O10 批准越界改 bot.py 调用点
(不触 B2 已改区域); O2 不修保持登记; O6 维持不修; posMode 维持
fallback+审计 (严格 fail-closed 属行为变更待风审); 结构发现单列报总控。

---

## 0. 结构发现 (单列一节; 请一并报总控与质量验收, W8 收口需知)

**W2 O 系测试 TradingBot 直挂 FakeExchange, 绕过 OrderService ——
② 的 order_service 层修复对登记断言不可达。**

test_aq014_w2_orders.py (及整个 AQ-014 W2 O 系) 跑在 W1 harness 上:
ScenarioRunner 把真实 TradingBot 的 `_exchange` 直接设为 FakeExchange,
下单路径完全不经过 ExchangeClient/OrderService。O9/O10 断言读取的字段
(create_order 写日志中的 position_side/intent) 来自 bot.py 调用点的
实参; O2 断言 (周期末交易所侧真实持仓) 只有 bot.py 的下单/撤单能改变。

后果: order_service.py 内的 posSide 推导/reduceOnly 归一/检测失败审计
等修复, 无论多正确, W2 登记断言都感知不到 —— 本批翻绿只能靠 bot.py
调用点传参 (总控已批准越界), OrderService 层加固 (86a67fa) 与调用点
贯通 (4c982e3) 双轨并行, 各管一层。

对 W8 收口的含义: 在 harness 接入真实 OrderService (FakeExchange 下沉
为 OrderService 的 ccxt 替身) 或补齐 OrderService 独立单测之前, W2 的
xfail/pass 状态不代表 OrderService 层行为。目前 OrderService 层的既有
覆盖: test_stop_loss_posside_fix.py (posSide 解析/检测)、
test_zero_behavior_golden.py (hedge/net 下单参数 golden)、
test_exchange_raw_endpoints.py (raw 端点参数)。

---

## 1. O2 幻影仓 (保持登记, 不修)

### 1.1 现状实际行为 (--runxfail 记录)

场景: postOnly 开仓 (请求 1.73 张) + FailureInjector 对 get_order_status
每周期注入谎言 (恒报部分成交 0.015 张, 状态 OPEN, 均价 60000)。

实测 (--runxfail, 基线 5e34309 + 本批提交):

- bot 信任注入回报: 日志 "postOnly 限价单部分成交 0.0150/1.7300 张,
  撤剩余" → 撤交易所侧剩余 (该订单终态 canceled、零成交);
- 0.015 经 lotSz 归一为 0.01 → "持仓更新 开仓成功: long 0.01 @60000"
  → 建本地仓 + 保护单;
- 交易所侧: 无持仓 (position_snapshot side=None);
- 断言 `snap["side"] == "long"` 失败 (实际 None): 本地幻影仓 0.01 vs
  交易所侧平。

修复落点: bot.py `_open_position_impl` postOnly 部分成交分支
(约 2630-2700 行) + position_manager 结算准入 —— bot.py 结算段与 B2
接缝 (faa79a9/2a26582) 冲突风险高, 属需独立风审的行为变更, 总控裁决
本批不修。

### 1.2 两种候选语义与各自对断言的影响

**(a) 兜底重下**: 部分成交无法确认 (状态回报与交易所净持仓/账单对不上)
时, 市价补单或重下原单使交易所侧实际建仓。

- 对断言: 交易所侧最终真实持仓 → `snap["side"] == "long"` 按字面通过。
- 代价: postOnly 防滑点动机被破坏 (市价兜底吃滑点); 若"部分成交"回报
  实为撤单谎言, 重下会放大敞口; 与 AQ-009#3 "碎量保留待核, 不补最小"
  精神冲突; 需独立风审。

**(b) 对账清仓 (fail-closed)**: 部分成交后按交易所净持仓/逐笔账单对账,
实际成交为零 → 不建本地仓 (或清除), 不重下, 留审计。

- 对断言: 交易所侧保持平 → `snap["side"] == "long"` 按字面失败 →
  断言需重登记 (改为"本地不得残留幻影仓且两侧一致", 例如断言
  `not local_has_position` 且 `snap["side"] is None`)。登记断言的
  重登记需总控批准。

### 1.3 建议

建议 **(b) 对账清仓 + 断言重登记**: 与 AQ-009#3 原文 "碎量保留待核,
不补最小; 部分/失败保留批次、原入场和余量保护" 及 "宁可不撤不平, 不可
错单" 的 fail-closed 方向一致; (a) 虽满足断言字面, 但引入滑点/错单
风险, 须先过风审。若总控倾向保留断言字面 (即选 (a)), 修复必须作为
独立风审项排期, 不与合流批次捆绑。

---

## 2. O6 无证据盲结算 (维持不修, 合流批次处理)

缺口 (--runxfail 记录): 逐笔账单证据不可得 (get_trade_bills 恒空) 时,
bot.py `_execute_trading_cycle` 周期对账段 (约 460-500 行) 走 "get_position
首查空 → _record_realized_pnl_from_bills (账单空直接 return) →
update_from_exchange({}) 清本地仓" 链路。实测: 台账无 close 记录
(断言一 `closes == []` 满足), 但持仓被静默清除 (断言二
`local_has_position or closes` 失败, 周期 8 local_has_position=False)。
即: 不虚构结算 ✓, 但无 "持仓待核实" 中间态, 仓位静默消失 ✗。

不修原因: 决策点在 bot.py 对账段; B2 faa79a9 (①b 首查空冻结验证链)
正在改同一段, 合流接缝冲突风险高; "待核实" 状态机属行为变更需风审。

合流批次处理建议: 对账首查空时先查逐笔账单/订单终态, 证据不足 → 保留
本地持仓并标记待核实 (不刷新盈利冷却, AQ-009#12 "未决不刷新盈利冷却"),
证据齐备再结算。可与 B2 D5 断言7 口径 (总控待裁决项) 一并考虑。

---

## 3. 待风审项: posMode 检测失败 fail-closed

现状 (86a67fa, 已提交, 零回归): 检测失败 (接口异常/非零码/空数据/未识别
模式值) → critical 审计 + `_pos_mode_uncertain` 标记, 但仍按 one-way
兼容口径继续下单。

冲突: 任务口径 "失败即拒单" 与登记绿测矛盾 ——

- test_stop_loss_posside_fix.py::TestDetectPosMode 5 条钉住 fallback
  返回值 (异常/空数据/错误码/接口不可用 → ONEWAY);
- test_zero_behavior_golden.py::test_order_service_raw_order_and_algo_
  params_are_stable: MagicMock 使检测必失败, 仍断言下单成功且无 posSide;
- test_exchange_raw_endpoints.py::test_order_service_uses_raw_order_endpoints:
  无 config 接口仍下单成功。

tests/ 纪律 (仅移除 xfail) 下改不了这些绿测, 故按任务自身口径
("若断言要求其他行为以断言为准") 保留 fallback。

风审要点: 若裁决严格 fail-closed (检测失败 → 拒单), 需 (1) 修改上述
绿测 (行为规格变更); (2) 评估无 config 端点环境 (旧 SDK/测试替身) 的
可用性影响 —— FakeExchange 已具备 private_get_account_config (4c982e3),
生产替身需对齐; (3) `_pos_mode_uncertain` 标记已就位, 可直接作门禁
开关 (消费点: _create_order_direct / _create_algo_order_direct)。

---

## 4. ②b 余项 (本批未覆盖, 落点在越界文件)

- reduce 下单数量确认与 "本地持仓按实际成交量结算而非假设全额减少":
  标准平仓现有 AQ-012B 账单确认链 (_confirm_and_record_manual_close),
  但确认失败降级路径仍 clear_position() 全额清 —— 落点 bot.py 平仓段;
- reduce 数量按 lotSz 取整: 开仓侧已有 normalize_order_size 截断,
  减半/缩仓场景的取整落点 adaptive_bot.py (B5 分支范围, 避免双写);
- 以上两项随 O2 对账语义一并交合流批次/风审排期。

---

## 5. 验证记录

- 基线 5e34309: 全量 1598 passed / 26 skipped / 23 xfailed;
- 本批完成后: 全量 **1600 passed / 26 skipped / 21 xfailed**
  (O9/O10 翻绿; O2/O6/O7/O11 保持登记 —— O7 属 B2 翻绿范围, 本分支
  基线不含 B2 提交);
- test_aq014_w2_orders.py: 6 passed / 4 xfailed (O2/O6/O7/O11);
- mypy: order_service.py / bot.py 无新增错误 (与基线逐条 diff 核对);
- black/flake8: 新增行无违规 (bot.py/fake_exchange.py 基线本底不清洁,
  不属本次范围, 未全文件重排)。