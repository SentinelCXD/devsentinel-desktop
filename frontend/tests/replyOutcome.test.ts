import assert from 'node:assert/strict';
import test from 'node:test';
import type { Reply } from '../src/investigations.ts';
import { finishedStatus, isBudgetStop, normalizeBudgetStop, recoverBudgetReport } from '../src/replyOutcome.ts';

const budgetError = {
  code: 'diagnosis_budget_stopped',
  message: '已达到父子共享 token 软预算；当前根因仍需按已有证据核查',
  retryable: false,
};
const makeReply = (error = budgetError, output = ''): Reply => ({
  output, error, thinking: '', usage: null, steps: [],
  run: { status: 'failed', finishedAt: 1000, elapsedMs: 4800 },
});

test('restored budget stop changes the outcome while preserving original evidence and timing', () => {
  const original = makeReply();
  const recovered = normalizeBudgetStop(original);
  assert.deepEqual(recovered.run, { status: 'limited', finishedAt: 1000, elapsedMs: 4800 });
  assert.equal(recovered.error, original.error);
  assert.equal(recovered.steps, original.steps);
  assert.equal(original.run?.status, 'failed');
});

test('network failures and unknown usage remain failures', () => {
  for (const error of [
    { code: 'connection', message: '连接中断', retryable: true },
    { code: 'diagnosis_budget_stopped', message: '先前请求用量未知，本轮停止继续自动调用', retryable: false },
    { code: 'diagnosis_budget_stopped', message: 'Error code: 401', retryable: false },
  ]) {
    const original = makeReply(error);
    assert.equal(isBudgetStop(error), false);
    assert.equal(normalizeBudgetStop(original), original);
    assert.equal(recoverBudgetReport(original, '[阶段性报告]'), original);
    assert.equal(finishedStatus(false, error, true), 'failed');
  }
});

test('backend report is restored into the reply without duplicate appends', () => {
  const original = makeReply();
  const report = '[阶段性报告] E-test：借还计数500/500，根因尚未确认。';
  const recovered = recoverBudgetReport(original, report);
  assert.equal(recovered.output, report);
  assert.equal(recovered.run?.status, 'limited');
  assert.equal(recoverBudgetReport(recovered, report), recovered);
});

test('recovery preserves partial output and ignores missing reports', () => {
  const original = makeReply(budgetError, '此前已取得部分资料。');
  assert.equal(recoverBudgetReport(original, '  '), original);
  assert.equal(recoverBudgetReport(original, '[阶段性报告]').output, '此前已取得部分资料。\n\n[阶段性报告]');
});

test('completed results are not overwritten by stale budget reports', () => {
  const original: Reply = { ...makeReply(), error: null,
    run: { status: 'completed', finishedAt: 1000, elapsedMs: 100 }, output: '已有完整回答' };
  assert.equal(recoverBudgetReport(original, '[阶段性报告]'), original);
});

test('stream completion distinguishes budget, cancellation and genuine failure', () => {
  assert.equal(finishedStatus(false, null, true), 'limited');
  assert.equal(finishedStatus(false, budgetError), 'limited');
  assert.equal(finishedStatus(true, budgetError, true), 'stopped');
  assert.equal(finishedStatus(false, null), 'completed');
  assert.equal(finishedStatus(false, { code: 'stream_interrupted', message: '断线', retryable: true }, false, true), 'interrupted');
  assert.equal(finishedStatus(false, { code: 'client', message: '连接失败', retryable: true }, false, false), 'failed');
  assert.equal(finishedStatus(false, { code: 'run_stopped', message: '已停止', retryable: true }), 'stopped');
  assert.equal(finishedStatus(false, { code: 'run_cancelled', message: '已取消', retryable: false }), 'cancelled');
  assert.equal(finishedStatus(false, { code: 'server_restarted', message: '服务端重启', retryable: true }), 'interrupted');
});
