"""发布和影响的边界：只能从可见事件建立关联，不能由相似文本或时间先后推断因果。"""

import json
from uuid import uuid4

import pytest

from services.agent.attribution import build_attribution
from services.agent.evidence_store import EvidenceStore
from services.agent.incident import IncidentContext
from services.agent.rca import build_rca_report
from services.agent.storage import connect


SHA = "a" * 40
PARENT = "b" * 40
START = "2026-12-16T04:01:00Z"
END = "2026-12-16T04:02:00Z"
DEPLOY = dict(timestamp="2026-12-16T04:00:00Z", service="order-service", environment="prod",
              event="deployment", status="success", deployment_id="D-1", release_id="R-1", sha=SHA)
REQUEST = dict(timestamp=START, service="order-service", environment="prod", event="request",
               request_id="r1", trace_id="t1", deployment_id="D-1", status=503)
SOURCE = "S-" + "1" * 32


def logs(*lines, source=SOURCE, key="E-log"):
    body = [f"[来源 ID: {source} | 文件: app.log | SHA-256: {'a' * 64} | 总行数: {len(lines)}]"]
    for i, line in enumerate(lines, start=1):
        body.append(f"{i:>6}: {line if isinstance(line, str) else json.dumps(line)}")
    return {"tool": "read_authorized_log", "args": {"source_id": source},
            "observation": "\n".join(body), "evidence_id": key}


def patch(sha=SHA, parent=PARENT):
    return {"tool": "git_show", "args": {"commit": sha[:7]}, "evidence_id": "E-git", "observation": (
        f"[git show {sha[:7]}]\ncommit {sha}\nparents {parent}\ncommitted 2026-11-01T15:00:00Z\n"
        "subject fix\n\ndiff --git a/src/db.py b/src/db.py\n--- a/src/db.py\n+++ b/src/db.py\n"
        "@@ -10 +10 @@\n-POOL = 10\n+POOL = 1"
    )}


def facts(report, heading=""):
    return "\n".join(text for text, _ in report.facts if not heading or text.startswith(f"【{heading}】"))


@pytest.mark.parametrize("different", [
    {"sha": SHA[:7]}, {"sha": "0" * 40}, {"sha": None}, {"service": None}, {"environment": "unknown"},
    {"timestamp": "2026-12-16 04:00:00"}, {"timestamp": "2026-12-16T04:02:00.001Z"},
    {"status": "failed"}, {"status": None}, {"status": "pending"}, {"result": "error"},
    {"event": "build"}, {"event": "deploy_started"}, {"level": "ERROR"},
])
def test_only_successful_deploys_with_full_scope_time_and_sha_can_join_a_diff(different):
    report = build_attribution([logs(DEPLOY | different), patch()], IncidentContext(ended_at=END))
    assert not facts(report, "部署记录")
    assert "仅靶场仓库记录" in facts(report, "变更 diff")
    assert "缺少可核对的成功部署记录" in "".join(report.gaps)


def test_context_commit_and_model_claims_cannot_prove_deployment_or_business_impact():
    scope = IncidentContext(release_id=SHA, deployment_id="D-1", impact="全部用户",
                            request_ids=["r1"], affected_components=["checkout"])
    evidence = [patch(), *[logs(DEPLOY, REQUEST) | {"tool": other}
                           for other in ("git_log", "get_evidence", "search_docs", "search_code", "draft_ticket")]]
    report = build_attribution(evidence, scope)
    assert "仅靶场仓库记录" in facts(report) and "全部用户" not in facts(report)
    assert not facts(report, "部署记录") and not facts(report, "影响范围")
    assert "无法估计影响" in "".join(report.gaps)
    assert build_attribution([], None).facts == []


def test_failed_queries_and_commit_history_leave_specific_gaps_without_claiming_a_release():
    failed = logs() | {"observation": "[错误] 授权日志读取失败"}
    missed = logs() | {"observation": "[未命中] 没有请求"}
    git = patch() | {"observation": "[错误] 仓库不存在"}
    history = patch() | {"tool": "git_log"}
    result = build_attribution([failed, missed, git, history], None)
    assert not result.facts
    assert all(any(marker in gap for gap in result.gaps) for marker in ("读取失败", "未命中", "Git 查询失败"))
    assert "缺少可核对的成功部署记录" in "".join(build_attribution([history], None).gaps)


