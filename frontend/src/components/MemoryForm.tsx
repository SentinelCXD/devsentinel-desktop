import { useState, type FormEvent } from 'react';
import { knowledgeRequest, type Evidence, type HistoricalCase } from '../knowledge';
import type { IncidentContext } from '../incident';
import { reviewEvidence } from '../submission';
import { PreviewText, SendPreview } from './SendPreview';

const fields = [
  ['service', '服务', 100], ['symptom', '故障症状', 1000], ['root_cause', '确认的根因', 2000],
  ['applicability', '适用条件与仍需核对的限制', 1000], ['confirmed_by', '确认署名', 100],
  ['reason', '本次确认、更正或撤回的原因', 1000],
] as const;
type FieldName = typeof fields[number][0];

export default function MemoryForm({ apiUrl, investigationId, runId, symptom, evidence, context, current, onSaved }: {
  apiUrl: string;
  investigationId: string;
  runId: string;
  symptom: string;
  evidence: Evidence[];
  context?: IncidentContext | null;
  current: HistoricalCase | null;
  onSaved: (message: string) => void;
}) {
  const [draft, setDraft] = useState<Record<FieldName, string>>({
    service: current?.service ?? '', symptom: current?.symptom ?? symptom,
    root_cause: current?.root_cause ?? '', applicability: current?.applicability ?? '',
    confirmed_by: current?.confirmed_by ?? '', reason: '',
  });
  const [selected, setSelected] = useState<string[]>(current?.evidence.map((row) => row.evidence_id) ?? []);
  const [confirmed, setConfirmed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [failed, setFailed] = useState(false);
  const [preview, setPreview] = useState<{ body: string; evidence: Evidence[]; context?: IncidentContext | null } | null>(null);
  const ready = confirmed && !saving && fields.every(([name]) => draft[name].trim()) && selected.length > 0;
  const inputClass = 'mt-1 w-full rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-foreground focus-visible:outline-accent-line';

  const write = async (retract = false) => {
    if (!ready) return;
    if (!retract && !preview) return;
    setPreview(null);
    setSaving(true);
    setMessage('');
    setFailed(false);
    try {
      const source = current?.investigation_id ?? investigationId;
      const path = retract && current ? `/memory/${current.case_id}/retract` : `/investigations/${source}/memory`;
      const body = retract ? JSON.stringify({
        confirmed_by: draft.confirmed_by, reason: draft.reason,
        expected_revision: current?.revision, confirm: true,
      }) : preview!.body;
      await knowledgeRequest(`${apiUrl}${path}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
      });
      setConfirmed(false);
      const notice = retract ? '案例已撤回，后续调查将停止召回；旧版本已保留。' : '案例已保存，可在后续相关调查中召回。';
      setMessage(notice);
      onSaved(notice);
    } catch (error) {
      setFailed(true);
      setMessage(error instanceof Error ? error.message : '案例未保存，请重试。');
    } finally {
      setSaving(false);
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!ready || preview) return;
    try {
      const rows = reviewEvidence(current?.investigation_id ?? investigationId, selected, evidence);
      const body = JSON.stringify({
        ...draft, run_id: runId, evidence_ids: selected, expected_revision: current?.revision ?? 0, confirm: true,
      }, null, 2);
      setPreview({ body, evidence: rows, context });
    } catch (error) {
      setFailed(true);
      setMessage(error instanceof Error ? error.message : '无法核对证据，请重新读取。');
    }
  };

  return <>
    <form onSubmit={submit} className="space-y-3 border-t border-line pt-4" aria-label="历史案例确认">
      <h3 className="font-medium text-foreground">{current ? '更正或撤回历史案例' : '确认根因并归档'}</h3>
      <p className="text-xs leading-5 text-muted">保存前会使用所选原文进行一次模型复核。请核对事实后明确确认；工单批准不会自动归档。</p>
      {current && <p className="text-xs text-muted">第 {current.revision} 版 · {current.status === 'active' ? '有效' : '已撤回，重新保存需确认'}</p>}
      {current && <p className="text-xs text-muted">正在编辑：{current.service} · {current.symptom}</p>}
      <fieldset disabled={saving} className="grid gap-3 sm:grid-cols-2">
        {fields.map(([name, label, maxLength]) => (
          <label key={name} className={`block text-xs text-muted ${name === 'root_cause' || name === 'applicability' ? 'sm:col-span-2' : ''}`}>
            {label}
            {name === 'root_cause' || name === 'applicability'
              ? <textarea className={inputClass} rows={3} required maxLength={maxLength} value={draft[name]}
                  onChange={(event) => setDraft((previous) => ({ ...previous, [name]: event.target.value }))} />
              : <input className={inputClass} required maxLength={maxLength} value={draft[name]}
                  onChange={(event) => setDraft((previous) => ({ ...previous, [name]: event.target.value }))} />}
          </label>
        ))}
      </fieldset>
      <fieldset disabled={saving} className="space-y-2">
        <legend className="mb-2 text-xs font-medium text-foreground">作为本次根因依据的现场证据（最多 8 条）</legend>
        {evidence.length === 0 && <p className="text-xs text-muted">尚未取得现场证据，先继续调查。</p>}
        {evidence.map((row) => <div key={row.evidence_id}><label className="flex items-start gap-2 text-xs text-muted">
          <input type="checkbox" className="mt-0.5" checked={selected.includes(row.evidence_id)}
            disabled={!selected.includes(row.evidence_id) && selected.length >= 8}
            onChange={(event) => setSelected((previous) => event.target.checked
              ? [...previous, row.evidence_id] : previous.filter((id) => id !== row.evidence_id))} />
          <span className="min-w-0 break-words">{row.evidence_id} · {row.source}</span>
        </label><details className="ml-5 mt-1 text-xs text-muted">
          <summary className="cursor-pointer">核对这条原文</summary>
          <pre className="mt-1 whitespace-pre-wrap break-words leading-5">{row.observation}</pre>
        </details></div>)}
      </fieldset>
      <label className="flex items-start gap-2 text-xs leading-5 text-body">
        <input type="checkbox" className="mt-1" checked={confirmed} disabled={saving} onChange={(event) => setConfirmed(event.target.checked)} />
        <span>我已核对所选原文与上述信息，明确确认本次保存或撤回；保存的案例可供后续调查参考。</span>
      </label>
      <div className="flex flex-wrap gap-2">
        <button type="submit" aria-haspopup="dialog" disabled={!ready} className="rounded-lg bg-action px-3 py-2 text-xs font-medium text-on-action hover:bg-action-hover disabled:opacity-40">
          {saving ? '正在处理…' : '预览复核内容'}
        </button>
        {current?.status === 'active' && <button type="button" disabled={!ready}
          onClick={() => void write(true)} className="rounded-lg border border-line px-3 py-2 text-xs text-body disabled:opacity-40">
          按填写原因撤回案例
        </button>}
      </div>
      {message && <p role={failed ? 'alert' : 'status'} className="text-xs leading-5 text-body">{message}</p>}
    </form>
    {preview && <SendPreview apiUrl={apiUrl} label="案例归档 · 模型复核" onCancel={() => setPreview(null)}
      action={current ? '复核并保存新版本' : '复核并确认归档'} onSend={() => void write()}>
      <section>
        <h3 className="font-medium text-foreground">提交给后端的归档信息</h3>
        <PreviewText text={preview.body} />
        <p className="mt-2 text-xs leading-5 text-secondary">
          署名和原因随归档信息保存。本次复核不单独传入这两项；后续相关调查可能向模型提供署名和案例节选。
        </p>
      </section>
      <section className="space-y-2">
        <h3 className="font-medium text-foreground">模型复核范围</h3>
        <p className="text-xs leading-5 text-secondary">模型复核使用候选根因、已记录的事故范围和以下 {preview.evidence.length} 条证据。</p>
        {preview.context && <details>
          <summary className="cursor-pointer text-xs text-accent">来源调查的事故范围</summary>
          <PreviewText text={JSON.stringify(preview.context, null, 2)} />
        </details>}
        {preview.evidence.map((row) => <details key={row.evidence_id}>
          <summary className="cursor-pointer text-xs text-accent">{row.evidence_id} · {row.tool ?? row.source}</summary>
          {row.args && <>
            <h4 className="mt-2 text-xs font-medium text-foreground">工具参数</h4>
            <PreviewText text={JSON.stringify(row.args, null, 2)} />
          </>}
          <h4 className="mt-2 text-xs font-medium text-foreground">证据原文</h4>
          <PreviewText text={row.observation} />
        </details>)}
      </section>
    </SendPreview>}
  </>;
}
