import test from 'node:test';
import assert from 'node:assert/strict';
import { backendOrigin, developerRequest, investigationRequest, reviewEvidence, textPage } from '../src/submission.ts';

test('调查预览固定本轮消息、关联 ID 和逐个文件，不携带波及范围外的本机数据', () => {
  const turn = { id: 'run', question: '排查 504', thinking: '不上传的思考过程' };
  const files = ['first', 'second'].map(content => ({ name: '同名.log', content, bytes: 12, path: '/private/test' }));
  const context = { service: 'orders', labels: { team: '演练' }, trace_ids: ['t1'] };
  const request = investigationRequest('investigation', turn, context, files);
  turn.question = '修改草稿';
  files[0].content = '替换文件';
  context.trace_ids.push('t2');
  context.labels.team = '修改范围';
  assert.deepEqual(request, {
    endpoint: 'diagnose_agent',
    body: {
      collaboration: true,
      messages: [{ role: 'user', content: '排查 504', investigation: { id: 'investigation', turn_id: 'run' } }],
      incident_context: { service: 'orders', labels: { team: '演练' }, trace_ids: ['t1'] },
      sources: [{ name: '同名.log', content: 'first' }, { name: '同名.log', content: 'second' }],
    },
  });
});

test('沿用已保存来源时，同轮重试和追问都无需再次提交附件正文', () => {
  const initial = investigationRequest('a', { id: 'a', question: '失败' }, undefined, [{ name: 'a', content: 'LOG' }]);
  const retry = investigationRequest('a', { id: 'a', question: '失败' });
  const followup = investigationRequest('a', { id: 'b', question: '继续' });
  assert.deepEqual(initial.body.messages, retry.body.messages);
  assert.equal(followup.body.messages[0].investigation?.turn_id, 'b');
  for (const row of [retry, followup]) {
    assert.deepEqual(Object.keys(JSON.parse(JSON.stringify(row.body))).sort(), ['collaboration', 'messages']);
  }
});

test('只有普通聊天携带对话记录和模拟错误选项，开发工具间不串数据', () => {
  const history = [{ role: 'assistant' as const, content: '之前的消息', thinking: '思考内容' }];
  for (const endpoint of ['chat', 'chat_once'] as const) {
    const { body } = developerRequest(endpoint, '聊天', history, 'auth');
    assert.deepEqual(body.messages, [{ role: 'assistant', content: '之前的消息' }, { role: 'user', content: '聊天' }]);
    assert.equal(body.mock_error, 'auth');
    assert.equal(body.collaboration, false);
  }
  assert.equal(history.length, 1);
  for (const endpoint of ['diagnose_structured', 'extract_fault', 'diagnose_workflow'] as const) {
    const { body } = developerRequest(endpoint, '排查', history, 'auth');
    assert.deepEqual(JSON.parse(JSON.stringify(body)), {
      messages: [{ role: 'user', content: '排查' }], collaboration: false,
    });
  }
});

test('预览只显示实际 API 来源，不回显用户信息、路径、查询参数或异常地址', () => {
  const base = 'http://127.0.0.1:5173/index.html';
  assert.equal(backendOrigin('/api/agent', base), 'http://127.0.0.1:5173');
  assert.equal(backendOrigin('https://name:pass@example.invalid:444/api/secret?q=1#secret', base),
    'https://example.invalid:444');
  assert.equal(backendOrigin('http://[::1]:8000/api', 'file:///app/index.html'), 'http://[::1]:8000');
  assert.equal(backendOrigin('http://[broken/secret', base), '地址无法识别');
  assert.equal(backendOrigin('file:///private/secret', base), '地址无法识别');
});

test('归档预览仅列出复核选用的证据；拒绝未知或其他调查的 ID', () => {
  const evidence = ['a', 'b', 'c'].map(id => ({
    evidence_id: id, source: 'orders', observation: id, run_id: 'run', investigation_id: id === 'b' ? 'other' : 'here',
  }));
  assert.deepEqual(reviewEvidence('here', ['c', 'a', 'c'], evidence), [evidence[0], evidence[2]]);
  assert.throws(() => reviewEvidence('here', ['missing'], evidence), /来源调查/);
  assert.throws(() => reviewEvidence('here', ['a', 'b'], evidence), /来源调查/);
  const legacy = { evidence_id: 'old', source: 'orders', observation: '片段', run_id: 'run' };
  assert.deepEqual(reviewEvidence('here', ['old'], [legacy]), [legacy]);
});

test('核对长文本可翻到最后一页，跨页中文、换行与代理对没有丢失或重复', () => {
  for (const text of ['', 'a'.repeat(8192), '中'.repeat(8191) + '📝\r\n尾行', 'x'.repeat(5 * 1024 * 1024)]) {
    const { count } = textPage(text, 0);
    const pages = Array.from({ length: count }, (_, index) => textPage(text, index).content);
    assert.ok(count >= 1);
    assert.ok(pages.every(page => page.isWellFormed() && page.length <= 8193));
    assert.equal(pages.join(''), text);
  }
});
