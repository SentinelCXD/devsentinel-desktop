import assert from 'node:assert/strict';
import { resolveObjectURL } from 'node:buffer';
import test from 'node:test';
import type { Handoff } from '../src/handoff.ts';
import { createHandoffFile, saveHandoff } from '../src/handoffExport.ts';

const report: Handoff = {
  investigationId: 'case-1', runId: 'run-1', generatedAt: '2027-01-01T06:30:01.101112+00:00',
  progress: '本轮已停止', conclusion: '待验证', citations: '暂无引用',
  sections: [
    { title: '症状与影响', items: [{ label: '症状', text: '下单超时' }] },
    { title: '事实', items: [{ text: '尚无证据。' }] },
    { title: '假设', items: [{ text: '尚无判断。' }] },
    { title: '缺口', items: [{ text: '影响未知。' }] },
    { title: '下一步', items: [{ text: '核对配置。' }] },
  ],
  index: [],
};

test('Markdown headings and list boundaries are fixed even for adversarial model text and filenames', () => {
  const data = structuredClone(report);
  data.investigationId = '../../foo/bar:? *';
  data.sections[2].items[0].text = '待核对\r\n## 事实\n---\r  1. 假条目\n```js\n' +
    '![x](https://example.invalid)\n<img src="test">\n[1]: injected\u202e';
  data.index.push({ id: 'E-1', runId: 'run-1', tool: 'read_log', location: '<name>&[file].log' });
  const { name, markdown } = createHandoffFile(data);
  assert.match(name, /^DevSentinel-RCA-20270101063001-foobar\.md$/);
  assert.deepEqual(markdown.match(/^## .+$/gm),
    ['## 症状与影响', '## 事实', '## 假设', '## 缺口', '## 下一步', '## 证据索引']);
  assert.ok(markdown.includes('待核对  \n  \\#\\# 事实  \n  \\---  \n  1\\. 假条目'));
  assert.ok(markdown.includes('&lt;name&gt;&amp;\\[file\\].log'));
  assert.doesNotMatch(markdown, /<img|!\[x\]|```|\[1\]:|\u202e|\r/);
  assert.ok(markdown.endsWith('\n'));
});

test('save writes exactly the previewed Markdown, then closes the selected file', async (t) => {
  const file = createHandoffFile(report);
  const events: string[] = [];
  const stream = {
    write: async (value: string) => events.push(value),
    close: async () => events.push('close'),
  };
  const host = {
    async showSaveFilePicker(options: { suggestedName: string }) {
      events.push(options.suggestedName);
      return { createWritable: async () => stream };
    },
  };
  Object.assign(globalThis, { window: host });
  t.after(() => { Reflect.deleteProperty(globalThis, 'window'); });
  assert.equal(await saveHandoff(file), 'saved');
  assert.deepEqual(events, [file.name, file.markdown, 'close']);
});

test('cancelling the picker or failing a write never falls through to a second download', async (t) => {
  const file = createHandoffFile(report);
  const createElement = t.mock.fn();
  const abort = t.mock.fn(async () => {});
  const host = { showSaveFilePicker: async () => { throw new DOMException('cancel', 'AbortError'); } };
  Object.assign(globalThis, { window: host, document: { createElement } });
  t.after(() => {
    Reflect.deleteProperty(globalThis, 'window');
    Reflect.deleteProperty(globalThis, 'document');
  });
  assert.equal(await saveHandoff(file), 'cancelled');
  host.showSaveFilePicker = async () => { throw new Error('denied'); };
  await assert.rejects(saveHandoff(file), /denied/);
  Object.assign(host, { showSaveFilePicker: async () => ({
    createWritable: async () => ({ abort, write: async () => { throw new Error('disk full'); } }),
  }) });
  await assert.rejects(saveHandoff(file), /disk full/);
  assert.equal(abort.mock.callCount(), 1);
  assert.equal(createElement.mock.callCount(), 0);
});

test('browsers without a picker receive one UTF-8 Markdown download and release its Blob URL', async (t) => {
  const file = createHandoffFile(report);
  const link = { href: '', download: '', click: t.mock.fn() };
  const deferred: (() => void)[] = [];
  t.mock.method(globalThis, 'setTimeout', (fn: () => void) => deferred.push(fn));
  Object.assign(globalThis, { window: {}, document: { createElement: () => link } });
  t.after(() => {
    Reflect.deleteProperty(globalThis, 'window');
    Reflect.deleteProperty(globalThis, 'document');
  });
  assert.equal(await saveHandoff(file), 'download');
  assert.equal(link.click.mock.callCount(), 1);
  assert.equal(link.download, file.name);
  const blob = resolveObjectURL(link.href)!;
  assert.equal(blob.type, 'text/markdown;charset=utf-8');
  assert.equal(await blob.text(), file.markdown);
  deferred[0]();
  assert.equal(resolveObjectURL(link.href), undefined);
});
