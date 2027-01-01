"""将同一调查的日志和补丁投影成有出处的发布、请求与影响事实。读取报告不访问 Git 或模型。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
import re

from .incident import IncidentContext
from .log_events import LogEvent, full_sha, log_events


@dataclass
class Attribution:
    facts: list[tuple[str, list[str]]] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)

    def add(self, heading: str, body: str, *ids: str) -> None:
        text = f"【{heading}】{body}"
        if len(text) > 2400:
            text = text[:2390] + "…（摘要截断）"
        self.facts.append((text, list(dict.fromkeys(ids))))


@dataclass(frozen=True)
class _Patch:
    sha: str
    parent: str
    previous: str
    excerpt: str
    evidence_id: str


def _patch(row: dict) -> _Patch | None:
    """回放时核对请求和返回的两端，避免把反向补丁或其他基线当作上线差异。"""
    lines = row["observation"].splitlines()
    args = row["args"]
    if not isinstance(args, dict):
        return None
    commit = args.get("commit")
    if (not isinstance(commit, str) or not re.fullmatch("[a-fA-F0-9]{4,40}", commit)
            or len(lines) < 3 or not lines[1].startswith("commit ")):
        return None
    sha = full_sha(lines[1][7:])
    if not sha.startswith(commit.lower()):
        return None
    previous = parent = ""
    if args.get("previous_sha") is not None:
        previous = full_sha(args["previous_sha"])
        if (not previous or previous == sha or sha != full_sha(commit)
                or lines[0] != f"[git diff {previous}..{sha}]" or lines[2] != f"previous {previous}"):
            return None
    elif lines[0] == f"[git show {commit}]" and lines[2].startswith("parents "):
        parent = full_sha(lines[2][8:])
    else:
        return None

    truncated = lines[-1].startswith("... [已截断")
    if truncated and " 字符" in lines[-1]:
        lines = lines[:-2]  # 最后一行可能只剩半个配置值。
    path = hunk = ""
    excerpts: list[list[str]] = []
    for line in lines[3:]:
        if line.startswith("diff --git "):
            path, hunk = line[11:][:240], ""
        elif path and re.match(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@", line):
            hunk = line[:120]
        elif path and hunk and line.startswith(("+", "-")):
            if not excerpts or excerpts[-1][:2] != [path, hunk]:
                if len(excerpts) == 3:
                    break
                excerpts.append([path, hunk])
            if len(excerpts[-1]) < 6:
                excerpts[-1].append(line if len(line) <= 180 else line[:179] + "…")
            if sum(len(text) for block in excerpts for text in block) >= 1500:
                break
    if not excerpts:
        return None
    excerpt = "\n".join(text for block in excerpts for text in block)
    if truncated:
        excerpt += "\n（原补丁已截断）"
    return _Patch(sha, parent, previous, excerpt, row["evidence_id"])


def _scope(event: LogEvent) -> str:
    service, env, *locations = event.scope
    parts = [service or "服务未知", env or "环境未知"]
    parts.extend(f"{k}={v}" for k, v in zip(("region", "cluster", "namespace"), locations) if v)
    return " / ".join(parts)


def _details(event: LogEvent, keys: tuple[str, ...]) -> str:
    return " ".join(f"{key}={event.data[key]}" for key in keys if key in event.data)


def _matches_release(event: LogEvent, context: IncidentContext) -> bool:
    """有冲突的版本单独提示，不能将同窗不同批次合并。缺字段的请求仍可作为症状样本。"""
    for key in ("deployment_id", "release_id"):
        expected, actual = getattr(context, key), event.data.get(key)
        if not expected or expected == "unknown":
            continue
        if key == "release_id" and full_sha(expected) and event.data.get("sha"):
            if full_sha(event.data["sha"]) != full_sha(expected):
                return False
        elif (event.deployment or actual) and actual != expected:
            return False
    return True


def _select(events: list[LogEvent], context: IncidentContext, report: Attribution) -> tuple[list[LogEvent], list[LogEvent]]:
    deployments, business = [], []
    unscoped = no_zone = wrong_version = False
    required = {key: getattr(context, key) for key in ("service", "environment", "region", "cluster", "namespace")
                if getattr(context, key) not in (None, "unknown")}
    for event in events:
        if any(event.data.get(key) != expected for key, expected in required.items()):
            unscoped = True
            continue
        if event.at.tzinfo is None:
            no_zone = True
            if context.started_at or context.ended_at or event.deployment:
                continue
        if context.ended_at and event.at > context.ended_at:
            continue
        if not event.deployment and context.started_at and event.at < context.started_at:
            continue
        # 先保留同现场的其他批次。按用户声明过滤后再检查唯一性，会掩盖复用的部署编号或 Trace。
        if event.deployment:
            deployments.append(event)
        else:
            business.append(event)
        if not _matches_release(event, context):
            wrong_version = True
    if unscoped:
        report.gaps.append("部分日志缺少指定的服务、环境或部署位置，或与调查范围不一致，已排除。")
    if no_zone:
        report.gaps.append("无时区的日志只可按原时钟排列；有故障窗口时已排除，不能用来匹配部署。")
    if wrong_version:
        report.gaps.append("日志中的发布版本或部署编号与声明不符或缺失，相关记录未并入目标发布。")
    if context.labels:
        report.gaps.append("自定义查询标签未参与样本筛选，需另行核对。")
    deployments.sort(key=lambda event: event.at)
    business.sort(key=lambda event: (event.at.tzinfo is None, event.at))
    return deployments, business


def _correlate(events: list[LogEvent], context: IncidentContext, report: Attribution) -> list[LogEvent]:
    """限定同一现场内的一跳关联。只用原文同一行出现的两个完整标识，不用子串或邻近时间。"""
    requests, traces = set(context.request_ids), set(context.trace_ids)
    by_request, by_trace = defaultdict(list), defaultdict(list)
    for event in events:
        req, trace = event.data.get("request_id"), event.data.get("trace_id")
        if not req or not trace or not all(event.scope[:2]) or event.at.tzinfo is None:
            continue
        by_request[event.scope, req].append(event)
        by_trace[event.scope, trace].append(event)
    selected = []
    pairs = {}
    ambiguous = False
    for event in events:
        if not _matches_release(event, context):
            continue
        req, trace = event.data.get("request_id"), event.data.get("trace_id")
        if (requests and req and req not in requests) or (traces and trace and trace not in traces):
            continue
        if (requests or traces) and req not in requests and trace not in traces:
            if event.at.tzinfo is None:
                continue
            bridges = by_request[event.scope, req] if req else by_trace[event.scope, trace]
            opposite = "trace_id" if req else "request_id"
            neighbors = {row.data[opposite] for row in bridges}
            if not neighbors & (traces if req else requests):
                continue
            # 同一对 ID 的重试可能落在不同批次。只检查第一条会让结果依赖日志的排列顺序。
            if len(neighbors) != 1 or any(not _matches_release(row, context) for row in bridges) or any(
                len({row.data[key] for row in [event, *bridges] if key in row.data}) > 1
                for key in ("deployment_id", "release_id", "sha")
            ):
                ambiguous = True
                continue
            event = replace(event, linked_by=bridges[0].evidence_id)
        selected.append(event)
        if req and trace:
            pairs.setdefault((event.scope, req, trace), event)
    for (_, req, trace), event in list(pairs.items())[:4]:
        report.add("请求与 Trace", f"{_scope(event)} · {req} ↔ {trace}（同一行）{event.position}", event.evidence_id)
    if len(pairs) > 4:
        report.gaps.append(f"共见 {len(pairs)} 组请求与 Trace 同行记录，仅列前 4 组。")
    if ambiguous:
        report.gaps.append("同一标识对应多个请求或 Trace，或版本信息冲突，已排除无法唯一关联的单标识记录。")
    if (requests - {event.data.get("request_id") for event in selected}
            or traces - {event.data.get("trace_id") for event in selected}):
        report.gaps.append("部分指定请求或 Trace ID 在范围内未精确命中，不能据此排除故障。")
    if not pairs and (requests or traces or selected):
        report.gaps.append("缺少请求 ID 与 Trace ID 同行记录，无法核对链路对应关系。")
        report.next_steps.append("补查包含 request_id 和 trace_id 的入口日志，再按完整标识回查调用链。")
    return selected


def _identity_matches(deploy: LogEvent, event: LogEvent) -> bool:
    if event.at.tzinfo is None or event.scope != deploy.scope or event.at < deploy.at:
        return False
    # release_id 可能跨批次复用；时序和版本别名都不足以绑定一个请求。
    if not event.data.get("deployment_id") and not event.data.get("sha"):
        return False
    if event.data.get("sha") and full_sha(event.data["sha"]) != full_sha(deploy.data["sha"]):
        return False
    return all(not event.data.get(key) or deploy.data.get(key) == event.data[key]
               for key in ("deployment_id", "release_id"))


def _deployment_fact(deploy: LogEvent, first_error: LogEvent | None,
                     context: IncidentContext, report: Attribution) -> None:
    """保留反例：样本出现异常的时间可能比被调查的发布更早。"""
    sha = full_sha(deploy.data["sha"])
    previous = full_sha(deploy.data.get("previous_sha"))
    before = "（窗口前）" if context.started_at and deploy.at < context.started_at else ""
    identity = _details(deploy, ("event", "deployment_id", "release_id"))
    version = f"{previous} → {sha}" if previous else sha
    body = f"{deploy.time}{before} · {_scope(deploy)} · {identity}{deploy.position}\nSHA {version}"
    ids = [deploy.evidence_id]
    if first_error:
        if first_error.at < deploy.at:
            relation = "早于此次变更"
            report.gaps.append("同一现场已有异常早于部署或回滚，需区分既有异常和变更引入的增量影响。")
        elif first_error.at == deploy.at:
            relation = "与此次变更时间戳相同，先后未知"
        else:
            relation = "晚于此次变更"
        body += f"\n同范围样本的首次异常：{first_error.time}，{relation}。"
        ids.extend(first_error.references)
    report.add("部署记录", body, *ids)


def _releases(deployments: list[LogEvent], events: list[LogEvent], patches: dict[tuple[str, str], _Patch],
              context: IncidentContext, report: Attribution) -> None:
    candidates = [d for d in deployments if d.deployed and all(d.scope[:2]) and full_sha(d.data.get("sha"))]
    verified = [d for d in candidates if _matches_release(d, context)]
    if len(candidates) < len(deployments):
        report.gaps.append("部分部署记录缺少成功状态、服务、环境或完整 SHA，不作为已发布版本。")
    if not verified:
        report.gaps.append("缺少可核对的成功部署记录。用户填写的版本、Git 提交和时间接近都不能证明上线。")
        report.next_steps.append("补查部署或回滚记录，核对服务、环境、带时区的生效时间、部署编号和完整 SHA。")
    if len(verified) > 4:
        report.gaps.append("部署记录超过 4 条，仅展示最近 4 条，需核对滚动发布和回滚。")
    if len({full_sha(d.data["sha"]) for d in verified}) > 1:
        report.gaps.append("同一调查可见多个部署 SHA，不能将全部请求归于最近一次发布。")
    first_errors = {}
    for event in events:
        if event.error and event.at.tzinfo:
            first_errors.setdefault(event.scope, event)
    matched = False
    for deploy in verified[-4:]:
        _deployment_fact(deploy, first_errors.get(deploy.scope), context, report)
        sha = full_sha(deploy.data["sha"])
        previous = full_sha(deploy.data.get("previous_sha"))
        # 唯一已接入的 Git 仓库属于靶场 order-service；其他服务不可套用同名提交。
        if deploy.data["service"] != "order-service":
            report.gaps.append("当前 Git 工具只连接 order-service 靶场，其他服务需另行核对对应仓库。")
            continue
        if previous == sha:
            report.gaps.append("上版与本次部署 SHA 相同，需核对配置、镜像和实例差异。")
            continue
        patch = patches.get((sha, previous)) or patches.get((sha, ""))
        if previous and (not patch or previous not in (patch.previous, patch.parent)):
            report.next_steps.append(f"用 git_show 核对 {sha}，传入 previous_sha={previous} 对比发布前后差异。")
        if patch:
            matched = True
            if previous and previous in (patch.previous, patch.parent):
                baseline = f"记录的上版 {previous} → {sha}"
            else:
                baseline = f"{sha} 的单次提交"
                report.gaps.append("上版部署 SHA 未知或与父提交不一致，单次提交 diff 不能代表整次发布。")
            report.add("变更 diff", f"靶场仓库与部署 SHA 一致 · {baseline}（节选）\n{patch.excerpt}",
                       deploy.evidence_id, patch.evidence_id)
        else:
            report.gaps.append("未取得与部署 SHA 一致的有效代码 diff。")
            if not previous:
                report.next_steps.append(f"用 git_show 核对 {sha} 的变更行及父提交；未命中时检查部署仓库。")
    if not matched and patches:
        patch = next(reversed(patches.values()))
        version = f"{patch.previous} → {patch.sha}" if patch.previous else patch.sha
        report.add("变更 diff", f"仅靶场仓库记录，未匹配部署 · {version}（节选）\n{patch.excerpt}", patch.evidence_id)

    if verified:
        _bind_requests(candidates, events, context, report)
        report.next_steps.append("核对异常请求实际命中的实例与版本，比较同负载下新旧版本或回滚前后的表现。")


def _bind_requests(candidates: list[LogEvent], events: list[LogEvent],
                   context: IncidentContext, report: Attribution) -> None:
    bindings = {}
    unbound = 0
    for event in events:
        if not (event.data.get("request_id") or event.data.get("trace_id")):
            continue
        targets = [deploy for deploy in candidates if _identity_matches(deploy, event)]
        if len(targets) != 1 or not _matches_release(targets[0], context):
            unbound += 1
            continue
        deploy = targets[0]
        key = (deploy.evidence_id, deploy.line, event.data.get("request_id"), event.data.get("trace_id"))
        bindings.setdefault(key, (deploy, event))
    for deploy, event in list(bindings.values())[:4]:
        report.add("部署记录", f"{event.time} · {_scope(event)} · {_details(event, ('request_id', 'trace_id', 'deployment_id'))}"
                   f"{event.position} · 请求日志与部署编号或 SHA 对应：{full_sha(deploy.data['sha'])}，仍需验证因果。",
                   deploy.evidence_id, *event.references)
    if len(bindings) > 4:
        report.gaps.append(f"共见 {len(bindings)} 组请求或 Trace 与部署的对应关系，仅列前 4 组。")
    if not bindings:
        report.gaps.append("未找到能唯一对应部署的请求。仅凭发生顺序无法确定请求命中了哪个版本。")
    elif unbound:
        report.gaps.append(f"另有 {unbound} 条带请求或 Trace ID 的记录无法唯一对应部署，未计入版本关联。")


def _impact(events: list[LogEvent], context: IncidentContext, report: Attribution) -> None:
    groups = defaultdict(list)
    for event in events:
        groups[(event.scope, event.at.tzinfo is None)].append(event)
    for sample in list(groups.values())[:4]:
        requests = {e.data["request_id"] for e in sample if "request_id" in e.data}
        errors = [e for e in sample if e.error]
        failed = {e.data["request_id"] for e in errors if "request_id" in e.data}
        traces = {e.data["trace_id"] for e in sample if "trace_id" in e.data}
        components = sorted({e.data[key] for e in errors for key in ("component", "route") if key in e.data})
        description = f"{_scope(sample[0])} · {len(sample)} 条业务记录，{len(errors)} 条含异常信号"
        if sample[0].at.tzinfo is None:
            description += "（时区未知）"
        if requests:
            description += f" · 去重请求 {len(requests)} 个，其中 {len(failed)} 个出现过异常"
        else:
            description += " · 无请求 ID，受影响请求数未知"
        if traces:
            description += f" · 去重 Trace {len(traces)} 个"
        description += f"\n样本时间 {sample[0].time} 至 {sample[-1].time}"
        if errors:
            description += f"\n首次异常 {errors[0].time}，末次异常 {errors[-1].time}"
            missing = sum("request_id" not in e.data for e in errors)
            if missing:
                description += f"\n{missing} 条异常无请求 ID，未计入异常请求数"
        if components:
            description += "\n异常记录涉及 " + "、".join(components[:4])
            if len(components) > 4:
                description += f"等 {len(components)} 项"
        report.add("影响范围", description, *(e.evidence_id for e in sample))
    if not events:
        report.gaps.append("没有符合范围的带时间业务日志，无法估计影响。")
    else:
        report.gaps.append("仅统计已返回的日志样本，异常记录可包含重试。缺少全量分母，无法推算错误率或受影响用户数。")
        if context.request_ids or context.trace_ids:
            report.gaps.append("样本已按指定的请求或 Trace 筛选，未覆盖其他请求。")
        if set(context.affected_components) - {e.data.get("component") for e in events if e.error}:
            report.gaps.append("部分声明的相关组件未在异常记录的 component 字段中命中，影响仍待核对。")
    report.next_steps.append("按相同时间窗、服务和环境核对请求总量、失败量及去重用户数，排查其他区域是否受影响。")
    if len(groups) > 4:
        report.gaps.append("现场范围超过 4 组，仅列出前 4 组样本统计。")
    if len(events) > 16:
        report.gaps.append(f"业务时间线共 {len(events)} 条，仅展示首尾各 8 条；统计使用全部入选样本。")
        events = events[:8] + events[-8:]
    for event in events:
        details = _details(event, ("event", "level", "component", "route", "status", "http_status", "result",
                                   "request_id", "trace_id", "deployment_id", "release_id", "sha"))
        linked = " · 通过同行 ID 关联" if event.linked_by else ""
        report.add("业务时间线", f"{event.time} · {_scope(event)}\n{details}{event.position}{linked}", *event.references)


def build_attribution(rows: list[dict], context: IncidentContext | None, *,
                      source_ids: Sequence[str] = ()) -> Attribution:
    """传入已按调查和轮次裁剪的原文，不读取追加的文件，也不采信模型摘要、工具参数或历史案例。"""
    context = context or IncidentContext()
    report = Attribution()
    authorized = source_ids or any(r["tool"] == "read_authorized_log" for r in rows)
    tool = "read_authorized_log" if authorized else "read_log"
    logs = [row for row in rows if row["tool"] == tool]
    git = [row for row in rows if row["tool"] == "git_show"]
    if not (source_ids or logs or git or any(row["tool"] == "git_log" for row in rows)
            or context.release_id or context.deployment_id or context.request_ids
            or context.trace_ids or context.impact or context.affected_components):
        return report
    # 每条事实至多引用 20 个 ID，统计必须能回查到所有输入。
    if len(logs) > 20:
        report.gaps.append("日志取证超过 20 次，归因仅使用最近 20 次返回的片段。")
    if logs and tool == "read_log":
        report.gaps.append("日志来自内置靶场，不能据此认定生产环境影响。")
    logs = logs[-20:]
    queried = {row["args"]["source_id"] for row in logs
               if isinstance(row["args"], dict) and isinstance(row["args"].get("source_id"), str)}
    if missing := set(source_ids) - queried:
        report.gaps.append(f"有 {len(missing)} 个授权来源在归因范围内没有查询记录，未使用靶场日志补充。")
        report.next_steps.append("用 read_authorized_log 分别补查未覆盖的授权来源，注意窗口前的部署记录。")
    if any(row["observation"].lstrip().startswith("[错误]") for row in logs):
        report.gaps.append("部分日志读取失败，需检查来源和查询条件，不能据此排除请求异常。")
    if any(row["observation"].lstrip().startswith(("[未命中]", "[无日志")) for row in logs):
        report.gaps.append("部分日志查询未命中，请核对时间窗与完整 ID。")
    if any(row["observation"].lstrip().startswith("[错误]") for row in git):
        report.gaps.append("部分 Git 查询失败，请先核对独立靶场仓库和提交身份，避免重复相同调用。")
    events, truncated, skipped = log_events(logs)
    if truncated or skipped:
        report.gaps.append("日志存在截断或无法解析的行，只有完整、可定位的业务事件参与归因。")
    deployments, business = _select(events, context, report)
    selected = _correlate(business, context, report)
    patches = {(patch.sha, patch.previous): patch for row in git if (patch := _patch(row))}
    _releases(deployments, selected, patches, context, report)
    _impact(selected, context, report)
    report.gaps = list(dict.fromkeys(report.gaps))
    report.next_steps = list(dict.fromkeys(report.next_steps))
    return report
