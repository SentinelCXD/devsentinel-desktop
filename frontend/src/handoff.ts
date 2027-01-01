import { attributionGroups } from './attribution.ts';
import { runStatusLabels, type Evidence, type HistoricalCase, type Knowledge, type RCAReport } from './knowledge.ts';

export type HandoffTarget = { investigationId: string; runId: string; question: string };
export type HandoffItem = { label?: string; text: string; references?: number[] };
export type Handoff = {
  investigationId: string;
  runId: string;
  generatedAt: string;
  progress: string;
  conclusion: '待验证' | '已人工确认' | '已撤回' | '归档证据待核对';
  citations: '可回查' | '暂无引用' | '引用异常';
  sections: { title: '症状与影响' | '事实' | '假设' | '缺口' | '下一步'; items: HandoffItem[] }[];
  index: { id: string; tool: string; location: string; runId: string }[];
};

function resultGap(body: string) {
  if (!body) return '返回空结果';
  if (/^\[(?:未命中|无日志|(?:代码|日志)中未命中[^\]]*)\]/.test(body)) return '查询未命中';
  if (/^\[(?:错误|无日志文件|无代码目录)\]/.test(body)) return '执行失败';
  if (body.startsWith('[提示]')) return '仅返回提示';
}

function lineNumbers(observation: string) {
  const ranges: [number, number][] = [];
  for (const match of observation.matchAll(/^ *([1-9]\d{0,5}): /gm)) {
    const line = Number(match[1]);
    const last = ranges.at(-1);
    if (last && last[1] + 1 === line) last[1] = line;
    else ranges.push([line, line]);
  }
  if (!ranges.length) return '';
  const numbers = ranges.slice(0, 6).map(([a, b]) => a === b ? String(a) : `${a}–${b}`);
  return `第 ${numbers.join('、')} 行${ranges.length > 6 ? '等' : ''}`;
}

// 只带出工具、轮次和可定位的来源。source 包含整份调用参数，excerpt 可能直接包含日志正文。
function evidenceIndex(knowledge: Knowledge, report: RCAReport, runIds: Set<string>, gaps: Set<string>) {
  const invalid = new Set(report.invalid_evidence_ids);
  const records = new Map<string, Evidence>();
  for (const row of knowledge.evidence) {
    if (records.has(row.evidence_id)) invalid.add(row.evidence_id);
    records.set(row.evidence_id, row);
  }
  const files = new Map(knowledge.sources?.filter((row) => row.investigation_id === report.investigation_id)
    .map((row) => [row.source_id, row]));
  const originals = new Map<string, Evidence>();
  const index: Handoff['index'] = [];
  for (const ref of report.evidence) {
    const id = ref.evidence_id;
    const row = records.get(id);
    if (invalid.has(id) || !/^E-[\w-]{1,78}$/.test(id) || !row || row.run_id !== ref.run_id ||
        !runIds.has(ref.run_id) ||
        (row.investigation_id && row.investigation_id !== report.investigation_id) ||
        (row.tool && row.tool !== ref.tool)) {
      invalid.add(id);
      continue;
    }
    if (originals.has(id)) continue;
    const body = row.observation.trim();
    const failure = resultGap(body);
    if (failure) {
      gaps.add(`${ref.tool} ${failure}（${id}），请核对查询条件或工具状态。`);
      continue;
    }
    let location = '';
    if (ref.tool === 'read_authorized_log') {
      const file = files.get(row.args?.source_id ?? '');
      if (!file || !body.startsWith(`[来源 ID: ${file.source_id} | 文件: ${file.name} | SHA-256: ${file.sha256} |`)) {
        invalid.add(id);
        continue;
      }
      location = [file.name, file.source_id, lineNumbers(body)].filter(Boolean).join(' · ');
    } else if (ref.tool === 'read_log') {
      const name = body.match(/^\[来源: ([\w.-]+\.log)(?: \||\])/i)?.[1];
      location = name ? `内置靶场 · ${name}` : '内置靶场';
    } else if (ref.tool === 'git_show') {
      location = body.match(/^\[git (?:show|diff) ([\da-f.]+)\]/i)?.[1] ?? '';
    }
    originals.set(id, row);
    index.push({ id, tool: ref.tool, location, runId: ref.run_id });
  }
  return { originals, index, invalid };
}

// 服务端仅列出仍在报告索引中的归档引用。逐一对照人工归档时保存的原文，防止部分缺失后仍标为确认。
function matchesArchive(current: HistoricalCase, ids: string[], originals: Map<string, Evidence>) {
  const saved = new Map(current.evidence.map((row) => [row.evidence_id, row]));
  const expected = new Set(ids);
  return expected.size === saved.size && [...expected].every((id) => {
    const row = originals.get(id);
    const snapshot = saved.get(id);
    return row && snapshot && (!snapshot.investigation_id || snapshot.investigation_id === current.investigation_id)
      && row.run_id === snapshot.run_id && row.observation === snapshot.observation;
  });
}

