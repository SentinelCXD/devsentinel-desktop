# 主从调查与历史案例记忆

桌面端的 Agent 调查启用主 Agent 与一个只读调查子 Agent。主 Agent 根据证据缺口决定是否委派；
子 Agent 有自己的消息与工具循环，返回摘要、证据 ID 和未确认项。主 Agent 可按 ID 回查工具正文。
历史案例来自用户明确确认的归档，跨调查召回时只提供参考，当前根因仍需本次现场证据支持。

## 使用

按原方式启动后端和前端。在调查结束后展开「证据与历史案例」，核对原文，填写服务、症状、
根因、适用条件、确认署名及本次操作原因，选择最多八条证据并明确确认。归档前会进行一次模型
正文复核，引用无效、矛盾、证据不足或预算不可用时不保存。有效案例会在相关新调查中召回。

历史案例列表支持更正、撤回和重新确认。编辑其他调查的案例时，界面读取它自己的原文与修订
记录。更正需要匹配旧 revision；撤回后不再召回，旧版本和证据快照保留。
确认署名是本机用户填写的审计信息，不代表新增了身份认证。

API 客户端在 `POST /api/agent/diagnose_agent` 请求中增加 `"collaboration": true` 启用。
不传时保留单 Agent 路径；原有工单审批独立运行，批准工单不会触发案例归档。
前端可通过 `VITE_AGENT_API_URL` 指定完整 Agent API 基地址，默认仍为 `http://127.0.0.1:8000/api/agent`。

## 事故上下文

新建调查时，可展开「事故上下文」填写服务、环境、故障时间，以及发布、请求和影响线索。
全部留空时沿用原有纯文本调查。时间按表单显示的本机时区输入，发送前转为 UTC；错误时间窗、
非法标签和超限内容会阻止发送。字段格式与总预算由后端 `services/agent/incident.py` 再次校验。

首次提问后范围固定，追问、重试与打开历史调查自动沿用；需要修改任何已绑定字段时新开调查。
刷新页面后，从历史列表打开对应调查即可查看已保存的范围。没有上下文字段的旧记录继续可读，
不能通过后来补填范围给旧日志改绑环境或版本。

API 仅在 `POST /api/agent/diagnose_agent` 新增可选顶层 `incident_context`，例如：

```json
{
  "messages": [{"role": "user", "content": "排查此时间窗口内的订单超时"}],
  "collaboration": true,
  "incident_context": {
    "incident_id": "INC-1234",
    "service": "orders",
    "environment": "production",
    "started_at": "2026-12-24T14:00:00+08:00",
    "ended_at": "2026-12-24T14:15:00+08:00",
    "release_id": "release-2026.12.24",
    "request_ids": ["req-001"],
    "labels": {"team": "commerce"}
  }
}
```

`investigation_id` 是稳定的内部调查标识，`incident_id` 是可选外部事故编号。无调查标识的请求会
由服务端分配内部标识；客户端可从既有 `step` / `step_result` 中名为 `incident_context` 的步骤取得
调查标识、运行标识及规范化范围。该步骤的 `scope_status` 为 `user_declared`。持续追问仍使用
原有用户消息中的 `investigation: {id, turn_id}`。

请求中的非法上下文在开启 SSE 前返回 HTTP 422。已固定范围发生冲突时，流内返回
`error(code="incident_context_conflict")` 后结束，不继续调用模型或工具。省略上下文或传 `null`
表示沿用既有范围；首次未填的范围也固定为空。等价时区、ID 集合顺序和重复 ID 会规范化后比较。

调查范围和每轮快照分别保存在新增的 `incident_contexts`、`incident_run_contexts` 关联表，
与首条提问或运行在同一事务中保存。既有调查表和证据表不改列、不回填历史来源。
`GET /api/agent/investigations/{id}/knowledge` 返回可空的 `incident_context`；带范围的证据附带
`investigation_id` 与该轮 `incident_context`。无范围的旧证据继续保留原字段形状。

主 Agent、只读子调查、预算收尾与归档复核共享范围。每条证据的快照用于审计关联；发给模型时
共享范围只提供一份，避免重复元数据挤掉证据正文。有范围的单 Agent 请求同样记录证据与用量，
但 `collaboration: false` 不启用子调查。未知环境和严重程度使用 `unknown`，其他未填事实保持缺失。

上下文是用户声明的调查范围，不证明工具结果来自指定生产环境、时间窗或发布版本；
工具查询参数不会被这些字段自动重写。当前本地靶场和已有数据源能力保持原样，现场归属与
实际部署仍需查证；标签也不代表数据源访问授权。

## 代码位置

- `services/agent/orchestrator.py`：共享运行、异步委派、历史版本刷新、统一预算。
- `services/agent/investigator.py`：四轮以内、45秒超时的私有只读调查；执行处校验工具集合，不能写入或递归委派。
- `services/agent/evidence_store.py`：运行、稳定证据 ID、工具返回的完整受限正文、模型用量、已完成子任务缓存。
- `services/agent/memory_store.py`：结构化案例与版本快照；防重、更正、撤回使用事务。
- `services/agent/reporter.py`：归档候选的来源和正文支持关系复核。
- `services/agent/knowledge_api.py`：人工确认及查询入口。
- `frontend/src/components/KnowledgePanel.tsx`、`MemoryForm.tsx`：证据与历史案例的查看及操作。

数据增量保存在既有本机 `investigations.sqlite3`，目录由 `DEVSENTINEL_DATA_DIR` 指定，默认
`~/.devsentinel`。没有将本地学习实验中的固定 ID、确认身份或 PostgreSQL schema 作为正式数据迁入。

## 新增接口

