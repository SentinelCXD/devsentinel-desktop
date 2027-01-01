import assert from 'node:assert/strict';
import test from 'node:test';
import { prepareHandoff } from '../src/handoff.ts';
import { createHandoffFile } from '../src/handoffExport.ts';
import type { Evidence, Knowledge, RCAAssertion, RCAReport, RunState } from '../src/knowledge.ts';

const target = { investigationId: 'case-1', runId: 'turn-2', question: '订单报错\nPRIVATE_PASTED_LOG' };
const generated = '2027-01-01T06:30:01.101112+00:00';

function fact(text: string, ...evidence_ids: string[]): RCAAssertion {
  return { kind: 'fact', status: 'observed', text, evidence_ids };
}

function fixture(): Knowledge & { rca_report: RCAReport; runs: RunState[] } {
  const investigation_id = target.investigationId;
  const runs: RunState[] = ['turn-1', 'turn-2'].map((run_id) => ({
    investigation_id, run_id, question: 'PRIVATE_QUESTION', status: 'completed', attempt: 1,
    stop_requested: false, updated_at: generated, last_event_seq: 10,
  }));
  const evidence: Evidence[] = [
    { evidence_id: 'E-log', run_id: 'turn-1', tool: 'read_authorized_log', source: 'PRIVATE_QUERY',
      args: { source_id: 'S-1' }, observation: '[来源 ID: S-1 | 文件: orders.log | SHA-256: abc | 总行数: 9]\n' +
        '     2: PRIVATE_LOG\n     3: timeout\n     8: retry' },
    { evidence_id: 'E-git', run_id: 'turn-2', investigation_id, tool: 'git_show', source: 'PRIVATE_QUERY',
      observation: '[git diff abcd..def0]\n+PRIVATE_PATCH' },
  ];
  return {
    runs, evidence, case: null, revisions: [],
    incident_context: { service: 'orders', environment: 'demo', summary: '下单 504', impact: '疑似全量',
      labels: { debug: 'PRIVATE_LABEL' }, started_at: '2026-12-16T04:01:00Z', deployment_id: 'deploy-42' },
    sources: [{ source_id: 'S-1', investigation_id, name: 'orders.log', lines: 9, bytes: 300,
      sha256: 'abc', created_at: generated }],
    usage: runs.map(({ run_id }) => ({ run_id, known_total_tokens: 10, total_tokens: 10, sdk_requests: 1 })),
    rca_report: {
      schema_version: '1', investigation_id, run_id: target.runId, generated_at: generated,
      status: 'unconfirmed', summary: 'PRIVATE_SUMMARY', latest_answer: 'PRIVATE_ANSWER',
      citation_status: 'valid', invalid_evidence_ids: [],
      evidence: evidence.map(({ evidence_id, tool, run_id, source }) =>
        ({ evidence_id, tool: tool!, run_id, source, excerpt: 'PRIVATE_EXCERPT' })),
      assertions: [
        fact('【业务时间线】04:01:02 发生 504 · 原文件第 3 行', 'E-log'),
        fact('【影响范围】样本 2 条，异常 1 条', 'E-log'),
        fact('【变更 diff】上版 abcd → def0（节选）\n+PRIVATE_PATCH', 'E-log', 'E-git', 'E-git'),
        fact('read_authorized_log 返回的现场原文摘要：\nPRIVATE_LOG', 'E-log'),
        { kind: 'hypothesis', status: 'candidate', text: '怀疑配置变更，见 E-git', evidence_ids: ['E-git'] },
      ],
      gaps: ['缺少全量分母', '缺少全量分母'], next_steps: ['复测配置', '复测配置', '核对发布'],
    },
  };
}

function archive() {
  const state = fixture();
  state.rca_report.status = 'confirmed';
  state.rca_report.assertions = [{
    kind: 'hypothesis', status: 'confirmed', text: '超时预算过小', evidence_ids: ['E-log'],
  }];
  state.case = {
    case_id: 'C-1', investigation_id: target.investigationId, confirmation_run_id: 'turn-1',
    revision: 2, status: 'active', service: 'orders', symptom: '504', root_cause: '超时预算过小',
    applicability: '同版本同负载', confirmed_at: generated, confirmed_by: 'PRIVATE_ACTOR',
    reason: 'PRIVATE_REASON', evidence: [structuredClone(state.evidence[0])],
  };
  return state;
}

