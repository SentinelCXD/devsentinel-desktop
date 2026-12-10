# 只读工具对照 fixture

方法、复现命令、实测观察和结论边界汇总见 [工程记录](../TOOL_COMPARE_RESULTS.md)。

`readonly_tools_v1.json` 是与 Python、AgentScope 和 Harness 无关的 JSON 契约。
后续适配器直接读取该文件，不复制或重新生成 schema 与合成证据。
工具不访问日志文件、源码仓库、网络或模型服务，不注册到生产 registry 或 MCP。

`question` 是所有路径共用的用户输入；`tools` 固定工具名、说明、JSON Schema
和字符串返回值；`cases` 固定成功和非法参数后修正两条请求序列。
`expected_*` 字段仅供运行后核对，不作为模型可见的工具参数或调查证据。
`expected_final_text` 是脚本模型的固定回答，不代表真实模型的诊断质量。

执行器必须在执行函数体之前校验 `input_schema`。非法参数不得调用函数体，
仍应产生与原请求 ID 关联的错误结果；修正后的调用使用新的 ID。
请求次数、校验失败次数、实际函数体执行次数分别记录。
每轮请求保存输入快照，核对原用户问题和此前结果确实进入后续模型上下文。
图版若通过 evidence/state 回传，应保留该形状，不能冒充 ToolMessage。
如规划过滤提前拒绝候选，单独记录 rejected，而非伪造执行结果。

schema 按 JSON Schema Draft 2020-12 验证。参数全部显式提供，没有跨语言默认值
注入或隐式类型转换；适配器需保留值域、必填字段与额外字段限制。
固定返回值只有一行且少于 4000 字符，适配器仍应遵循应用的输出截断约定。

校验 fixture：从 `backend` 运行以下命令。`jsonschema` 仅是本实验的可选依赖。

```bash
.venv/bin/python -m pip install -r experiments/requirements-tool-compare.txt
.venv/bin/python -m pytest -q tests/test_readonly_fixture.py
```

运行现有手写循环与现有 Plan-and-Execute 图的确定性对照：

```bash
.venv/bin/python -m pip install -r experiments/requirements-plan-execute.txt
.venv/bin/python -m experiments.run_tool_compare --repeats 3
.venv/bin/python -m pytest -q tests/test_readonly_fixture.py tests/test_tool_compare.py
```

产物写入已忽略的 `eval/runs/<时间>_tool_compare/`。每个用例及路径先预热一次，
然后交替运行并保存三次采样。报告列出请求、结果、函数体执行、校验失败、决策回调
次数及本地耗时中位数。原始 JSON 保存每轮输入快照、事件时间、图节点更新和状态。
实验进程只替换模型与工具边界；工具名沿用既有只读工具，权限判断保持生产实现。
这类进程内替换只用于串行隔离实验，不能与同进程在线请求并发运行。

图的脚本 planner 直接提交固定请求，非法参数在共享分发器校验；未使用生产
`ModelStrategies.filter_plan`，也不声称验证了规划层的 schema 过滤。
图执行器生成自己的调用 ID，按请求顺序映射到 fixture 请求，结果必须关联实际执行 ID。
图版额外检查错误进入 evidence、失败计数在成功后清零、记录不重复追加、初始状态
不被修改、custom 事件与保存事件一致。没有 checkpointer，不声称实现中断恢复。

另有独立的两节点恢复实验，不改变上述调查图：

```bash
.venv/bin/python -m pip install -r experiments/requirements-recovery.txt
.venv/bin/python -m experiments.run_recovery_boundary
```

它复用同一合成日志工具，用 SQLite 持久化检查点，分别在“工具已返回但节点尚未提交”
和“节点完成且下一步为 review”两个边界停止，然后由新进程以同一 thread_id、None 输入
恢复。实际函数执行写入单独 JSONL，不能用最终 evidence 长度替代执行次数。
这是受控异常/静态断点实验，不包含生产审批、恢复 API、副作用幂等或强杀验证。

共同 token 软预算的真实模型入口：

```bash
.venv/bin/python -m experiments.run_token_compare
.venv/bin/python -m experiments.run_token_compare --live --token-budget 6000
```

第一条只保存方案；第二条使用现有模型配置，每条路径单独使用相同预算，且只调用
fixture 中的合成工具。脚本中的预期调用和预期答案不发给模型，不强迫模型产生非法参数。
该用例的非法参数修正能力仍由确定性实验核对。

所有 SDK 请求响应都立即记账，包含结构化校验失败后的重试、评估和报告；
达到阈值后禁止下一次请求，当前响应仍可消费，超出量单列。总结不享有预算外额度。
没有 usage 或请求结果未知时停止继续请求，报告 total_tokens=null 和已知消耗下界。
SDK 自动重试关闭，避免隐藏请求；结构化校验允许一次显式重试且两次都计费。
单次输出上限默认 800，温度均为 0，模型相同。

真实图版复用现有编排、结构化输出和引用编号校验，用独立策略适配共享工具 schema。
阶段 prompt 采用两项工具的实验说明，避免混入生产五工具说明；两版的上下文结构、
阶段提示和次级步数限制仍不同，全部记录，不声称是严格单变量框架对比。
图规划层的候选拒绝写入 plan_checks；不伪装为执行层 tool_result。
缺少 usage 时成本不可比较；content 和配对通过不能替代诊断正文的人工核对。

若真实评估的 reason 已承认没有可行调查，而 can_investigate 仍为 true，先固定该次
输入回放评估，隔离提示定义的影响：

```bash
.venv/bin/python -m experiments.run_review_replay --baseline eval/runs/<已有对照目录>
.venv/bin/python -m experiments.run_review_replay --baseline eval/runs/<已有对照目录> --live
```

回放仅追加可调查定义，不改 evidence、工具、用户问题、模型参数或输出 schema。
它不会重跑整图，不能直接声称省下原来空计划调用的 token。
整图对照可显式选 `run_token_compare --review-rule executable --live`；
默认 baseline 保留原提示，防止新旧实验混淆。

对照应标明使用生产手写循环、现有 Plan-and-Execute 图，还是另写的最小循环。
脚本模型下的耗时反映本地执行与编排，不包含 provider 请求，也不能用于比较
真实模型端到端延迟或框架诊断质量。固定工具协议不意味着不同图拓扑具有相同模型轮数。
