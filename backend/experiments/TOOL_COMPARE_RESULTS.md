# 共享只读工具对照：方法与观察

本实验固定两个合成只读工具、用户问题和返回值，比较生产手写循环与现有
Plan-and-Execute 调查图的调用、回传、终止和模型消耗。实验不改变生产审批、权限
或恢复接口；全部文件属于可选实验。记录日期：2026-12-10。

共享契约为 [`fixtures/readonly_tools_v1.json`](fixtures/readonly_tools_v1.json)：

| 工具 | 参数限制 | 固定资料 |
|---|---|---|
| read_log | service=order-service，max_lines 为 1–50 的必填整数 | 一条 db_acquire_timeout 合成日志 |
| search_code | query=POOL_MAX | 一条从环境变量读取默认值 1 的合成源码 |

schema 禁止额外参数，不依赖隐式类型转换或默认值注入。契约与协议细节见
[`fixtures/README.md`](fixtures/README.md)。AgentScope 与 Harness 的后续适配器应直接
读取该 JSON，保持 schema、输出和非法参数用例一致。

## 复现与验收

以下命令从 `backend` 执行。实验要求当前验证环境 Python 3.14，使用 Python 3.11+
的 asyncio.timeout；生产后端不因这些入口增加运行时依赖。

```bash
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -r experiments/requirements-recovery.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m experiments.run_tool_compare --repeats 3
.venv/bin/python -m experiments.run_recovery_boundary
```

真实模型运行需要既有 LLM 配置；只发送合成问题和工具资料。以下先保存方案，
再分别选择原评估定义与增补定义运行。输出写入已忽略的 `eval/runs/`。

```bash
.venv/bin/python -m experiments.run_token_compare
.venv/bin/python -m experiments.run_token_compare --live --token-budget 6000 --review-rule baseline
.venv/bin/python -m experiments.run_token_compare --live --token-budget 6000 --review-rule executable
```

实际使用 openai 2.54.0、langchain-core 1.9.2、langgraph 1.2.25、
langgraph-checkpoint 4.3.2、langgraph-checkpoint-sqlite 3.1.3、jsonschema 4.26.0。
本次未接入 LangChain ChatModel 的 provider 集成；模型调用仍走项目既有 OpenAI 兼容客户端。

确定性用例验证：正常路径为 2 次请求、2 条结果、2 次函数体执行；非法参数后修正
为 3 次请求、3 条结果、2 次函数体执行。错误结果必须关联原调用 ID，并进入下一轮
模型消息或策略 evidence。另有丢失、重复、错配 ID、正文改动等反例。

手写版使用 assistant/tool 消息；图版使用 evidence/state。确定性图策略直接提交固定
计划，在执行层验证非法参数；真实图策略在规划层拒绝不符 schema 的候选，分别记录。
因此不能把规划拒绝伪装为已执行的 tool_result。

## 预算与终止

共同 token 阈值按所有 SDK 响应累计，包括结构化校验失败后的重试、评估和报告。
达到阈值后禁止后续模型请求；当前响应仍可处理，可能超出阈值，超出量单列。
没有预算外的免费总结。未知 usage 不按零处理，总量记为 null 并保留已知下界。
SDK 自动重试关闭，结构化校验允许一次显式重试，两次均计入。

相同 max_steps 数值不构成相同预算：手写版计模型轮次，图版计工具调查次数。
max_steps=1 的边界实验中，两版均读取一次日志；手写版没有下一轮总结，输出
max_steps 错误，图版仍可评估并报告 insufficient。该差异属于应用编排策略。

真实入口只有在 usage 完整、调用配对与最后输入回填通过、存在正文、无错误且
最后响应 finish_reason=stop 时才返回退出码 0。此机械检查不替代诊断语义验收。

## 单一合成问题的探索观察

原评估提示未明确定义 can_investigate，一次评估在 reason 中承认资料无法继续取得，
但结构化字段仍为 true，触发额外空计划。固定该次输入，只增补“参数已知、合法、
未重复且能缩小缺口”的定义后，单次回放返回 false，转向 report，仍保留 insufficient。
这是实验适配提示的观察，不能归因为 LangGraph 框架缺陷。

随后每组各保留一次既有整图采样，再各增加两次，提示不再调整。
四次新增运行顺序为 baseline、executable、executable、baseline。

| 条件 | token 样本 | token 中位数 | 额外 planner | 日志后继续源码 | 源码后直接报告 |
|---|---|---|---|---|---|
| 原提示 | 5750、5755、4559 | 5750 | 2/3 | 3/3 | 1/3 |
| 增补定义 | 4653、4629、4676 | 4653 | 0/3 | 3/3 | 3/3 |

六次均执行两项工具、正常报告并保留根因未确认状态。原提示存在 4559 token 的正确
收尾，低于增补组全部样本，不能声称增补后每次更便宜。样本小、顺序非随机、单一
问题，且后续模型文本自然变化，不足以推断总体收益、概率或框架排名。

本地证据目录（未提交的原始记录，其他环境须重新运行）：

- `eval/runs/20261210_135337_446938_tool_compare/`：确定性对照、12 份采样与可见性审计。
- `eval/runs/20261210_140847_951932_recovery_boundary/`：两个恢复边界的跨进程记录。
- `eval/runs/20261210_145924_098145_step_budget/`：步数语义与终止行为。
- `eval/runs/20261210_150947_389324_token_compare/`：真实原提示对照及正文复核。
- `eval/runs/20261210_152155_770810_review_replay/`：固定输入的提示回放。
- `eval/runs/20261210_152621_110381_token_compare/`：增补定义后的完整对照。
- `eval/runs/20261210_153233_931608_review_repeat/`：六份采样来源、重复验证与限制。

## 恢复证据的边界

独立同步小图 START → read_log → review → END 使用 SQLite 检查点，以相同 thread_id
在第二个进程中传 None 恢复。工具返回后、节点提交前的受控异常导致函数累计执行
两次；节点完成并暂停在 review 前则累计一次。两者最终均只有一条 evidence，
独立执行日志才揭示重复执行。测试使用受控异常和干净进程退出，不包含强杀或断电。

现有调查图没有配置 checkpointer。上述证据不代表已为调查图接入持久化恢复，也不
代表业务副作用具备幂等性。当前进程内 Future 审批无法在重启后唤醒旧协程。
共享只读工具对照不能替代假工单的持久化幂等、审批恢复或 PostgresSaver 验收。
