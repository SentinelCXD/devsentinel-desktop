# Plan-and-Execute 图实验

`plan_execute.py` 提供共享状态、单步工具执行器、证据评估后的路由和最小 StateGraph。
调查计划、证据评估、最终报告通过三个异步回调接入。真实运行和确定性测试使用同一张图。
现有工具通过 `services.agent.registry.call_tool` 调用，实验提供 `read_log`、`search_code`、
`git_log`、`git_show`、`search_docs`。

安装可选依赖后，从 `backend` 运行：

```bash
.venv/bin/python -m pip install -r experiments/requirements-plan-execute.txt
.venv/bin/python -m pytest -q tests/test_plan_execute.py
```

运行单场景真实模型实验（读取现有 `.env` 的模型配置）：

```bash
.venv/bin/python -m experiments.run_plan_execute --scenario 03-request-hang --max-steps 8 --timeout 300
```

输出保存在已忽略的 `eval/runs/<时间>_plan_execute/`，包括：

- `input.json`：实际发送的故障输入；默认只有症状及场景提供的日志文件名。
- `nodes.jsonl`、`graph.mmd`：节点更新与实际图结构。
- `model_calls.json`：各阶段的模型上下文、校验后的输出和用量。
- `plan_checks.json`：规划理由、接受的计划及被程序拒绝的候选项。
- `tool_trace.json`、`events.json`、`state.json`：实际工具调用、展示事件和最终 state。
- `answer.md`、`summary.json`、`report.md`：最终答案、自动核对与轨迹摘要。

标准根因及目标提交仅用于运行结束后的核对，不进入模型输入。加 `--symptom-only`
可只发送原始症状；这会改变输入条件，应保留参数并单独解释结果。运行入口只调用本地工具，
不启动 FastAPI，也不连接外部 MCP 工具。真实模型调用使用现有服务配置。

回调契约：

- `planner(state)` 返回新版剩余计划，每项为 `{goal, tool, args}`。
- `assessor(state)` 返回 `{sufficient, need_replan, can_investigate, gaps}`。
- `reporter(state)` 返回报告字符串，须区分停止原因与结论证据是否充分。

`plan_execute_model.py` 提供上述三个模型回调。planner 使用现有 Args 模型验证参数并补全默认值，
按规范化参数去重；尚未从真实 `git_log` 结果获得的提交 hash 不能进入 `git_show` 计划。
每次工具结果都进入下一次评估，重规划时再传入历史 observation、证据缺口和旧的剩余计划。
reporter 校验 E 编号是否确实存在；引用内容是否支持结论仍需人工核对。

状态中的 `plan` 覆盖更新，`evidence` 与 `events` 追加更新。错误 observation 同样记录并消耗一次调查次数。
`tool_failures` 按工具名记录连续失败次数：`[错误]` 结果累加，其他结果（包括未命中）清零该工具计数，
其他工具的结果不影响它。达到两次后，本次诊断不再调用该工具。新计划和旧的剩余计划均会过滤停用工具；
跳过计划项不产生工具调用事件，也不消耗调查次数。可执行计划被清空时，仍可调查则重规划，
否则进入报告；规划节点未提供可执行行动时同样收尾。
工具事件在执行节点结束后可见，尚未接入前端 SSE。`tool_result` 事件沿用 2000 字符展示上限，
证据记录保留工具返回的完整 observation。

运行时给 LangGraph 的节点执行上限留出余量；`max_steps` 只计算工具调查次数，
LangGraph 的 `recursion_limit` 还计算规划、评估和守卫节点所在的 super-step：

```python
state = initial_state(question, max_steps=6)
result = await graph.ainvoke(
    state,
    config={"recursion_limit": 4 * state["max_steps"] + 4},
)
```

测试使用确定性模型输出和假工具，验证状态更新、规划参数校验、重规划、错误结果、引用编号
与终止边界。真实诊断效果依据实际运行产物另行复核，不能由测试通过或提交关键词命中推断。
