import assert from 'node:assert/strict';
import test from 'node:test';
import { attributionDeclarations, attributionGroups } from '../src/attribution.ts';
import type { RCAAssertion } from '../src/knowledge.ts';

const evidence = ['read_authorized_log', 'git_show'].map((tool, i) => ({
  evidence_id: `E-${i}`, run_id: 'run', tool, source: tool, excerpt: 'saved',
}));

function fact(text: string, ids = ['E-0']): RCAAssertion {
  return { text, kind: 'fact', status: 'observed', evidence_ids: ids };
}

test('groups supported observations while preserving timeline order, patch text and both references', () => {
  const diff = 'commit A\n@@ -1 +1 @@\n-old\n+new';
  const { sections, evidence: sources, unresolved } = attributionGroups({ evidence, assertions: [
    fact('【业务时间线】first'), fact(`【变更 diff】${diff}`, ['E-0', 'E-1', 'E-1']),
    fact('【影响范围】sample'), fact('【业务时间线】last'), fact('【部署记录】version'),
    fact('【请求与 Trace】one pair'),
  ] });
  assert.equal(unresolved, false);
  assert.deepEqual(sections.map(({ title }) => title), ['影响范围', '部署记录', '变更 diff', '请求与 Trace', '业务时间线']);
  assert.deepEqual(sections.at(-1)?.items.map((item) => item.text), ['first', 'last']);
  assert.deepEqual(sections[2].items, [{ text: diff, ids: ['E-0', 'E-1'] }]);
  assert.deepEqual(sources.get('E-1'), { tool: 'git_show', number: 2 });
});

test('a model hypothesis, confirmed case, raw snippet or missing citation never becomes an observed deployment', () => {
  const sample = fact('【部署记录】unverified');
  const { sections, unresolved } = attributionGroups({ evidence, assertions: [
    { ...sample, kind: 'hypothesis', status: 'candidate' },
    { ...sample, kind: 'hypothesis', status: 'confirmed' },
    fact('read_log 返回的现场原文摘要：\n【部署记录】untrusted'),
    fact(sample.text, []), fact(sample.text, ['E-0', 'E-foreign']),
    fact(sample.text, ['E-1']), fact('【变更 diff】unverified', ['E-0']),
    fact('【业务时间线】unverified', ['E-1']),
  ] });
  assert.equal(unresolved, true);
  assert.deepEqual(sections, []);
});

test('declarations are displayed separately and legacy reports have no fabricated records', () => {
  assert.deepEqual(attributionDeclarations(null), []);
  assert.deepEqual(attributionDeclarations({ release_id: 'v2', request_ids: ['r-1', 'r-2'], impact: '疑似全量' }),
    ['发布版本：v2', '请求 ID：r-1、r-2', '影响描述：疑似全量']);
  assert.deepEqual(attributionDeclarations({
    service: 'order-service', started_at: '2026-12-16T04:01:00Z', environment: 'unknown', deployment_id: 'd1',
  }), ['服务：order-service', '故障开始：2026-12-16T04:01:00Z', '部署编号：d1']);
  const result = attributionGroups({ evidence: [], assertions: [] });
  assert.deepEqual(result.sections, []);
  assert.equal(result.unresolved, false);
});
