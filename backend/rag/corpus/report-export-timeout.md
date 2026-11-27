# 报表导出超时：对象存储上传请求重试

本文为合成检索干扰案例。服务名、接口、日志和故障原因均为教学设定，
没有对应的靶场运行记录，不能将下列片段引用为订单服务的实际证据。

## 症状与范围

合成教学案例：analytics-export 的 POST /reports/export 耗时较长，
任务日志出现 upload timeout；订单创建接口和数据库连接数正常。

## 诊断证据

案例设定为：报表生成已完成，数据库查询正常；对象存储上传请求返回
503 SlowDown，客户端最多尝试 3 次并在尝试之间退避。
示意片段如下，标签仅在本文内定位合成证据：

```text
[S1] analytics-export stage=generate status=completed
[S2] analytics-export stage=upload status=503 code=SlowDown attempt=1
[S3] analytics-export stage=upload retry_delay_ms=500
```

S1 将调查范围缩到生成之后，S2 明确失败阶段和外部返回码，S3 显示重试有退避。
这些设定不等于 db.insert_order 无限重试，也不提供连接获取失败的证据。

## 根因与适用边界

该合成案例根因为对象存储限流。timeout、503 和 retry 与订单故障词汇相似，
仍需先核对服务、路由及调用阶段，不能将上传重试解释为 db.insert_order 的无限循环。
现实中单个 503 不能独自证明限流，还需结合存储端指标、响应语义和对应请求记录。

## 建议验证

核对存储端限流指标与上传并发，验证受控并发和退避是否减少失败。
建议记录尝试上限、任务结束状态和总时限。以上均为建议，未执行限流恢复实验。

## 与目标故障怎样区分

- 若是 POST /orders，日志为 acquire connection timeout，应继续查连接获取路径，
  不能套用本篇上传案例。
- 若插入函数捕获异常后无限循环，需查重试上限与异常类型，不能用有退避的上传重试替代解释。
- 只匹配到 timeout 或 503，缺少服务和阶段证据时，本篇只能作为待核对候选。

本案例不提供调整 POOL_MAX 的依据，也不提供订单插入异常已发生的证据。
