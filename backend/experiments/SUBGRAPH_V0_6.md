# v0.6 · 私有调查子图与同题对照

本实验完成一个父图与一个调查子图。父图 `delegate → retrieve → report`；子图
`investigate → verify`，其中调查节点复用现有 `investigate_task` 的有界私有工具循环。
父节点显式映射问题到子图，子图只交回摘要、证据ID和缺口。父图随后向 `EvidenceStore`
查询原文，再调用模型生成报告。父图私有字段没有传入子图；子图消息没有合并进父图。
这是独立的固定委派拓扑实验，生产诊断入口仍使用现有手写主从编排。

## 可复现依据

- [实现](subgraph_diagnosis.py)按[官方子图文档](https://docs.langchain.com/oss/python/langgraph/use-subgraphs#call-a-subgraph-inside-a-node)
  的不同schema映射模式实现。Context7没有1.2.25专版文档，实际使用LangGraph 1.2.25、
  langchain-core 1.9.2、OpenAI SDK 2.54.0执行验证。
- [共享输入](fixtures/delegated_diagnosis_v1.json)给出同一合成运行的池上限1、并发20、
  借还500/500及空闲后占用0。只读工具为 `read_log`、`search_code`，按同一JSON Schema校验。
- `test_subgraph_diagnosis.py` 用真实图和脚本模型验证子摘要遗漏计数后，父图的报告请求仍含
  原文计数；未知/外部证据ID在父报告前失败；父子请求的用量全部累加。
- [原始协议与轨迹](evidence/v0.6/subgraph-compare/protocol.json)保存实际模型、输入hash、共同报告提示、
  次级限制和版本。每次请求/响应、usage、工具执行和嵌套节点更新见各运行的 `trace.json`。

## 真实模型小样本

同一配置模型、合成输入、工具、temperature=0、每请求最多700输出token，每路径每轮12000
token软阈值，SDK重试关闭。两条路径各3次，交替先后顺序。单Agent运行实际 `agent_loop`；
子图使用实际私有调查循环及父图原文回查。两条路径的子阶段提示、消息形状和编排结构不同。

| 路径 | 运行数 | 候选根因/状态标签匹配 | 逐字引文检查 | 模型请求合计 | token合计 | 单次token中位数 | 单次耗时中位数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 单Agent | 3 | 3/3 | 3/3 | 9 | 9516 | 3161 | 2.896秒 |
| 父图+调查子图 | 3 | 3/3 | 3/3 | 9 | 9746 | 3229 | 3.876秒 |

成功采样共18次模型响应、19262个实际usage token。子调查各次均在一次模型响应中提出两项工具，
串行执行后再生成摘要，父图最后报告，因此实际为2次子模型请求加1次父模型请求。
确定性测试将两个工具分两轮请求，其4次请求是另一个脚本输入，不能冒充本次实测次数。
耗时从本地执行准备开始，包括图编译/状态初始化、工具、证据存取、模型和轨迹采集，不含导入与结果文件保存。

首次沙箱内的6次SDK连接尝试全部失败，用量未知，保留在
[连接失败记录](evidence/v0.6/subgraph-compare/connection-attempts.json)，没有补成0。
成功采样在获得外部执行许可后重新完成；上述成功对照表不包含未知连接尝试，也不代表总账单。

[汇总与AI复核说明](evidence/v0.6/subgraph-compare/comparison.json)及
[六次运行汇总](evidence/v0.6/subgraph-compare/summary.json)保留每次差异。
六份报告都以池上限过小为候选，借还平衡未被当作持续泄漏，且保留单变量复测缺口。
标签与引文检查不覆盖所有因果解释；日志已给出的字段与仍待核验的采集语义、生效配置应区分，
缺口措辞仍需人工复核。没有把6/6标签匹配记作完整回答准确率。

本案例证据量小，单Agent即可取齐；拆分没有显示成本或延迟收益。若有相互独立、各需大量
私有上下文的调查分支，再用同条件实验验证拆分价值；这里没有验证并行收益。
一个合成故障每路径3次，不推断稳定准确率、框架性能排名或线上成本规律。
本实验不带checkpoint，不提供子调查跨进程恢复或审批恢复。

## 运行

从 `backend/` 执行，真实模型命令读取项目既有模型配置，仅发送共享合成资料并产生模型用量：

```bash
.venv/bin/python -m pytest -q tests/test_subgraph_diagnosis.py
.venv/bin/python -m experiments.run_subgraph_compare --repeats 3
```

工单Reporter的可共享复验见[独立实验说明](ticket_reporter_lab/README.md)。