function incidentSummary(context: Knowledge['incident_context'], question: string): HandoffItem[] {
  const scope = [
    ['事故', context?.incident_id], ['服务', context?.service], ['环境', context?.environment],
    ['区域', context?.region], ['集群', context?.cluster], ['命名空间', context?.namespace],
    ['等级', context?.severity],
  ].flatMap(([label, value]) => value && value !== 'unknown' ? [`${label} ${value}`] : []);
  // 首问可能粘贴了整份日志，只摘取第一行。填写过事故摘要时优先使用摘要。
  const prompt = question.trim();
  const first = prompt.slice(0, 480).split(/[\r\n\u2028\u2029]/, 1)[0];
  const excerpt = [...first].slice(0, 240).join('');
  const symptom = context?.summary?.trim() ||
    (excerpt + (excerpt !== prompt ? '…（首问节选）' : ''));
  const items: HandoffItem[] = [
    { label: '症状（用户描述）', text: symptom || '尚未提供' },
    { label: '调查范围（用户声明）', text: scope.join(' · ') || '服务和环境未知' },
  ];
  if (context?.started_at || context?.ended_at) items.push({
    label: '故障窗口（用户声明）', text: `${context.started_at ?? '起点未知'} 至 ${context.ended_at ?? '终点未知'}`,
  });
  if (context?.release_id || context?.deployment_id) items.push({
    label: '发布线索（用户声明）', text: [context.release_id && `版本 ${context.release_id}`,
      context.deployment_id && `部署编号 ${context.deployment_id}`].filter(Boolean).join(' · '),
  });
  if (context?.impact) items.push({ label: '影响描述（用户声明，待核对）', text: context.impact });
  return items;
}

function currentSnapshot(knowledge: Knowledge, { investigationId, runId }: HandoffTarget) {
  const report = knowledge?.rca_report;
  if (report?.schema_version !== '1') throw new Error('缺少兼容的 RCA 报告，请检查本机服务版本。');
  const runs = knowledge.runs ?? [];
  const run = runs.at(-1);
  if (report.investigation_id !== investigationId || report.run_id !== runId ||
      (knowledge.usage.length > 0 && knowledge.usage.at(-1)?.run_id !== runId) ||
      (run && run.run_id !== runId) || runs.some((row) => row.investigation_id !== investigationId)) {
    throw new Error('尚未取得当前调查最新一轮的报告，请同步调查后重试。');
  }
  if (runs.some((row) => ['queued', 'running', 'awaiting_approval', 'stopping'].includes(row.status))) {
    throw new Error('调查仍在进行中，请等待本轮结束后再预览。');
  }
  // 旧证据不带 investigation_id，usage 仍能定位到相应轮次。
  const runIds = new Set([...knowledge.usage, ...runs].map((row) => row.run_id));
  runIds.add(runId);
  const progress = run ? `共 ${runIds.size} 轮 · 本轮${runStatusLabels[run.status]} · 第 ${run.attempt} 次尝试` : '运行状态未知';
  const gaps = new Set<string>();
  if (!run) gaps.add('缺少本轮运行状态，无法确认调查是否完整。');
  else if (run.status !== 'completed') gaps.add(`本轮${runStatusLabels[run.status]}，仅交接本轮结束前已保存的资料。`);
  const partial = runs.slice(0, -1).filter((row) => row.status !== 'completed');
  if (partial.length) {
    const labels = new Set(partial.map((row) => runStatusLabels[row.status]));
    gaps.add(`此前有 ${partial.length} 轮未完成（${[...labels].join('、')}），仅沿用已保存的资料。`);
  }
  if (knowledge.usage.some((row) => row.total_tokens === null)) gaps.add('部分模型用量未知，无法确认本次调查的总用量。');
  return { report, runIds, progress, gaps };
}

function supportedAssertions(report: RCAReport, originals: Map<string, Evidence>, invalid: Set<string>, gaps: Set<string>) {
  return report.assertions.filter((item) => {
    // v1 为每条工具返回都生成摘要，含失败和未命中。它们已归到索引或缺口，
    // 只有实际用失败结果支持判断时才算引用异常。
    if (item.kind === 'fact' && item.text.includes('返回的现场原文摘要：')) return false;
    if (item.kind === 'hypothesis' && item.status === 'candidate' && item.text.startsWith('[阶段性报告]')) {
      gaps.add('本轮只保存了工具结果汇总，尚未形成可交接的候选分析。');
      return false;
    }
    const missing = item.evidence_ids.filter((id) => !originals.has(id) || invalid.has(id));
    if (item.kind === 'hypothesis') {
      // 候选可能被服务端截断或超过 20 个引用，不能让正文中未列入索引的 ID 混进交接。
      for (const id of item.text.match(/(?<![\w-])E-[\w-]+/g) ?? []) {
        if (!item.evidence_ids.includes(id)) missing.push(id);
      }
    }
    for (const id of missing) invalid.add(id);
    return !missing.length;
  });
}