| 接口 | 行为 |
|---|---|
| `GET /api/agent/investigations/{id}/knowledge` | 本次证据、当前案例、修订及各轮用量 |
| `GET /api/agent/memory` | 本机有效和已撤回案例 |
| `POST /api/agent/investigations/{id}/memory` | 明确确认、复核后归档或更正 |
| `POST /api/agent/memory/{case_id}/retract` | 按旧 revision 撤回并保存快照 |

归档请求包含 `run_id`、`service`、`symptom`、`root_cause`、`applicability`、`evidence_ids`、
`confirmed_by`、`reason`、`expected_revision`、`confirm: true`。首次归档的 `expected_revision` 为0。
撤回请求包含 `expected_revision`、`confirmed_by`、`reason`、`confirm: true`。
版本冲突和复核不支持返回409，字段或引用无效返回422。相同内容重复归档返回已有案例。
查询还会为已耗尽且用量已知的最近一轮返回 `budget_report`，界面可以直接展示保存的原文报告；
该查询不请求模型、不重置用量，也不确认或归档根因。
`budget_reports` 按 run_id 返回各轮已知预算停止的报告，用于恢复前端旧历史。每份报告只使用
该轮及之前取得的原文，不把后续调查的新发现写回较早报告。

## 成本、恢复与边界

父 Agent、子 Agent 与归档复核共用每轮30000 token软预算。请求前先保存待定记录，每次响应立即更新用量。
关闭协作路径的SDK隐式重试。达到阈值后不再请求模型；当前响应可消费，因此不是严格硬上限。
接近限额时，根据上一轮父请求的实际输入量和输出上限提前停止调查，保留最多6000 token的报告
额度。子调查同样保留主报告额度。收尾使用精简的证据上下文，不携带工具schema；模型在收尾时
发出工具调用也不执行。已耗尽或剩余额度不足时，直接按保存的原文输出阶段性报告，并标注根因
尚未确认。模型收尾的真实用量仍计入同一软预算，不保证硬上限或根因已查明。
异常、取消或无 usage 的请求保留未知状态，不计为免费，该运行停止继续自动请求。
检查后可开始新一轮调查；新轮有独立预算，界面仍显示整个调查已知与未知用量。

已经完成的子任务按运行与任务内容缓存，重试可复用。未完成的只读调查可能重做；未实现跨进程
恢复子循环或 exactly-once。现有父调查消息持久化继续负责连续追问与已完成回答的重放。
历史案例在每次父模型请求前重新读取有效版本；缓存摘要不会自动变成新证据。

本版为手写主从循环，历史召回采用服务/症状词匹配，最多三条。多个并行子 Agent、向量召回、
LangGraph从属子图对照及身份隔离不在本版范围。正文复核仍可能误判；程序核对引文来源与
复核结果，不把模型的 supported 当作根因客观正确的保证，归档需要用户核对后明确操作。

## 验证与合成演示

```bash
cd backend
.venv/bin/python -m pytest -q
.venv/bin/python -m experiments.run_collaboration_demo
```

演示使用脚本模型、真实 registry/read_log 和临时合成日志及数据库。执行父子调查、原文回查、
归档、召回、防重与撤回，真实模型请求为0；输出中的 token 是脚本给定值，不是实际账单。

浏览器复现可分别启动：

```bash
cd backend
.venv/bin/python -m experiments.run_collaboration_demo --serve --port 18001
```

```bash
cd frontend
VITE_AGENT_API_URL=http://127.0.0.1:18001/api/agent npx vite --host 127.0.0.1 --port 5174 --strictPort
```

打开 `http://127.0.0.1:5174`，输入 `orders 504`。演示确认身份与资料均为合成，数据与正常运行隔离。

初次实现验证：后端299项通过，前端6项状态恢复测试通过；ESLint和Vite构建通过；浏览器验证原文回查、更正为第2版、跨调查编辑、
撤回为第3版及修订保留，320、768、1024、1440px视口无横向溢出，浏览器无error/warn。
前端原生 `npx tsc -b` 初次被TypeScript 5.6与 `erasableSyntaxOnly` 不兼容阻断，
当时只用临时配置验证。v0.6验收续补已从两个原始tsconfig移除该不支持选项，
直接运行 `npx --no-install tsc -b` 通过；依赖版本未变，5.8新增的额外语法限制不由5.6检查。
单测与演示验证控制流及契约，没有新增真实模型质量或稳定准确率评测。

v0.6续补的后端348项测试、共享Reporter附件及独立LangGraph子图小样本见
[验收记录](V0_6_ACCEPTANCE.md)。子图对照使用另行记录的真实模型请求，不将本节脚本演示用量
作为真实成本；生产主从编排继续使用手写实现。
预算回归使用五轮实际用量作为固定回放输入，验证提前收尾、已耗尽运行的无模型原文报告、
子调查预留额度、收尾工具不执行，以及旧失败记录的界面展示。回放的模型响应为合成，不将其
报告生成成本当作真实生产采样结果。

## 页面状态与历史恢复

已知预算到达显示为“预算已停止”，并把后端返回的原文阶段性报告恢复到对应回复正文。
旧 IndexedDB 中保存的 failed 状态会在读取时识别，保留原错误信息、结束时间、耗时和已有输出；
恢复重复执行不会重复追加报告。网络错误、上游错误和用量未知仍按失败处理；预算收尾期间
出现真正的模型请求失败也不会被改成正常停止。

删除/重命名确认框使用半透明 scrim，保留背景页面可见；删除仍是移入最近删除。
浏览器验证包含桌面取消焦点返回、删除与恢复，以及320px侧栏内弹窗的尺寸和Esc取消。
前端状态恢复测试使用当前Node22自带测试工具，无新增测试框架：

```bash
cd frontend && npm test
```