def test_patch_requires_matching_returned_commit_and_real_hunk_and_repository():
    diff = patch()
    for bad in [patch("a" * 39 + "b"), diff | {"args": {"commit": "eeeeeee"}},
                diff | {"observation": diff["observation"].split("@@")[0]},
                diff | {"observation": "[错误] git 执行失败"}]:
        report = build_attribution([logs(DEPLOY), bad], None)
        assert "靶场仓库与部署 SHA 一致" not in facts(report)
        assert "有效代码 diff" in "".join(report.gaps)
    other = build_attribution([logs(DEPLOY | {"service": "billing"}), diff], None)
    assert "其他服务" in "".join(other.gaps) and "仅靶场仓库记录" in facts(other)
    report = build_attribution([logs(DEPLOY | {"previous_sha": "c" * 40}), diff], None)
    assert "单次提交" in facts(report) and "不能代表整次发布" in "".join(report.gaps)
    assert ("E-log", "E-git") in [tuple(ids) for _, ids in report.facts]


def test_only_the_recorded_release_pair_can_replace_the_single_commit_excerpt():
    previous = "c" * 40
    deploy = logs(DEPLOY | {"previous_sha": previous})
    snapshot = patch()
    diff = {
        "tool": "git_show", "args": {"commit": SHA, "previous_sha": previous}, "evidence_id": "E-range",
        "observation": f"[git diff {previous}..{SHA}]\ncommit {SHA}\nprevious {previous}\n"
                       "diff --git a/a b/a\n@@ -1 +1 @@\n-COUNT = 42\n+COUNT = 84\n"
                       "diff --git a/b b/b\n@@ -2,2 +2,2 @@\n-old\n+new",
    }
    release = build_attribution([deploy, diff, snapshot], None)
    text = facts(release, "变更 diff")
    assert f"{previous} → {SHA}" in text and "COUNT = 84" in text and "-old" in text and "POOL" not in text
    assert "单次提交" not in "".join(release.gaps) and ["E-log", "E-range"] in [ids for _, ids in release.facts]
    for bad in (
        diff | {"args": {"commit": SHA, "previous_sha": PARENT}},
        diff | {"args": {"commit": previous, "previous_sha": SHA}},
        diff | {"observation": diff["observation"].replace(f"previous {previous}", f"previous {PARENT}")},
        diff | {"observation": diff["observation"].split("@@")[0] + "@@ invalid @@\n+not-a-valid-change"},
        diff | {"observation": diff["observation"].split("-COUNT")[0] + "-COU\n... [已截断，共 4010 字符]"},
    ):
        report = build_attribution([deploy, bad], None)
        assert not facts(report, "变更 diff")
        assert f"previous_sha={previous}" in "".join(report.next_steps)
    for value in (None, PARENT):
        report = build_attribution([logs(DEPLOY | {"previous_sha": value}), diff], None)
        assert "仅靶场仓库记录" in facts(report, "变更 diff")
    same = build_attribution([logs(DEPLOY | {"previous_sha": SHA}), snapshot], None)
    assert "SHA 相同" in "".join(same.gaps) and "与部署 SHA 一致" not in facts(same)


@pytest.mark.parametrize("other", [
    {"environment": "staging"}, {"service": "billing"}, {"region": "west"}, {"cluster": None},
    {"namespace": "other"}, {"release_id": "wrong"}, {"deployment_id": "wrong"},
])
def test_mismatched_or_incomplete_scope_is_excluded(other):
    fields = dict(service="order-service", environment="prod", region="east", cluster="one",
                  namespace="sales", deployment_id="D-1", release_id="R-1")
    scope = IncidentContext(**fields)
    row = logs(DEPLOY | fields | other, REQUEST | fields | other)
    assert not facts(build_attribution([row], scope))


