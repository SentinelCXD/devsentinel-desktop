import assert from 'node:assert/strict';
import test from 'node:test';
import { EMPTY_INCIDENT_DRAFT, incidentContextFromDraft, incidentContextToDraft } from '../src/incident.ts';

process.env.TZ = 'Asia/Shanghai';

test('blank optional context is omitted and does not modify the shared draft', () => {
  assert.equal(incidentContextFromDraft({ ...EMPTY_INCIDENT_DRAFT }), undefined);
  assert.equal(incidentContextFromDraft({ ...EMPTY_INCIDENT_DRAFT, service: '  ' }), undefined);
  assert.equal(EMPTY_INCIDENT_DRAFT.environment, '');
  assert.deepEqual(incidentContextToDraft(), EMPTY_INCIDENT_DRAFT);
});

test('scope preserves identity and normalizes request sets, labels and local timestamps', () => {
  const result = incidentContextFromDraft({ ...EMPTY_INCIDENT_DRAFT,
    service: ' orders ', environment: ' production ', incident_id: 'INC-1',
    started_at: '2026-12-24T14:00', ended_at: '2026-12-24T14:15:01.234',
    request_ids: ' req-b\nreq-a,req-b', trace_ids: 'trace-a',
    labels: ' team = commerce \nregion=cn-east-1', release_id: 'release-12',
  });
  assert.deepEqual(result, {
    incident_id: 'INC-1', service: 'orders', environment: 'production', release_id: 'release-12',
    started_at: '2026-12-24T06:00:00Z', ended_at: '2026-12-24T06:15:01.234Z',
    request_ids: ['req-a', 'req-b'], trace_ids: ['trace-a'], labels: { team: 'commerce', region: 'cn-east-1' },
  });
});

test('invalid times and reversed windows stop submission instead of disappearing', () => {
  for (const draft of [
    { started_at: 'not-a-time' }, { started_at: '2026-02-30T12:00' },
    { started_at: '2026-12-24T14:00', ended_at: '2026-12-24T13:00' },
  ]) assert.throws(() => incidentContextFromDraft({ ...EMPTY_INCIDENT_DRAFT, ...draft }), /时间|时区/);
});

test('invalid or duplicate labels are reported and are never silently skipped', () => {
  for (const labels of ['team', '=commerce', 'team=', 'team=commerce\nteam=inventory', 'team\t=commerce']) {
    assert.throws(() => incidentContextFromDraft({ ...EMPTY_INCIDENT_DRAFT, labels }), /标签/);
  }
});

test('collection and field limits reject oversized input before any API request', () => {
  for (const draft of [
    { service: 'x'.repeat(121) },
    { request_ids: Array.from({ length: 51 }, (_, i) => `req-${i}`).join('\n') },
    { trace_ids: 'x'.repeat(201) },
    { labels: Array.from({ length: 31 }, (_, i) => `key-${i}=value`).join('\n') },
  ]) assert.throws(() => incidentContextFromDraft({ ...EMPTY_INCIDENT_DRAFT, ...draft }));
});

test('combined UTF-8 budget is checked even when per-field limits pass', () => {
  const request_ids = Array.from({ length: 25 }, (_, i) => `请求${i}${'中'.repeat(190)}`).join('\n');
  assert.throws(() => incidentContextFromDraft({ ...EMPTY_INCIDENT_DRAFT, request_ids }), /12,000 字节/);
});

test('server scope restores local time without losing seconds or milliseconds', () => {
  const scope = { service: 'orders', environment: 'unknown', started_at: '2026-12-24T06:00:01.234Z',
    release_id: 'release-12', request_ids: ['req-a'], labels: { team: 'commerce' } };
  const draft = incidentContextToDraft(scope);
  assert.equal(draft.started_at, '2026-12-24T14:00:01.234');
  assert.equal(draft.environment, '');
  const result = incidentContextFromDraft(draft);
  assert.equal(result?.started_at, scope.started_at);
  assert.equal(result?.release_id, scope.release_id);
  assert.deepEqual(result?.labels, scope.labels);
  assert.deepEqual(result?.request_ids, scope.request_ids);
});

test('labels with special object keys remain explicit data', () => {
  const result = incidentContextFromDraft({ ...EMPTY_INCIDENT_DRAFT, labels: '__proto__=value\nconstructor=entry' });
  assert.equal(Object.getPrototypeOf(result?.labels), Object.prototype);
  assert.equal(Object.hasOwn(result?.labels ?? {}, '__proto__'), true);
  assert.equal(JSON.parse(JSON.stringify(result?.labels)).__proto__, 'value');
});
