import assert from 'node:assert/strict';
import test from 'node:test';
import { mergeRunEvents, needsRecovery, pendingFromRun, recoverReply, watchRun } from '../src/runRecovery.ts';
import type { Reply } from '../src/investigations.ts';
import type { PersistedRun } from '../src/runRecovery.ts';

const base: Reply = {
  output: '',
  thinking: '',
  usage: null,
  steps: [],
  run: { status: 'interrupted' },
  error: null,
};

function persisted(status: PersistedRun['run']['status']): PersistedRun {
  return {
    run: {
      run_id: 'run-1',
      investigation_id: 'investigation-1',
      question: '查日志',
      status,
      attempt: 1,
      stop_requested: false,
      updated_at: '2026-12-30T00:00:00Z',
      last_event_seq: 5,
    },
    events: [
      { sequence: 1, created_at: '', event: { type: 'step', name: 'round_1', label: '第 1 轮思考' } },
      { sequence: 2, created_at: '', event: { type: 'tool_call', name: 'read_log', args: '{}', id: 'call-1' } },
      { sequence: 3, created_at: '', event: { type: 'tool_result', name: 'read_log', result: 'E-1 line 10', id: 'call-1' } },
      { sequence: 4, created_at: '', event: { type: 'content', text: '已恢复正文' } },
      { sequence: 5, created_at: '', event: { type: 'done' } },
    ],
  };
}

test('replays persisted timeline and content after a disconnected run', () => {
  const reply = recoverReply(base, persisted('completed'));
  assert.equal(reply.output, '已恢复正文');
  assert.equal(reply.run?.status, 'completed');
  assert.equal(reply.steps.length, 1);
  assert.equal(reply.steps[0].tools[0].status, 'done');
  assert.equal(reply.steps[0].tools[0].result, 'E-1 line 10');
});

test('server stop state becomes a retryable stopped reply', () => {
  const reply = recoverReply(base, persisted('stopped'));
  assert.equal(reply.run?.status, 'stopped');
  assert.equal(reply.output, '已恢复正文');
});

test('interrupted, cancelled and budget-limited runs keep their distinct server outcomes', () => {
  for (const status of ['interrupted', 'cancelled', 'limited', 'failed'] as const) {
    const snapshot = persisted(status);
    snapshot.run.started_at = '2026-12-30T00:00:00Z';
    snapshot.run.finished_at = '2026-12-30T00:00:02.125Z';
    snapshot.run.error_message = '服务端保存的失败原因';
    const reply = recoverReply(base, snapshot);
    assert.equal(reply.run?.status, status);
    assert.equal(needsRecovery(reply.run), false);
    if (reply.run && 'finishedAt' in reply.run) assert.equal(reply.run.elapsedMs, 2125);
    if (status === 'failed') assert.equal(reply.error?.message, snapshot.run.error_message);
    else assert.equal(reply.error, null);
  }
  assert.equal(needsRecovery({ status: 'interrupted' }), true);
  assert.equal(needsRecovery({ status: 'running', startedAt: 1 }), false);
});

function approvalSnapshot(): PersistedRun {
  const snapshot = persisted('awaiting_approval');
  snapshot.run.last_event_seq = 3;
  snapshot.events = [
    { sequence: 1, created_at: '2026-12-30T00:00:01Z', event: { type: 'step', name: 'step', label: '工单' } },
    { sequence: 2, created_at: '', event: { type: 'tool_call', name: 'draft_ticket', id: 'write', args: '{}' } },
    { sequence: 3, created_at: '', event: { type: 'approval_required', approval_id: 'new', name: 'draft_ticket',
      level: 'write', tool_call_id: 'write', args: '{}' } },
  ];
  return snapshot;
}

test('only the live pending approval can be shown after reconnecting', () => {
  const snapshot = approvalSnapshot();
  const reply = recoverReply(base, snapshot);
  assert.equal(reply.run?.status, 'running');
  assert.equal(needsRecovery(reply.run), true);
  assert.equal(reply.steps[0].status, 'running');
  assert.equal(reply.steps[0].tools[0].status, 'awaiting_approval');
  assert.equal(pendingFromRun(snapshot)?.approval_id, 'new');
  snapshot.run.stop_requested = true;
  assert.equal(pendingFromRun(snapshot), null);
  snapshot.run.stop_requested = false;
  for (const status of ['running', 'stopping', 'stopped', 'cancelled', 'completed', 'interrupted'] as const) {
    snapshot.run.status = status;
    assert.equal(pendingFromRun(snapshot), null);
    assert.equal(recoverReply(reply, snapshot).steps[0].tools[0].approvalId, undefined);
  }
});