def test_time_window_is_inclusive_and_never_borrows_local_timezone():
    scope = IncidentContext(started_at=START, ended_at=END, release_id=SHA)
    events = logs(DEPLOY, REQUEST | {"timestamp": "2026-12-16T12:02:00+08:00", "request_id": "last"},
                  REQUEST | {"timestamp": "2026-12-16T04:00:59Z", "request_id": "early"},
                  REQUEST | {"timestamp": "2026-12-16T04:02:00.001Z", "request_id": "late"},
                  REQUEST | {"timestamp": "2026-12-16 04:01:01", "request_id": "naive"}, REQUEST)
    result = build_attribution([events], scope)
    timeline = facts(result, "业务时间线")
    assert "窗口前" in facts(result, "部署记录")
    assert timeline.index("原文件第 6 行") < timeline.index("原文件第 2 行")
    assert all(marker not in timeline for marker in ("early", "late", "naive"))
    assert "无时区" in "".join(result.gaps)
    legacy = build_attribution([events], None)
    assert "时区未知" in facts(legacy, "业务时间线")


def test_request_trace_one_hop_is_exact_scoped_and_deduplicates_overlapping_reads():
    lines = logs(
        f"{START} service=order-service env=prod trace_id=t1 result=timeout component=inventory",
        f"{START} service=order-service env=prod requestId=r1 traceId=t1 status_code=504",
        REQUEST | {"status": 200}, REQUEST | {"request_id": "r10", "trace_id": "t10"},
        f'{START} service=order-service env=prod message="request_id=r1 trace_id=t1" status=500',
        f"{START} service=order-service env=dev trace_id=t1 result=timeout",
    )
    repeated = lines | {"evidence_id": "E-again"}
    report = build_attribution([lines, repeated], IncidentContext(request_ids=["r1", "not-found"]))
    impact = facts(report, "影响范围")
    assert "3 条业务记录，2 条含异常信号" in impact
    assert "去重请求 1 个，其中 1 个出现过异常" in impact and "inventory" in impact
    assert "r1 ↔ t1" in facts(report, "请求与 Trace")
    assert "r10" not in facts(report) and "dev" not in facts(report)
    assert "未精确命中" in "".join(report.gaps) and "全量分母" in "".join(report.gaps)
    assert all(ids == ["E-log"] for _, ids in report.facts)


def test_reverse_link_to_request_requires_both_ids_on_the_same_line():
    only_request = REQUEST | {"trace_id": None}
    only_trace = REQUEST | {"request_id": None}
    scope = IncidentContext(trace_ids=["t1"])
    report = build_attribution([logs(only_request, only_trace)], scope)
    assert not facts(report, "请求与 Trace") and "无请求 ID" in facts(report, "影响范围")
    linked = build_attribution([logs(only_request, only_trace, REQUEST)], scope)
    assert "3 条业务记录" in facts(linked, "影响范围")
    narrowed = build_attribution([logs(REQUEST, REQUEST | {"trace_id": "other"})],
                                 IncidentContext(request_ids=["r1"], trace_ids=["t1"]))
    assert "other" not in facts(narrowed)


def test_ambiguous_or_conflicting_one_hop_does_not_expand_the_impact_sample():
    trace_only = REQUEST | {"request_id": None, "event": "downstream"}
    request_only = REQUEST | {"trace_id": None, "event": "upstream"}
    for scope, conflict, extra in (
        (IncidentContext(request_ids=["r1"]), REQUEST | {"request_id": "r2"}, trace_only),
        (IncidentContext(request_ids=["r1"], deployment_id="D-1"),
         REQUEST | {"request_id": "r2", "deployment_id": "D-2"}, trace_only | {"deployment_id": None}),
        (IncidentContext(trace_ids=["t1"]), REQUEST | {"trace_id": "t2"}, request_only),
        (IncidentContext(trace_ids=["t1"]), REQUEST, request_only | {"deployment_id": "D-2"}),
        (IncidentContext(request_ids=["r1"]), REQUEST | {"deployment_id": "D-2"},
         trace_only | {"deployment_id": None}),
        (IncidentContext(trace_ids=["t1"]), REQUEST | {"release_id": "R-2"}, request_only | {"release_id": "R-1"}),
    ):
        result = build_attribution([logs(REQUEST, conflict, extra)], scope)
        assert extra["event"] not in facts(result, "业务时间线")
        assert "无法唯一关联" in "".join(result.gaps)


