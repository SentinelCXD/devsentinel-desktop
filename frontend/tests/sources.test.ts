import assert from 'node:assert/strict';
import test from 'node:test';
import { addSourceFiles, MAX_SOURCE_BYTES, MAX_SOURCE_LINES, sourceByteSize, validateSourceText } from '../src/sources.ts';

test('source validation measures UTF-8 bytes and accepts ordinary logs', () => {
  const content = '中文日志\nERROR timeout';
  assert.equal(sourceByteSize(content), new TextEncoder().encode(content).byteLength);
  assert.doesNotThrow(() => validateSourceText('orders.log', content));
});

test('source validation rejects NUL and oversized content before request', () => {
  assert.throws(() => validateSourceText('orders.log', 'bad\0log'), /NUL/);
  assert.throws(() => validateSourceText('orders.log', 'x'.repeat(MAX_SOURCE_BYTES + 1)), /5 MiB/);
});

test('line limits match backend line numbers for CRLF and trailing line breaks', () => {
  const full = 'x\r\n'.repeat(MAX_SOURCE_LINES);
  assert.doesNotThrow(() => validateSourceText('full.log', full));
  assert.throws(() => validateSourceText('over.log', full + 'x'), /200000 行/);
  assert.throws(() => validateSourceText('over.log', full + '\u2028'), /200000 行/);
});

test('deployment and request logs can be selected in batches; only identical files are reused', async () => {
  const first = new File(['release'], 'deploy.jsonl');
  const requests = new File(['request'], 'orders.log');
  const selected = await addSourceFiles([], [first, requests]);
  const next = await addSourceFiles(selected, [first, new File(['later'], first.name)]);
  assert.deepEqual(next.map((row) => row.content), ['release', 'request', 'later']);
  assert.equal(selected.length, 2);
  await assert.rejects(addSourceFiles(next, [first, requests]), /最多选择 4 个/);
});

test('a bad file rejects the entire new selection without modifying the earlier selection', async () => {
  const selected = await addSourceFiles([], [new File(['good'], 'deploy.jsonl')]);
  await assert.rejects(addSourceFiles(selected, [
    new File(['valid'], 'trace.log'), new File([new Uint8Array([0xff])], 'invalid.log'),
  ]), /invalid\.log.*UTF-8/);
  assert.deepEqual(selected.map((row) => row.content), ['good']);
});
