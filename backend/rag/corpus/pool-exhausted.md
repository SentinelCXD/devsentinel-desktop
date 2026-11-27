# 高峰期下单超时：连接池上限被缩小

## 症状与范围

场景描述为 15:00 起 POST /orders 大量 503、延迟上升。场景专用日志
`fault_lab/logs/01-pool-exhausted.log` 多次出现
`acquire connection timeout after 500ms`，并有 `cost=8120ms` 的订单记录。
这些是教学样例，不能直接归为某次真实发布事故。

## 诊断证据

`fault_lab/scenarios/01-pool-exhausted.yaml` 指定标准根因为池上限缩小。
提交 `783f100` 的 `src/db.py` 差异是 `POOL_MAX` 从 10 改为 1，
当前源码同样为 1。`acquire(timeout=0.5)` 在活跃连接达到上限后等待，
超时返回 False；`src/server.py` 将获取连接失败映射为 HTTP 503。
提交说明只有 optimize pool config，必须查看差异才能确认参数变化。

- 日志证据：`fault_lab/logs/01-pool-exhausted.log:4` 记录
  `2026-11-08 15:00:11 ERROR order-service.db acquire connection timeout after 500ms`，
  表明这次获取连接发生了超时。

- 代码证据：`src/db.py:25` 的 `acquire(timeout=0.5)` 在等待超时后，
  于第 35–36 行记录错误并返回 `False`；
  `src/server.py:43–44` 在获取连接失败时返回 HTTP 503。

- 证据边界：上述日志与代码支持“获取连接超时可导致接口返回 503”的解释，
  但超时日志本身不足以区分池容量过小、连接泄漏或慢操作长期占用。
  将问题归因于具体配置变更，还需结合运行版本、实际配置及变更证据。

## 根因与未确认项

场景标准答案是容量缩小导致并发请求等待和超时。超时日志单独不能排除
连接泄漏或慢操作占用。专用日志为 11/08、提交为 11/09，未提供真实部署映射，
不能据此断言该提交在日志之前上线。不要混入通用日志中的 50→5 配置。

## 建议修复与验收

按场景建议恢复为 10，并结合并发需求评估容量；隔离该故障后观察等待与 503，
检查连接释放路径。这里只记录方案，尚未执行恢复或负载测试。