def test_cross_source_association_keeps_the_link_and_the_symptom_as_distinct_evidence():
    inbound = logs(REQUEST | {"status": 200})
    downstream = logs(REQUEST | {"request_id": None, "component": "inventory", "result": "timeout"},
                      source="S-" + "2" * 32, key="E-downstream")
    context = IncidentContext(request_ids=["r1"], affected_components=["inventory", "cache"])
    report = build_attribution([inbound, downstream], context)
    text = facts(report, "影响范围")
    assert "去重请求 1 个，其中 0 个出现过异常" in text and "1 条异常无请求 ID" in text
    assert f"首次异常 {START}" in text and f"末次异常 {START}" in text and "inventory" in text
    assert "cache" not in text and "相关组件未在异常记录" in "".join(report.gaps)
    assert any("通过同行 ID 关联" in text and ids == ["E-downstream", "E-log"] for text, ids in report.facts)
    assert any("【影响范围】" in text and ids == ["E-log", "E-downstream"] for text, ids in report.facts)


def test_release_filter_does_not_hide_ambiguous_deployment_id_reuse():
    rollback = DEPLOY | {"event": "rollback", "sha": PARENT, "release_id": "R-2", "timestamp": START}
    result = build_attribution([logs(DEPLOY, rollback, REQUEST)], IncidentContext(release_id="R-1"))
    assert PARENT not in facts(result, "部署记录") and SHA in facts(result, "部署记录")
    assert "请求日志与部署编号或 SHA 对应" not in facts(result)
    assert "唯一对应部署" in "".join(result.gaps)


@pytest.mark.parametrize(("when", "relation"), [
    ("2026-12-16T03:59:59.999Z", "早于此次变更"),
    ("2026-12-16T12:00:00+08:00", "先后未知"),
    (START, "晚于此次变更"),
])
def test_anomaly_order_is_cited_across_sources_and_ignores_other_site_clocks(when, relation):
    source = "S-" + "2" * 32
    noise = REQUEST | {"timestamp": "2026-12-16T03:00:00Z", "environment": "test"}
    business = logs(noise, REQUEST | {"timestamp": when, "deployment_id": None}, source=source, key="E-symptom")
    report = build_attribution([logs(DEPLOY), business], None)
    deploy = next((text, ids) for text, ids in report.facts if text.startswith("【部署记录】"))
    assert relation in deploy[0] and deploy[1] == ["E-log", "E-symptom"]
    assert ("增量影响" in "".join(report.gaps)) == relation.startswith("早于")
    assert "请求日志与部署编号或 SHA 对应" not in facts(report)


def test_explicit_deployment_outcomes_and_failure_contradictions():
    deployed = DEPLOY | {"status": None, "success": True}
    assert SHA in facts(build_attribution([logs(deployed)], None), "部署记录")
    for state in ({"success": False}, {"success": "pending"}, {"success": True, "result": "failed"},
                  {"sha": int("1" * 40)}, {"http_status": 500}):
        assert not facts(build_attribution([logs(DEPLOY | state)], None), "部署记录")
    build = logs(DEPLOY | {"event": "build_failed", "status": "failed"})
    assert not facts(build_attribution([build], None))


def test_rollbacks_and_inconsistent_identity_do_not_claim_a_version_by_time():
    rollback = DEPLOY | {"event": "rollback", "sha": PARENT, "timestamp": START}
    report = build_attribution([logs(DEPLOY, rollback, REQUEST)], None)
    assert "多个部署 SHA" in "".join(report.gaps)
    assert "唯一对应部署" in "".join(report.gaps)
    for mismatch in [{"sha": PARENT}, {"region": "east"}, {"deployment_id": None}, {"deployment_id": "D-10"},
                     {"timestamp": "2026-12-16T03:59:59Z"}]:
        result = build_attribution([logs(DEPLOY, REQUEST | mismatch)], None)
        assert "请求日志与部署编号或 SHA 对应" not in facts(result)
    result = build_attribution([logs(DEPLOY, rollback, REQUEST | {"sha": PARENT})], None)
    assert f"对应：{PARENT}" in facts(result)


