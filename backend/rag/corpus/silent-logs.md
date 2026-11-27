# 故障期间日志稀少：日志阈值提高到 ERROR

## 症状与范围

场景反馈为服务异常但 app.log 几乎无内容。专用静态样例
`fault_lab/logs/04-silent-logs.log:1` 只有一条记录：

```text
2026-11-08 18:00:00 INFO order-service.db cache miss item=1
```

日志稀少不能直接证明服务没有收到请求，也不能仅凭文件为空推导系统健康。

## 诊断证据

- 场景依据：`fault_lab/scenarios/04-silent-logs.yaml` 指定提交 `3ad531f`。
  该提交的差异是将 `logging.basicConfig` 中的 `level=logging.INFO` 改为
  `level=logging.ERROR`，不能只根据 reduce log noise 的标题判断改动。

- 配置证据：当前 `fault_lab/order-service/src/server.py:13` 调用 `basicConfig()`，
  第 14 行指定 `logs/app.log`，第 15 行指定 ERROR。若该阈值对相关 logger 实际生效，
  INFO 和 WARNING 会被过滤，ERROR 及更高级别才能通过。

- 业务日志证据：`fault_lab/order-service/src/server.py:54` 使用 `log.info()` 记录订单创建；
  `fault_lab/order-service/src/db.py:79` 使用 `log.info()` 记录库存扣减。
  这些日志语句仍存在，阈值升高可以解释业务可见性降低。

- 证据边界：源码声明的配置不等于已核验的进程配置；静态样例也不等于当前进程的新输出。
  文件中已有 INFO 可能来自旧配置、其他进程或其他版本，不能据此断定当前 ERROR 配置未生效。

## 根因与未确认项

标准根因为日志阈值从 INFO 提到 ERROR，降低排查可见性。
静态样例仍含 INFO，与假设阈值完全生效后的新输出不一致，需要保留这个疑点。
同时，根 logger 已有 handler 时，未使用 `force=True` 的 `basicConfig()` 通常不会重新配置，
相关 logger 或 handler 也可能有自己的级别和过滤器，需核对实际有效配置。
应确认服务实例、进程、日志产生时间、输出路径以及运行版本；
日志为 11/08、提交为 11/09，材料中的日期不能证明真实发布因果。

## 建议修复与验收

按场景建议恢复 INFO，以轮转和定向过滤控制体量；在隔离的 logging 环境
分别产生新的 INFO、WARNING、ERROR 记录，核对有效级别、handler、文件路径与最终可见性。
若本地有新日志而平台没有，继续检查采集、传输和展示；
若本地也没有，先检查日志语句是否执行以及写入路径和配置。
恢复日志可见性不等于修复了原业务故障。这些验证尚未执行。
