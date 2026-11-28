# RAG 实验语料与 Embedding 验证

本目录提供故障诊断检索实验的首批语料，以及可复现的本地 embedding 维度验证。
准备日期：2026-11-27。当前成果为 5 篇靶场复盘、3 篇合成干扰案例，以及
`BAAI/bge-small-zh-v1.5` 的真实编码记录。2026-11-28，已在本地
Postgres + pgvector 上手动完成 8 篇语料、36 块的入库及单条跨段证据召回验证，未接入 Agent。

复盘由 AI 依据靶场材料起草，经部分人工补充与 AI 材料核对；
整体仍保留 `draft_pending_human_review` 状态，不作为 `backend/skills/` 的生效手册。
正文中的修复及验收步骤是建议，未执行故障恢复或负载测试。

## Embedding 选型

| 项目 | 配置与记录 |
|---|---|
| 模型 | `BAAI/bge-small-zh-v1.5` |
| 运行方式 | 本地；独立 `rag/.venv` 环境使用 Sentence Transformers，CPU 编码 |
| 向量维度 | **512**；已实际编码 2 段中文，得到 `(2, 512)` |
| 选择理由 | 语料以中文为主，使用 small 版本建立本地小样本基线 |
| 相似度约定 | 向量做 L2 归一化，后续用 cosine 或等价内积；入库与查询配置一致 |
| 查询处理 | 后续检索按模型卡采用查询指令，正文不加查询指令；本次仅编码两段正文验证维度 |
| 模型版本 | `7999e1d3359715c523056ef9478215996d62a620`；验证脚本按 manifest 中的 revision 加载 |

官方资料：[模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5) ·
[模型配置](https://huggingface.co/BAAI/bge-small-zh-v1.5/blob/main/config.json)。
实际验证已通过：`get_embedding_dimension()` 为 512，编码数组为 `(2, 512)`，
两条归一化向量的范数均为 1。详见 [运行记录](embedding-verification.json)。
依赖安装在本目录的独立环境内；[依赖锁定文件](requirements.lock.txt)
记录本次 Python 3.13.3、macOS arm64 环境的安装版本。

## 安装与运行

在项目根目录执行以下步骤。首次安装依赖及下载公开模型需要联网：

```bash
cd backend
python3.13 -m venv rag/.venv
rag/.venv/bin/python -m pip install -r rag/requirements.lock.txt
rag/.venv/bin/python rag/verify_embedding.py
```

脚本根据 manifest 中的 revision 加载模型，将模型缓存放在 `rag/.venv/model-cache`，
输出编码形状、实际维度、前六个向量数值和软件版本，并更新运行记录及 manifest。
虚拟环境、依赖和模型缓存由现有 `.venv/` 规则忽略。

模型已缓存后，在 `backend/` 目录离线重跑：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python rag/verify_embedding.py
```

验证范围为实际编码维度及 L2 归一化，不代表检索质量已经通过评测。

本次 macOS 环境的 Python 默认 CA 路径缺失，安装时通过 pip 的
`--cert /etc/ssl/cert.pem` 指定系统证书，模型下载时使用
`SSL_CERT_FILE=/etc/ssl/cert.pem`；全程保留证书验证。其他环境按自身证书配置运行。

## 首批语料

`corpus/` 有 5 篇靶场复盘草稿，每个场景 1 篇；另有 3 篇独立的合成案例，
提供相似表面症状和不同根因。`manifest.json` 是标注文件，只供实验管理，
不要作为检索正文入库。正文中的标题可用于比较按标题分块与定长分块。

| 文档 ID | 正文 | 类型 |
|---|---|---|
| pool-exhausted | [连接池耗尽](corpus/pool-exhausted.md) | 靶场复盘 |
| zero-price-orders | [零金额订单](corpus/zero-price-orders.md) | 靶场复盘 |
| request-hang | [请求挂起](corpus/request-hang.md) | 靶场复盘 |
| silent-logs | [日志稀少](corpus/silent-logs.md) | 靶场复盘 |
| false-out-of-stock | [有货却拒绝下单](corpus/false-out-of-stock.md) | 靶场复盘 |
| report-export-timeout | [报表上传超时](corpus/report-export-timeout.md) | 合成干扰案例 |
| image-log-rotation | [日志采集缺失](corpus/image-log-rotation.md) | 合成干扰案例 |
| warehouse-reservation | [库存预占未释放](corpus/warehouse-reservation.md) | 合成干扰案例 |

人工审阅时核对：症状与哪条日志对应；哪些内容来自场景标准答案；源码是否
确实支持解释；哪些判断还缺运行环境或执行证据。干扰案例都是人为合成，
不代表曾发生在订单服务。

## 证据边界

- 统一来源：`fault_lab/scenarios/`、各场景自己的 `fault_lab/logs/0*.log`、
  靶场仓库的源码及指定提交；不混用通用 `order-service.log` 的 50→5 记录。
- 上述路径相对 `backend/`。代码证据位于独立管理的 `fault_lab/order-service/`
  嵌套仓库，复核代码需另行准备该仓库；本地 embedding 验证可独立运行。
- 各场景日志时间为 2026-11-08，而靶场 git 提交时间为 2026-11-09。
  这些是独立构造的教学材料，不能用日期证明真实部署因果；各文档据此注明边界。
- 靶场当前工作树叠加多个故障。标准根因来自场景定义，不意味着一次真实运行
  必然沿该路径触发；复现实验需隔离场景。
- `03-request-hang` 的场景说明称无报错，但当前代码会发 WARNING；
  `04-silent-logs` 的静态样例仍有 INFO。复盘保留这些差异，不把它们改写成一致事实。

## 后续实验

Postgres + pgvector 的逐步操作、表设计及跨段检查见
[入库实验说明](PGVECTOR_LAB.md)，命令入口为 `store.py preview / ingest / search / verify`。

1. 人工审阅草稿，保留版本和稳定文档 ID。
2. 在现有分块入库脚本基础上，补充按标题与定长分块的可复现对照。
3. 固定查询与目标证据标注，加入干扰片段，评估召回及引用是否正确。

当前已通过一条固定查询的两处原文证据覆盖检查，未运行多查询召回评测，
未提供全量检索质量分数。实际版本、排序及验收范围见 [入库实验记录](PGVECTOR_LAB.md)。
