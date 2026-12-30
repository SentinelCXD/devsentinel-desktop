import assert from 'node:assert/strict';
import test from 'node:test';
import { MAX_SOURCE_BYTES, sourceByteSize, validateSourceText } from '../src/sources.ts';

test('source validation measures UTF-8 bytes and accepts ordinary logs', () => {
  const content = '中文日志\nERROR timeout';
  assert.equal(sourceByteSize(content), new TextEncoder().encode(content).byteLength);
  assert.doesNotThrow(() => validateSourceText('orders.log', content));
});

test('source validation rejects NUL and oversized content before request', () => {
  assert.throws(() => validateSourceText('orders.log', 'bad\0log'), /NUL/);
  assert.throws(() => validateSourceText('orders.log', 'x'.repeat(MAX_SOURCE_BYTES + 1)), /5 MiB/);
});