def test_invalid_rows_truncation_and_untrusted_headers_do_not_create_associations():
    malformed = [
        '{"timestamp":"2026-12-16T04:01:00Z","request_id":"r1","requestId":"r2"}',
        f"{START} request_id=r1 request_id=r2",
        f"{START} request_id=r1 result=\"broken", "{incomplete", {"timestamp": "not-a-time", "trace_id": "t1"},
        REQUEST | {"trace_id": ["list"]}, REQUEST | {"timestamp": "0001-01-01T00:00:00+08:00"},
        REQUEST | {"request_id": "0" * 201}, REQUEST | {"request_id": "x\nfoo"},
    ]
    row = logs(*malformed, REQUEST)
    row["observation"] += "\n... [已截断，共 4100 字符，只显示前 4000 字符]"
    other = logs(REQUEST) | {"args": {"source_id": "S-" + "2" * 32}}
    bad = logs(REQUEST) | {"observation": "[错误] 读取失败\n" + logs(REQUEST)["observation"]}
    report = build_attribution([row, other, bad], None)
    assert not report.facts and "截断" in "".join(report.gaps)
    complete = logs(REQUEST)
    complete["observation"] += "\n... [已截断，共 2 行，只显示前 1 行]"
    assert "r1" in facts(build_attribution([complete], None))
    for invalid in (logs(REQUEST) | {"args": []}, logs(REQUEST) | {"observation":
                    logs(REQUEST)["observation"].replace("     1: ", "     2: ")}, patch() | {"args": []}):
        assert not build_attribution([invalid], None).facts


def test_legacy_lab_has_its_own_clock_and_is_never_mixed_with_authorized_data():
    legacy = {"tool": "read_log", "args": {}, "evidence_id": "E-lab", "observation":
              "[来源: order-service.log | 共 2 行]\n2026-11-08 15:00:11 ERROR order-service.db acquire timeout\n"
              "2026-11-08 14:59:01 INFO order-service order created"}
    report = build_attribution([legacy], None)
    timeline = facts(report, "业务时间线")
    assert timeline.index("14:59:01") < timeline.index("15:00:11")
    assert "时区未知" in timeline and "靶场" in "".join(report.gaps)
    assert "order-service.db" not in facts(build_attribution([legacy, logs(REQUEST)], None))


def test_report_projection_preserves_citation_closure_and_old_turn_boundaries(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    ident, first, later, foreign = [str(uuid4()) for _ in range(4)]
    store = EvidenceStore()
    store.start(ident, first, "初查", {"service": "order-service"})
    log = logs(DEPLOY)
    original = store.capture(first, "call", log["tool"], log["args"], log["observation"])
    store.start(foreign, foreign, "其他调查")
    diff = patch()
    store.capture(foreign, "secret", diff["tool"], diff["args"], diff["observation"])
    store.start(ident, later, "补查")
    for i in range(52):
        row = logs(REQUEST | {"request_id": f"req-{i}"}, source=f"S-{i + 100:032x}")
        store.capture(later, str(i), row["tool"], row["args"], row["observation"])
    store.capture(later, "diff", diff["tool"], diff["args"], diff["observation"])
    with connect() as db:
        db.execute("CREATE TABLE investigation_turns (sequence INTEGER PRIMARY KEY, investigation_id TEXT, "
                   "turn_id TEXT, messages TEXT)")
        answer = "后来才发现 " + original["evidence_id"]
        db.execute("INSERT INTO investigation_turns VALUES (1,?,?,?)", (
            ident, later, json.dumps([{"role": "assistant", "content": answer}])))
    old = build_rca_report(ident, first)
    assert not old.latest_answer and not any("diff】" in a.text for a in old.assertions)
    assert [ref.evidence_id for ref in old.evidence] == [original["evidence_id"]]
    report = build_rca_report(ident)
    assert len(report.evidence) == 50 and report.latest_answer == answer
    assert original["evidence_id"] in report.assertions[-1].evidence_ids
    assert len(report.assertions) <= 60 and "首尾各 8 条" in "".join(report.gaps)
    assert "最近 20 次" in "".join(report.gaps)
    assert any("20 条业务记录" in a.text for a in report.assertions)
    for assertion in report.assertions:
        assert len(assertion.evidence_ids) <= 20
        assert set(assertion.evidence_ids) <= {ref.evidence_id for ref in report.evidence}
