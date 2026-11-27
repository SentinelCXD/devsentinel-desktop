# 图片服务日志不见：轮转文件未被采集

本文为合成检索干扰案例。image-worker、轮转行为和采集配置均为教学设定，
没有对应的订单靶场运行记录。

## 症状与范围

合成教学案例：image-worker 业务处理正常，但监控平台中近期 INFO 日志中断。
进程本地轮转后的文件仍持续增长，当前日志级别为 INFO。

## 诊断证据

案例设定为：采集器只监控轮转前的文件，没有跟随新的活动文件。
本地新文件有 INFO 和 ERROR，平台两者都缺失。合成观察标签如下：

```text
[S1] local_active_file: new INFO and ERROR records continue
[S2] monitoring_platform: no corresponding new INFO or ERROR records
[S3] collector: still follows old rotated file, new active file is not read
```

S1 与 S2 只把范围缩到本地写入之后；S3 才提供采集器未跟随新文件的具体设定。
若现实调查只有前两项，还不能排除传输失败、平台过滤、索引延迟或查询条件错误。

## 根因与适用边界

合成根因为日志采集路径和轮转行为不匹配，不是应用把阈值提高到 ERROR。
“没有日志”应先区分产生、写文件、采集和展示四个阶段。
在 ERROR 阈值对相关 logger 实际生效的前提下，新的 INFO 和 WARNING 会被过滤；
这与“本地仍有新 INFO、平台却没有”的证据形状不同。

## 建议验证

核对采集器文件匹配及轮转处理，分别发出 INFO 和 ERROR 观察端到端可见性。
比较事件时间与采集时间，确认当前查询的服务、实例和时间窗。
这些是待执行检查，没有实际调整采集器或修复平台。

## 与目标故障怎样区分

- 若新的 INFO 在本地也不存在，先查代码路径、输出位置和有效日志配置。
- 若只是旧文件里保留 INFO，不能证明当前日志阈值未生效。
- 若本地有新日志而平台没有，优先查下游链路；取得采集器证据后才能具体归因。
