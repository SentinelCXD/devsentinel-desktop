# 可共享工单Reporter实验

本目录定义独立的 `TicketDraft`、一次引用自纠和正文支持关系复核，使用合成候选与证据。
它验证工单进入审批前的资格判断，与生产记忆归档Reporter职责分开。

`TicketDraft` 要求非空标题、根因、修复建议和至少一条证据ID；未知ID只允许依据已有原文
自纠一次，不能重新调查或增加证据。正文审查返回 `supported / contradicted / insufficient`，
程序另查引用是否属于候选证据、quote是否逐字在原文中。异常、矛盾、证据不足或无来源引用，
都不会返回可审批工单。脚本审查验证控制分支，不证明模型能正确判断语义。

## 端到端复验

| 输入 | Reporter输出 | 发起工单审批 | 实际写入 |
|---|---|---|---|
| 缺证据 | needs_user_decision | 否 | 0 |
| 完整且审查supported | ready_for_approval | 是 | 等待0；拒绝0；批准1 |
| ID存在、原文与根因矛盾 | needs_user_decision | 否 | 0 |
| 数字相同、原文仍不能支持因果 | needs_user_decision | 否 | 0 |

[本次完整记录](../evidence/v0.6/ticket-reporter/summary.json)保存结构结果、脚本审查输入输出、
现有 `agent_loop / registry / draft_ticket` 的审批事件、函数执行次数和下一次模型请求中的工具结果。
等待时实际继续消费生成器，确认审批Future尚未完成；通过既有 `resolve_approval` 注入实验决议。
批准后的工单正文包含证据ID、来源和原文。Reporter期间调查工具分发次数为0。

实验只在独立进程或测试上下文中替换脚本模型、工单产物目录与计数包装，保留现有工具level及
审批实现。它没有更改生产HITL、公共工具参数或桌面交互，也没有向外部工单系统发送消息。
真实模型请求为0。生产 `draft_ticket` 尚未强制采用本实验资格检查，不能据此声称所有生产
工单都已受新规则约束；要接入生产仍需按项目风险规则由人工主导review。

## 复现

从 `backend/` 执行，产物写入新目录：

```bash
.venv/bin/python -m pytest -q tests/test_ticket_contract_shared.py tests/test_ticket_reporter_shared.py tests/test_semantic_reporter_shared.py tests/test_ticket_reporter_integration.py
reporter_run=$(mktemp -d)
.venv/bin/python -m experiments.run_ticket_reporter --output-dir "$reporter_run/result"
```

24项结构/自纠/语义契约与1项端到端测试均通过。实验样例和源码均在本目录及标准tests目录，
不再依赖被忽略的本机学习目录。它与真实模型子图对照的来源、用量和结论分别记录。