test('cross-turn report retains sample scope, positions and both diff references, with originals only for local review', () => {
  const state = fixture();
  const before = structuredClone(state);
  const { document, originals } = prepareHandoff(state, target);
  assert.deepEqual(state, before);
  assert.equal(document.progress, '共 2 轮 · 本轮已完成 · 第 1 次尝试');
  assert.equal(document.conclusion, '待验证');
  assert.equal(document.citations, '可回查');
  const [summary, facts, hypotheses, gaps, next] = document.sections;
  assert.deepEqual(document.sections.map((section) => section.title), ['症状与影响', '事实', '假设', '缺口', '下一步']);
  assert.equal(summary.items[0].text, '下单 504');
  assert.equal(summary.items[1].text, '服务 orders · 环境 demo');
  assert.equal(summary.items[2].text, '2026-12-16T04:01:00Z 至 终点未知');
  assert.equal(summary.items[3].text, '部署编号 deploy-42');
  assert.ok(summary.items.find(({ text, label }) => text === '疑似全量' && label?.includes('用户声明')));
  assert.deepEqual(summary.items.find(({ label }) => label === '影响范围')?.references, [1]);
  assert.match(summary.items.at(-1)!.text, /未知.*样本/);
  assert.deepEqual(facts.items, [
    { label: '变更 diff', text: '上版 abcd → def0', references: [1, 2] },
    { label: '业务时间线', text: '04:01:02 发生 504 · 原文件第 3 行', references: [1] },
  ]);
  assert.deepEqual(hypotheses.items, [{ label: '候选分析，待验证', text: '怀疑配置变更，见 E-git', references: [2] }]);
  assert.deepEqual(gaps.items, [{ text: '缺少全量分母' }]);
  assert.deepEqual(next.items, [{ text: '复测配置' }, { text: '核对发布' }]);
  assert.deepEqual(document.index, [
    { id: 'E-log', tool: 'read_authorized_log', location: 'orders.log · S-1 · 第 2–3、8 行', runId: 'turn-1' },
    { id: 'E-git', tool: 'git_show', location: 'abcd..def0', runId: 'turn-2' },
  ]);
  assert.match(originals.get('E-log')!.observation, /PRIVATE_LOG/);
  assert.match(originals.get('E-git')!.observation, /PRIVATE_PATCH/);
  assert.doesNotMatch(JSON.stringify(document), /PRIVATE_|订单报错/);
  const file = createHandoffFile(document);
  assert.match(file.markdown, /上版 abcd → def0 \[1\] \[2\]/);
  assert.match(file.markdown, /1\. E-log · read_authorized_log · orders.log · S-1 · 第 2–3、8 行 · 轮次 turn-1/);
  assert.match(file.markdown, /2\. E-git · git_show · abcd\.\.def0 · 轮次 turn-2/);
  assert.match(file.markdown, /1\. 复测配置\n2\. 核对发布/);
  assert.doesNotMatch(file.markdown, /PRIVATE_/);
  assert.deepEqual(createHandoffFile(document), file);
});

test('rejects an incompatible, stale or running report instead of exporting a previous turn', () => {
  const state = fixture();
  assert.throws(() => prepareHandoff({ ...state, rca_report: undefined }, target), /兼容/);
  assert.throws(() => prepareHandoff(state, { ...target, investigationId: 'other' }), /最新一轮/);
  assert.throws(() => prepareHandoff(state, { ...target, runId: 'turn-1' }), /最新一轮/);
  for (const status of ['queued', 'running', 'awaiting_approval', 'stopping'] as const) {
    state.runs[0].status = status;
    assert.throws(() => prepareHandoff(state, target), /进行中/);
  }
  state.runs[0].status = 'completed';
  state.runs.push({ ...state.runs[0], run_id: 'newer', status: 'stopped' });
  assert.throws(() => prepareHandoff(state, target), /最新一轮/);
  state.runs.pop();
  state.usage.push({ ...state.usage[0], run_id: 'newer' });
  assert.throws(() => prepareHandoff(state, target), /最新一轮/);
});

test('same-named sources and line numbers are distinguished by source ID and investigation-local references', () => {
  const state = fixture();
  const other = { ...state.evidence[0], args: { source_id: 'S-2' }, evidence_id: 'E-other-file',
    observation: '[来源 ID: S-2 | 文件: orders.log | SHA-256: def | 总行数: 9]\n     3: PRIVATE_OTHER' };
  state.sources!.push({ ...state.sources![0], source_id: 'S-2', sha256: 'def' });
  state.evidence.push(other);
  state.rca_report.evidence.push({ ...state.rca_report.evidence[0], evidence_id: other.evidence_id });
  state.rca_report.assertions.push(fact('【业务时间线】重试成功 · 原文件第 3 行', other.evidence_id));
  const { document, originals } = prepareHandoff(state, target);
  assert.deepEqual(document.sections[1].items.at(-1)?.references, [3]);
  assert.equal(document.index[2].location, 'orders.log · S-2 · 第 3 行');
  assert.equal(originals.get(document.index[2].id)?.observation, other.observation);
  assert.doesNotMatch(createHandoffFile(document).markdown, /PRIVATE_OTHER/);
});

