# v0.6 验收记录 · 2026-12-16

**状态：v0.6本地版本，工程验收通过。**
靶场从6个补到8个，15个场景保留为W7扩充目标。独立子图对照、Reporter共享材料和前端类型
检查均已完成；以下区分确定性契约、合成机制与真实模型小样本。

## 验收结果

| 条件 | 状态 | 依据与限制 |
|---|---|---|
| 7–8个场景，每例有假日志、Git提交、症状、标准根因、定位证据 | 通过：8个 | [场景清单](../backend/fault_lab/README.md)、[隔离回放](../backend/experiments/evidence/v0.6/fault-scenarios.json)。01–05为历史合成日志，06–08有独立回放范围。 |
| 场景提交与源码可在新目录恢复 | 通过 | Git bundle含完整历史；测试在临时克隆仓库回放全部8例，验证新增日志、源码和diff可被真实工具取得。 |
| 手写主Agent与一个私有只读调查子Agent、证据ID回查 | 契约与合成链路通过 | `test_collaborative_diagnosis.py` 与[API合成演示](../backend/experiments/evidence/v0.6/collaboration-demo.json)；覆盖摘要遗漏回查、预算、超时和结果关联。 |
| 明确确认后归档、跨调查召回、防重、更正、撤回 | 契约通过 | `test_knowledge_api.py`、`test_knowledge_store.py` 与合成演示；模型复核质量不由脚本输出证明。 |
| Reporter与工单完整/缺证据、审批前后副作用 | 独立实验通过 | [共享源码与复现](../backend/experiments/ticket_reporter_lab/README.md)、[完整记录](../backend/experiments/evidence/v0.6/ticket-reporter/summary.json)。缺证据/矛盾/不足不进入审批；等待0、拒绝0、批准1次写入。未迁移生产工单资格逻辑。 |
| LangGraph从属调查子图及同题单Agent/主从版对照 | 实现、契约与小样本通过 | [实现与比较](../backend/experiments/SUBGRAPH_V0_6.md)。私有schema映射、摘要遗漏后回查原文、外部调查证据拒绝；一个合成故障各3次真实模型采样，标签、用量、耗时与原始轨迹齐全。 |
| 后端回归 | 通过 | `cd backend && .venv/bin/python -m pytest -q`：348 passed；17条既有依赖弃用警告。 |
| 桌面前端测试、ESLint、Vite构建 | 通过 | `npm test`：6 passed；`npx --no-install eslint .`、`npx --no-install vite build`成功。 |
| 前端原始TypeScript配置检查 | 通过 | 两个tsconfig移除TypeScript 5.6不支持、5.8起提供的 `erasableSyntaxOnly`；`npx --no-install tsc -b`直接成功，无临时配置或依赖升级。此额外语法限制不再由5.6编译器检查。 |

脚本模型API演示及Reporter复验只操作临时合成日志、数据库与工单，真实模型请求为0。
父、子、Reporter各请求的用量均累加，演示共6次脚本响应、1800个脚本token；这不是实际账单、
真实延迟或多Agent成本收益测量。场景8/8也不等于模型诊断8/8。

另行完成的真实模型同题对照：单Agent/子图各3次，成功响应共18次，usage累计19262token；
单次token中位数3161/3229，耗时中位数2.896/3.876秒。候选根因/状态标签各3/3匹配、
逐字引文检查各3/3通过。仅一个合成故障，不作为稳定准确率、完整回答准确率或框架性能排名。
首次沙箱内连接失败的6次SDK尝试用量未知，单列保留，未补成0或混入成功对照表。

编译配置修复依据[TypeScript 5.8官方说明](https://www.typescriptlang.org/docs/handbook/release-notes/typescript-5-8.html)：
`erasableSyntaxOnly` 从5.8引入；项目现有5.6.3继续承担其支持范围内的类型检查。

## 复现

先按[靶场说明](../backend/fault_lab/README.md)恢复被忽略的独立Git仓库，然后执行：

```bash
cd backend
.venv/bin/python -m experiments.check_fault_scenarios
.venv/bin/python -m experiments.run_collaboration_demo
.venv/bin/python -m pytest -q
reporter_run=$(mktemp -d)
.venv/bin/python -m experiments.run_ticket_reporter --output-dir "$reporter_run/result"
```

```bash
cd frontend
npm test
npx --no-install eslint .
npx --no-install vite build
npx --no-install tsc -b
```

真实模型采样命令及其用量、输入与限制见[子图对照说明](../backend/experiments/SUBGRAPH_V0_6.md)。
主从与记忆的入口、数据位置和行为见
[协作调查说明](COLLABORATIVE_DIAGNOSIS.md)。

## 版本范围与W7

本地标签 `v0.6` 对应本次版本收口；工程验收记录、原始轨迹和可重跑源码一并保留。
检查重点是私有上下文映射、证据所属调查、全量请求记账、Reporter资格与生产审批边界，
以及去除不受支持编译选项后的约束变化。独立子图未迁移到生产入口，Reporter资格实验未改变
现有HITL或公共工具参数；此处不作生产审批迁移决策。

W7从8个扩充到15个（尚需7个），沿用症状、假日志、提交、标准根因、证据与回放要求。
统一轨迹、根因/证据评分和失败归因；现有提交hash初判继续需要人工复核。