/** 只读取当前调查、当前轮次的服务端快照。所有用于本地核对的原文与可导出的内容分开返回。 */
export function prepareHandoff(knowledge: Knowledge, target: HandoffTarget) {
  const { investigationId, runId, question } = target;
  const { report, runIds, progress, gaps } = currentSnapshot(knowledge, target);
  const { originals, index, invalid } = evidenceIndex(knowledge, report, runIds, gaps);
  const assertions = supportedAssertions(report, originals, invalid, gaps);
  const numbers = new Map(index.map((ref, i) => [ref.id, i + 1]));
  const references = (ids: string[]) => [...new Set(ids)].map((id) => numbers.get(id)!);
  const { sections, unresolved } = attributionGroups({ assertions, evidence: report.evidence });
  const summary = incidentSummary(knowledge.incident_context, question);
  const facts: HandoffItem[] = [];
  const hypotheses: HandoffItem[] = [];
  for (const { title, items } of sections) {
    for (const { text, ids } of items) {
      // 增删行可能包含业务代码；交接保留版本和补丁引用，原文按需在预览中查看。
      const description = title === '变更 diff' ? text.split('\n')[0].replace(/（节选）$/, '') : text;
      const item = { label: title, text: description, references: references(ids) };
      if (title === '影响范围') summary.push(item);
      else facts.push(item);
    }
  }
  const hasImpact = sections.some(({ title }) => title === '影响范围');
  summary.push({ label: '整体影响', text: hasImpact
    ? '未知。以上仅覆盖已取回的样本，不能推算全量错误率或受影响用户数。'
    : '未知。尚无可核对的影响范围记录。' });

  let conclusion: Handoff['conclusion'] = report.status === 'retracted' ? '已撤回'
    : report.status === 'confirmed' ? '归档证据待核对' : '待验证';
  let invalidCitations = report.citation_status === 'invalid' || Boolean(invalid.size) || unresolved;
  for (const item of assertions) {
    const refs = references(item.evidence_ids);
    const text = item.text.trim();
    if (!text) continue;
    if (item.kind === 'fact') {
      if (item.status === 'observed' && refs.length && !text.startsWith('【')) {
        facts.push({ text, references: refs });
      }
      continue;
    }
    if (item.status === 'confirmed' && report.status === 'confirmed' && refs.length && !invalidCitations) {
      const current = knowledge.case;
      if (current?.status !== 'active' || current.investigation_id !== investigationId ||
          current.root_cause.trim() !== text ||
          (current.confirmation_run_id && !runIds.has(current.confirmation_run_id))) continue;
      if (report.citation_status !== 'valid' || !matchesArchive(current, item.evidence_ids, originals)) {
        invalidCitations = true;
        continue;
      }
      conclusion = '已人工确认';
      hypotheses.push({ label: `人工确认的根因（归档第 ${current.revision} 版）`, text, references: refs });
      hypotheses.push({ label: '适用条件', text: current.applicability });
    } else if (item.status === 'contradicted' && report.status === 'retracted') {
      hypotheses.push({ label: '已撤回，不能作为当前根因', text, references: refs });
    } else if (item.status === 'candidate' && report.status === 'unconfirmed' && !invalidCitations) {
      hypotheses.push({ label: refs.length ? '候选分析，待验证' : '候选分析，缺少证据引用', text, references: refs });
    }
  }
  if (invalidCitations) {
    gaps.add(`部分引用无法核对，相关条目未采用。${invalid.size ? `请复查：${[...invalid].join('、')}` : ''}`);
  }
  if (conclusion === '归档证据待核对') gaps.add('归档内容或证据未能完整核对，本报告不列为已确认根因。');
  if (report.status === 'retracted') gaps.add('历史案例已撤回，当前调查没有已确认根因。');
  for (const text of report.gaps) {
    if (report.invalid_evidence_ids.length && text.startsWith('回复中存在无法回查的证据引用：')) continue;
    gaps.add(text);
  }
  if (!facts.length) facts.push(index.length
    ? { label: '取证进度', text: `已保存 ${index.length} 条可回查的工具结果，尚无可单列的现场事实。` }
    : { text: '暂无可列出的现场事实，请核对证据索引和缺口。' });
  if (!hypotheses.length) hypotheses.push({ text: '暂无可交接的根因判断。' });
  if (!gaps.size) gaps.add('当前报告未列出其他缺口。');
  const next = new Set<string>();
  if (!index.length) next.add('核对故障时间、服务和环境，补充异常请求对应的日志或其他现场证据。');
  else if (invalidCitations || conclusion === '归档证据待核对') next.add('先核对引用、原文和归档版本，再判断根因是否成立。');
  for (const text of report.next_steps) {
    if (!index.length && text.startsWith('打开证据原文，')) continue;
    next.add(text);
  }
  if (!next.size) next.add('复核现场证据，补齐缺失信息并记录验证结果。');

  const document: Handoff = {
    investigationId, runId, generatedAt: report.generated_at, progress, conclusion,
    citations: invalidCitations ? '引用异常' : index.length ? '可回查' : '暂无引用',
    sections: [
      { title: '症状与影响', items: summary }, { title: '事实', items: facts },
      { title: '假设', items: hypotheses }, { title: '缺口', items: [...gaps].map((text) => ({ text })) },
      { title: '下一步', items: [...next].map((text) => ({ text })) },
    ],
    index,
  };
  return { document, originals };
}