test('missing scope, logs or citations remain explicit; multiline pasted logs and full replies are not exported', () => {
  const state = fixture();
  state.incident_context = null;
  state.evidence = [];
  Object.assign(state.rca_report, {
    evidence: [], assertions: [{ kind: 'hypothesis', status: 'candidate', text: '模型声称已确认', evidence_ids: [] }],
    citation_status: 'none', next_steps: ['打开证据原文，核对候选解释。'], gaps: ['缺少证据'],
  });
  const { document } = prepareHandoff(state, target);
  assert.equal(document.citations, '暂无引用');
  assert.equal(document.conclusion, '待验证');
  assert.match(document.sections[0].items[0].text, /订单报错…（首问节选）/);
  assert.match(document.sections[0].items.at(-1)!.text, /未知/);
  assert.match(document.sections[2].items[0].label!, /候选分析，缺少证据引用/);
  assert.ok(document.sections.every(({ items }) => items.length));
  const { markdown } = createHandoffFile(document);
  assert.match(markdown, /暂无可回查的证据/);
  assert.match(markdown, /补充异常请求对应的日志/);
  assert.doesNotMatch(markdown, /PRIVATE_|打开证据原文/);
  const long = prepareHandoff(state, { ...target, question: '⚠'.repeat(239) + '🟡\rPRIVATE_LOG' });
  assert.match(long.document.sections[0].items[0].text, /🟡…（首问节选）$/);
});

test('foreign, missing, wrongly attributed or changed evidence cannot back a fact or a diagnosis', () => {
  for (const change of ['absent', 'scope', 'turn', 'unknown-run', 'tool', 'source', 'digest', 'header', 'duplicate']) {
    const state = fixture();
    if (change === 'absent') state.evidence.shift();
    if (change === 'scope') state.evidence[0].investigation_id = 'foreign';
    if (change === 'turn') state.evidence[0].run_id = 'turn-2';
    if (change === 'unknown-run') {
      state.evidence[0].run_id = 'foreign';
      state.rca_report.evidence[0].run_id = 'foreign';
    }
    if (change === 'tool') state.evidence[0].tool = 'git_show';
    if (change === 'source') state.sources![0].investigation_id = 'foreign';
    if (change === 'digest') state.sources![0].sha256 = 'changed';
    if (change === 'header') state.evidence[0].observation = 'PRIVATE_UNIDENTIFIED_FILE';
    if (change === 'duplicate') state.evidence.push({ ...state.evidence[0], observation: 'PRIVATE_DUPLICATE' });
    const { document, originals } = prepareHandoff(state, target);
    assert.equal(document.citations, '引用异常', change);
    assert.equal(originals.has('E-log'), false, change);
    assert.deepEqual(document.index.map(({ id }) => id), ['E-git']);
    const { markdown } = createHandoffFile(document);
    assert.match(markdown, /请复查：E-log/);
    assert.doesNotMatch(markdown, /上版 abcd|样本 2 条|发生 504|怀疑配置变更|PRIVATE_/);
  }
});

test('server citation alarms and unindexed IDs in model text are visible while supported facts survive', () => {
  for (const source of ['backend', 'assertion', 'text']) {
    const state = fixture();
    const model = state.rca_report.assertions.at(-1)!;
    if (source === 'backend') {
      state.rca_report.citation_status = 'invalid';
      state.rca_report.invalid_evidence_ids = ['E-other'];
      state.rca_report.gaps.push('回复中存在无法回查的证据引用：E-other');
    }
    if (source === 'assertion') model.evidence_ids.push('E-other');
    if (source === 'text') model.text += '及E-other。';
    const { document } = prepareHandoff(state, target);
    assert.equal(document.citations, '引用异常');
    const { markdown } = createHandoffFile(document);
    assert.match(markdown, /请复查：E-other/);
    assert.equal(markdown.match(/E-other/g)?.length, 1);
    assert.doesNotMatch(JSON.stringify(document.sections[2]), /怀疑配置变更/);
    assert.equal(document.sections[1].items[0].text, '上版 abcd → def0');
  }
});