test('the next attempt retains prior evidence, clears old errors and completes old approval steps', () => {
  const old = approvalSnapshot();
  const next = persisted('completed');
  next.run.attempt = 2;
  next.events = [
    ...old.events,
    { sequence: 4, created_at: '', event: { type: 'content', text: '旧正文' } },
    { sequence: 5, created_at: '', event: { type: 'error', code: 'run_stopped', message: '旧错误', retryable: true } },
    { sequence: 6, created_at: '2026-12-30T00:00:03Z', event: { type: 'done' } },
    ...next.events.map((row) => ({ ...row, sequence: row.sequence + 6 })),
  ];
  next.run.last_event_seq = next.events.length;
  const reply = recoverReply(base, next);
  assert.equal(reply.output, '已恢复正文');
  assert.equal(reply.error, null);
  assert.equal(reply.steps[0].tools[0].status, 'cancelled');
  assert.equal(reply.steps[0].endedAt! - reply.steps[0].startedAt, 2000);
  assert.equal(reply.steps[1].tools[0].result, 'E-1 line 10');
  next.events.pop();
  next.run.status = 'running';
  next.run.last_event_seq--;
  assert.equal(recoverReply(base, next).steps[0].tools[0].status, 'cancelled');
  assert.equal(pendingFromRun(next), null);
});

test('cursor replay is idempotent, rejects missing events and never merges other runs', () => {
  const full = persisted('completed');
  const first = { run: { ...full.run, last_event_seq: 2 }, events: full.events.slice(0, 2) };
  const joined = mergeRunEvents(first, { run: full.run, events: full.events.slice(1) });
  assert.deepEqual(joined, full);
  assert.deepEqual(mergeRunEvents(joined, full), full);
  assert.throws(() => mergeRunEvents(first, { run: full.run, events: full.events.slice(3) }));
  assert.throws(() => mergeRunEvents(first, { ...full, run: { ...full.run, investigation_id: 'other' } }));
  assert.throws(() => mergeRunEvents(first, { ...full, run: { ...full.run, run_id: 'other' } }));
  assert.equal(first.events.length, 2);
});

test('reconnection fetches only missing rows and stops watching on done without a model POST',
  { timeout: 4000 }, async (t) => {
    const requests: string[] = [];
    const first = persisted('running');
    first.events = first.events.slice(0, 2);
    first.run.last_event_seq = 2;
    const last = persisted('completed');
    last.events = last.events.slice(2);
    t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
      assert.equal(init.method ?? 'GET', 'GET');
      requests.push(url);
      return Response.json(requests.length === 1 ? first : last);
    });
    const results: PersistedRun[] = [];
    await new Promise<void>((resolve, reject) => {
      const close = watchRun('/api', 'investigation-1', 'run-1', (snapshot) => {
        results.push(snapshot);
        if (snapshot.run.status === 'completed') {
          close();
          resolve();
        }
      }, reject);
    });
    assert.deepEqual(requests, [
      '/api/investigations/investigation-1/runs/run-1/events?after=0',
      '/api/investigations/investigation-1/runs/run-1/events?after=2',
    ]);
    assert.equal(results.length, 2);
    assert.deepEqual(results[1], persisted('completed'));
  });

test('closing the watcher aborts the read and discards a late response', async (t) => {
  let signal: AbortSignal | undefined;
  t.mock.method(globalThis, 'fetch', async (_: string, init: RequestInit) => {
    signal = init.signal ?? undefined;
    return Response.json(persisted('completed'));
  });
  const notified = t.mock.fn();
  const close = watchRun('/api', 'investigation-1', 'run-1', notified, notified);
  close();
  await Promise.resolve();
  assert.equal(signal?.aborted, true);
  assert.equal(notified.mock.callCount(), 0);
});

test('an absent server record is visible and never silently submitted', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 404 }));
  const missing = await new Promise<string>((resolve, reject) => {
    watchRun('/api', 'investigation-1', 'run-1', reject, resolve);
  });
  assert.equal(missing, 'missing');
  assert.equal(fetch.mock.callCount(), 1);
});
