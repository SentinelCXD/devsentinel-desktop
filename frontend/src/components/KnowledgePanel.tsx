import { useEffect, useRef, useState } from 'react';
import { knowledgeRequest, runStatusLabels, type AuthorizedSource, type HistoricalCase, type Knowledge } from '../knowledge';
import MemoryForm from './MemoryForm';
import AttributionPanel from './AttributionPanel';
import type { IncidentContext } from '../incident';

export default function KnowledgePanel({ apiUrl, investigationId, runId, question, busy, onBudgetReports, onIncidentContext, onUnknownUsage, onSources }: {
  apiUrl: string; investigationId: string; runId: string; question: string; busy: boolean;
  onBudgetReports?: (investigationId: string, reports: Record<string, string>) => void;
  onIncidentContext?: (investigationId: string, context: IncidentContext | null | undefined) => void;
  onUnknownUsage?: (runId: string | null) => void;
  onSources?: (snapshot?: { runId: string; sources: AuthorizedSource[] }) => void;
}) {
  const [knowledge, setKnowledge] = useState<Knowledge | null>(null);
  const [cases, setCases] = useState<HistoricalCase[]>([]);
  const [editing, setEditing] = useState<HistoricalCase | null>(null);
  const [editorKnowledge, setEditorKnowledge] = useState<Knowledge | null>(null);
  const editorRequest = useRef<AbortController | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    if (busy) return;
    const controller = new AbortController();
    Promise.all([
      knowledgeRequest<Knowledge>(`${apiUrl}/investigations/${investigationId}/knowledge`, { signal: controller.signal }),
      knowledgeRequest<{ cases: HistoricalCase[] }>(`${apiUrl}/memory`, { signal: controller.signal }),
    ]).then(([state, memories]) => {
      if (controller.signal.aborted) return;
      setKnowledge(state);
      const sources = state.sources;
      onSources?.(sources?.every((row) => row.investigation_id === investigationId) ? { runId, sources } : undefined);
      onIncidentContext?.(investigationId, state.incident_context);
      onUnknownUsage?.(state.usage.some((row) => row.run_id === runId && row.total_tokens === null) ? runId : null);
      setCases(memories.cases);
      setError('');
      const reports = state.budget_reports ?? (state.budget_report && state.usage.at(-1)?.run_id === runId
        ? { [runId]: state.budget_report } : {});
      if (Object.keys(reports).length > 0) onBudgetReports?.(investigationId, reports);
    }).catch((failure) => {
      if (controller.signal.aborted) return;
      onSources?.(undefined);
      setError(failure instanceof Error ? failure.message : '资料暂时无法读取。');
    });
    return () => { controller.abort(); editorRequest.current?.abort(); };
  }, [apiUrl, investigationId, runId, busy, refresh, onBudgetReports, onIncidentContext, onUnknownUsage, onSources]);

  const editCase = async (row: HistoricalCase) => {
    editorRequest.current?.abort();
    const controller = new AbortController();
    editorRequest.current = controller;
    setEditing(row);
    setEditorKnowledge(null);
    setNotice('');
    try {
      const source = await knowledgeRequest<Knowledge>(`${apiUrl}/investigations/${row.investigation_id}/knowledge`, { signal: controller.signal });
      if (!controller.signal.aborted) setEditorKnowledge(source);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : '来源调查无法读取。');
    }
  };
  const current = editing ? editorKnowledge?.case ?? editing : knowledge?.case ?? null;
  const evidence = (editing ? editorKnowledge?.evidence : knowledge?.evidence) ?? [];
  const revisions = (editing ? editorKnowledge?.revisions : knowledge?.revisions) ?? [];
  const confirmationRun = editing ? editorKnowledge?.usage.at(-1)?.run_id ?? editing.confirmation_run_id ?? runId : runId;
  const usage = knowledge?.usage ?? [];
  const knownTokens = usage.reduce((sum, row) => sum + row.known_total_tokens, 0);
  const calls = usage.reduce((sum, row) => sum + row.sdk_requests, 0);
  const unknown = usage.some((row) => row.total_tokens === null);
  const latestRun = knowledge?.runs?.find((item) => item.run_id === runId);
  const runLabel = latestRun && runStatusLabels[latestRun.status];
  const rca = knowledge?.rca_report;
  const rcaStatus = rca?.status === 'confirmed' ? '已确认归档'
    : rca?.status === 'retracted' ? '已撤回' : '待验证';
  const rcaStatusClass = rca?.status === 'confirmed' ? 'text-success'
    : rca?.status === 'retracted' ? 'text-danger' : 'text-warning';

  return (
    <details className="rounded-xl border border-line bg-surface px-4 py-3 text-sm">
      <summary className="cursor-pointer font-medium text-foreground">
        证据与历史案例
        {rca?.assertions.some((a) => a.kind === 'fact' && a.text.startsWith('【')) &&
          <span className="ml-2 text-xs font-normal text-accent">含发布与影响归因</span>}
      </summary>
      <div className="mt-4 space-y-4">
        {notice && <p role="status" className="text-xs text-body">{notice}</p>}
        {busy && <p role="status" className="text-xs text-muted">调查进行中，结束后可核对证据和确认根因。</p>}
        {error && <div role="alert" className="text-xs text-body">{error}
          <button type="button" onClick={() => setRefresh((value) => value + 1)} className="ml-2 underline">重新读取</button>
        </div>}
        {!knowledge && !error && !busy && <p role="status" className="text-xs text-muted">正在读取调查资料…</p>}
        {knowledge && <>
          <p className="text-xs leading-5 text-muted">本调查模型调用 {calls} 次 · {unknown ? `总用量未知，已知 ${knownTokens} token` : `${knownTokens} token`}（含子调查与归档复核）</p>
          {!busy && runLabel && latestRun && <p className="text-xs leading-5 text-muted">服务端运行：{runLabel} · 第 {latestRun.attempt} 次尝试 · 已保存 {latestRun.last_event_seq} 个事件</p>}
          {knowledge.incident_context && <p className="text-xs leading-5 text-muted">证据按各轮事故范围快照关联；所填环境、时间和发布版本仍需核对工具原文。</p>}
          {(knowledge.sources?.length ?? 0) > 0 && <section aria-label="授权来源" className="rounded-lg border border-line bg-canvas p-3">
            <h3 className="font-medium text-foreground">本调查授权来源 · {knowledge.sources?.length}</h3>
            <p className="mt-1 text-xs leading-5 text-muted">后端已保存这些文件的文本。继续追问时仍能读取，工具返回的片段可能发送给模型。</p>
            <div className="mt-2 space-y-2">
              {knowledge.sources?.map((source) => (
                <div key={source.source_id} className="text-xs leading-5 text-secondary">
                  <p className="break-words">{source.source_id} · {source.name}</p>
                  <p className="text-muted">{source.lines} 行 · {Math.ceil(source.bytes / 1024)} KiB · SHA-256 {source.sha256.slice(0, 12)}…</p>
                </div>
              ))}
            </div>
          </section>}
          {rca && <section aria-label="RCA 结论" className="space-y-3 rounded-lg border border-line bg-canvas p-3 [overflow-wrap:anywhere]">
            <div className="flex items-center justify-between gap-3">
              <h3 className="font-medium text-foreground">RCA 结论</h3>
              <span className={`text-xs font-medium ${rcaStatusClass}`}>{rcaStatus}</span>
            </div>
            <p className="whitespace-pre-wrap break-words text-sm leading-6 text-body">{rca.summary}</p>
            {rca.citation_status === 'invalid' && (
              <p role="alert" className="text-xs leading-5 text-danger">
                有无法回查的引用：{rca.invalid_evidence_ids.join('、')}。该回复不能作为已确认根因。
              </p>
            )}
            {rca.assertions.filter((item) => item.kind === 'hypothesis').map((item, index) => (
              <div key={`${item.status}-${index}`} className="rounded-md border border-line px-2.5 py-2 text-xs">
                <p className="font-medium text-subtle">
                  {item.status === 'confirmed' ? '已确认假设' : item.status === 'contradicted' ? '已撤回假设' : '候选假设'}
                </p>
                <p className="mt-1 whitespace-pre-wrap break-words leading-5 text-secondary">{item.text}</p>
                {item.evidence_ids.length > 0 && (
                  <p className="mt-1 text-muted">
                    证据：
                    {item.evidence_ids.map((id) => <a key={id} href={`#evidence-${id}`} className="ml-1 underline">{id}</a>)}
                  </p>
                )}
              </div>
            ))}
            <AttributionPanel report={rca} context={knowledge.incident_context} records={knowledge.evidence}
              sources={knowledge.sources} />
            {rca.gaps.length > 0 && <div>
              <p className="text-xs font-medium text-subtle">缺口</p>
              <ul className="mt-1 list-disc space-y-1 pl-4 text-xs leading-5 text-secondary">
                {rca.gaps.map((gap) => <li key={gap}>{gap}</li>)}
              </ul>
            </div>}
            {rca.next_steps.length > 0 && <div>
              <p className="text-xs font-medium text-subtle">下一步验证</p>
              <ol className="mt-1 list-decimal space-y-1 pl-4 text-xs leading-5 text-secondary">
                {rca.next_steps.map((step) => <li key={step}>{step}</li>)}
              </ol>
            </div>}
          </section>}
          {knowledge.budget_report && !onBudgetReports && <section aria-label="预算停止后的阶段性报告" className="rounded-lg border border-line bg-canvas p-3">
            <h3 className="font-medium text-foreground">已有证据的阶段性报告</h3>
            <p className="mt-2 whitespace-pre-wrap break-words text-xs leading-6 text-body">{knowledge.budget_report}</p>
          </section>}
          <section aria-label="本次现场证据" className="space-y-2">
            <h3 className="font-medium text-foreground">本次现场证据 · {knowledge.evidence.length}</h3>
            {knowledge.evidence.length === 0 && <p className="text-xs text-muted">尚无可归档的工具证据。</p>}
            {knowledge.evidence.map((row) => <details id={`evidence-${row.evidence_id}`} tabIndex={-1} key={row.evidence_id} className="scroll-mt-3 rounded-lg border border-line px-3 py-2 text-xs [overflow-wrap:anywhere] target:border-accent-line">
              <summary className="cursor-pointer break-words text-body">{row.evidence_id} · {row.source}</summary>
              {row.incident_context && <p className="mt-2 break-words text-muted">调查范围：{row.incident_context.service ?? '服务未知'} · {row.incident_context.environment ?? '环境未知'} · {row.incident_context.release_id ?? '发布版本未知'}（用户声明）</p>}
              <pre className="mt-2 whitespace-pre-wrap break-words font-mono leading-5 text-muted">{row.observation}</pre>
            </details>)}
          </section>
          {editing && <button type="button" onClick={() => { editorRequest.current?.abort(); setEditing(null); }} className="text-xs text-muted underline">返回当前调查的案例</button>}
          {editing && !editorKnowledge && <p role="status" className="text-xs text-muted">正在读取案例来源与修订记录…</p>}
          {!busy && (editing ? editorKnowledge !== null : knowledge.usage.length > 0) && <>
            <MemoryForm key={`${current?.case_id ?? investigationId}:${current?.revision ?? 0}`}
              apiUrl={apiUrl} investigationId={investigationId} runId={confirmationRun} symptom={question}
              current={current} evidence={evidence}
              context={(editing ? editorKnowledge : knowledge)?.incident_context}
              onSaved={(message) => { setNotice(message); setEditing(null); setRefresh((value) => value + 1); }} />
          </>}
          {revisions.length > 0 && <details className="text-xs text-muted">
            <summary className="cursor-pointer">当前案例的修订记录 · {revisions.length}</summary>
            <ol className="mt-2 space-y-2">{revisions.map((row) => <li key={row.revision}>
              第 {row.revision} 版 · {row.status === 'active' ? '有效' : '撤回'} · {row.retracted_by ?? row.confirmed_by}
              <p className="mt-1 whitespace-pre-wrap">{row.reason}：{row.root_cause}</p>
            </li>)}</ol>
          </details>}
        </>}
        <section aria-label="历史案例列表" className="space-y-2 border-t border-line pt-3">
          <h3 className="font-medium text-foreground">本机历史案例 · {cases.length}</h3>
          <p className="text-xs leading-5 text-muted">有效案例会作为相关调查的历史参考；每次故障仍需核对现场证据。</p>
          {cases.length === 0 && <p className="text-xs text-muted">尚未确认保存历史案例。</p>}
          {cases.map((row) => <div key={row.case_id} className="rounded-lg border border-line px-3 py-2 text-xs">
            <p className="font-medium text-body">{row.service} · {row.symptom}</p>
            <p className="mt-1 whitespace-pre-wrap leading-5 text-muted">{row.root_cause}</p>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-muted">
              <span>第 {row.revision} 版 · {row.status === 'active' ? '有效' : '已撤回'}</span>
              <button type="button" disabled={busy} onClick={() => void editCase(row)} className="underline disabled:opacity-40">更正或撤回</button>
            </div>
          </div>)}
        </section>
      </div>
    </details>
  );
}