test('an unrelated failed query is a gap, never a citation or a reason to drop a valid diagnosis', () => {
  for (const [prefix, reason] of [
    ['[错误]', '执行失败'], ['[未命中]', '查询未命中'], ['[无日志]', '查询未命中'],
    ['[无日志文件]', '执行失败'], ['[无代码目录]', '执行失败'], ['[代码中未命中: xyz]', '查询未命中'],
  ]) {
    const state = fixture();
    state.evidence.unshift({ ...state.evidence[1], evidence_id: 'E-miss', observation: `${prefix} PRIVATE_DETAILS` });
    state.rca_report.evidence.unshift({ ...state.rca_report.evidence[1], evidence_id: 'E-miss' });
    state.rca_report.assertions.unshift(fact('git_show 返回的现场原文摘要：\nPRIVATE_DETAILS', 'E-miss'));
    const { document, originals } = prepareHandoff(state, target);
    assert.equal(document.citations, '可回查');
    assert.equal(originals.has('E-miss'), false);
    assert.deepEqual(document.sections[2].items[0].references, [2]);
    assert.ok(createHandoffFile(document).markdown.includes(`${reason}（E-miss）`));
    state.rca_report.assertions.at(-1)!.evidence_ids.push('E-miss');
    const invalid = prepareHandoff(state, target).document;
    assert.equal(invalid.citations, '引用异常');
    assert.doesNotMatch(createHandoffFile(invalid).markdown, /PRIVATE_|怀疑配置变更/);
  }
});

test('only a matching active case with the complete saved evidence can confirm a root cause across turns', () => {
  const state = archive();
  const { document } = prepareHandoff(state, target);
  assert.equal(document.conclusion, '已人工确认');
  const { markdown } = createHandoffFile(document);
  assert.match(markdown, /归档第 2 版.*超时预算过小 \[1\]/);
  assert.match(markdown, /适用条件.*同版本同负载/);
  assert.doesNotMatch(markdown, /PRIVATE_/);
  for (const change of ['missing', 'source', 'turn', 'cause', 'partial', 'changed', 'retracted', 'invalid', 'none']) {
    const stale = archive();
    if (change === 'missing') stale.case = null;
    if (change === 'source') stale.case!.investigation_id = 'other';
    if (change === 'turn') stale.case!.confirmation_run_id = 'other';
    if (change === 'cause') stale.case!.root_cause = '旧根因';
    if (change === 'partial') stale.case!.evidence.push(stale.evidence[1]);
    if (change === 'changed') stale.case!.evidence[0].observation = '旧证据';
    if (change === 'retracted') stale.case!.status = 'retracted';
    if (change === 'invalid') stale.rca_report.citation_status = 'invalid';
    if (change === 'none') stale.rca_report.citation_status = 'none';
    const result = prepareHandoff(stale, target).document;
    assert.equal(result.conclusion, '归档证据待核对', change);
    assert.doesNotMatch(createHandoffFile(result).markdown, /超时预算过小|同版本同负载|旧根因/);
  }
  state.case!.status = 'retracted';
  state.rca_report.status = 'retracted';
  state.rca_report.assertions[0].status = 'contradicted';
  const withdrawn = prepareHandoff(state, target).document;
  assert.equal(withdrawn.conclusion, '已撤回');
  assert.match(createHandoffFile(withdrawn).markdown, /已撤回，不能作为当前根因.*超时预算过小/);
  assert.doesNotMatch(createHandoffFile(withdrawn).markdown, /已人工确认|同版本同负载/);
});

test('partial runs preserve terminal state, unknown usage and facts without copying a raw budget report', () => {
  const state = fixture();
  state.usage[0].total_tokens = null;
  state.runs[0].status = 'stopped';
  state.rca_report.assertions.at(-1)!.text = '[阶段性报告] PRIVATE_LOG';
  state.runs[1].attempt = 2;
  for (const [status, label] of [['failed', '失败'], ['limited', '预算停止'], ['cancelled', '已取消'],
    ['interrupted', '已中断'], ['stopped', '已停止']] as const) {
    state.runs[1].status = status;
    const { document } = prepareHandoff(state, target);
    assert.equal(document.progress, `共 2 轮 · 本轮${label} · 第 2 次尝试`);
    const { markdown } = createHandoffFile(document);
    assert.match(markdown, /部分模型用量未知/);
    assert.match(markdown, /此前有 1 轮未完成（已停止）/);
    assert.match(markdown, /尚未形成可交接的候选分析/);
    assert.match(markdown, /原文件第 3 行/);
    assert.doesNotMatch(markdown, /PRIVATE_/);
  }
  const legacy = prepareHandoff({ ...state, runs: undefined }, target).document;
  assert.equal(legacy.progress, '运行状态未知');
});
