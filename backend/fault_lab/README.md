# 故障靶场 · v0.6 验收集

当前为 **8 个场景**。每个 YAML 保存症状、合成日志路径、故障提交、标准根因、源码与日志
定位证据、修复建议、预期调查路径和复现范围。**W7 保留扩充到 15 个的目标，尚需新增 7 个**；
优先增加多步排查、干扰日志和必须查文档才能区分的案例，继续要求稳定标准答案和可重跑证据。

## 场景与决定性证据

| 场景 | 故障提交 | 标准根因与验证 |
|---|---|---|
| 01 高峰期下单超时 | `783f100` | `db.POOL_MAX` 从10降为1；固定已有1个连接占用，池为1时取连接超时、恢复10时成功。 |
| 02 促销订单零金额 | `976fe85` | 商品3折扣变成0；同一价格与数量，故障/父版本总价分别为0/7.92。 |
| 03 下单挂起 | `98e6bb8` | `insert_order` 用 `while True` 吞掉异常后无界重试且无退避；观察3次失败后由回放观察器终止，源码核对无界条件。 |
| 04 日志近乎空白 | `3ad531f` | `logging.basicConfig` 从INFO改成ERROR；解析配置并用独立Logger验证INFO被过滤。 |
| 05 有库存却拒单 | `1dd632f` | `stock >= qty` 时拒绝；库存大于、等于、小于数量三种输入均与父版本相反。 |
| 06 缓存零值回退 | `6006fe7` | `lookup(...) or BASE_PRICES[...]` 混淆0.0与None；两者都得到99.0，正常正数12.0保留。 |
| 07 库存下游提前超时 | `7f5ea33` | 库存调用预算从0.5秒降为0.05秒；固定200ms响应，50ms预算失败、500ms成功，10ms响应可成功。 |
| 08 价格缓存迟迟不过期 | `10ffdda` | `TTL=30000.0` 直接加到秒级时钟，误把毫秒当秒；60秒后仍命中，父版本30秒时过期。 |

01–05保留原有历史合成日志，不声称是当前累计故障版本的完整HTTP运行记录。
06–08是明确标注的隔离回放。07的响应耗时由确定性transport输入，未访问真实网络或连接池；
08使用固定时钟，未执行订单请求。超时或缺日志本身不足以确认根因，必须结合配置、源码、
提交及对照结果。标准答案描述注入机制，不证明某个真实部署发生了同一故障。

## 恢复独立Git仓库

`order-service/` 仍由独立仓库管理、被主仓库忽略。
[Git bundle](fixtures/order-service.bundle)保存8个场景需要的全部历史及当前源码，
不包含本机Git配置、未跟踪文档或运行数据。在 `backend/` 执行；目标目录须尚不存在：

```bash
git clone fault_lab/fixtures/order-service.bundle fault_lab/order-service
.venv/bin/python -m experiments.check_fault_scenarios
```

已有靶场无需再次克隆。要在临时目录验证而不改动现有工作区：

```bash
fixture_dir=$(mktemp -d)
git clone fault_lab/fixtures/order-service.bundle "$fixture_dir/order-service"
.venv/bin/python -m experiments.check_fault_scenarios --repo "$fixture_dir/order-service"
```

当前bundle的HEAD为 `10ffdda843a340a7f257271bb6ac6e2265eb848c`。
新增健康库存函数基线提交为 `ee3ca4e`，之后的两次故障提交分别只改超时预算和TTL。
更新靶场后，在确认历史仅含合成源码时重新导出：

```bash
git -C fault_lab/order-service bundle create ../fixtures/order-service.bundle main
```

## 检查范围

`check_fault_scenarios` 检查必填材料、故障提交快照、当前源码、日志线索与隔离机制；
07/08日志还须逐字匹配回放结果。03不会实际无限运行，04不导入HTTP入口，DB初始化仅在内存中。
结果可保存为JSON：

```bash
.venv/bin/python -m experiments.check_fault_scenarios --output experiments/evidence/v0.6/fault-scenarios.json
.venv/bin/python -m pytest -q tests/test_fault_scenarios.py tests/test_baseline_report.py
```

测试从bundle恢复仓库后执行，覆盖新增场景的 `read_log → search_code → git_show` 证据可达性；
删除日志、根因或提交，以及篡改日志超时值都会使验收失败。
[本次回放结果](../experiments/evidence/v0.6/fault-scenarios.json)为8/8通过，
代表材料与机制检查通过。真实模型根因命中率、证据语义评分和成本对照在后续评测中单独记录。
现有 `eval/run_baseline.py` 仍按答案含提交hash作启发式初判，分母已随场景数变化，缺结果显式标出；
含有hash不能保证解释正确。该旧脚本会自动批准写工具，本次没有运行它。
