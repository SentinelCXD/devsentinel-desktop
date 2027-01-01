import { useEffect, useId, useRef, useState } from 'react';
import { prepareHandoff, type HandoffTarget } from '../handoff';
import { createHandoffFile, saveHandoff, type HandoffFile } from '../handoffExport';
import { knowledgeRequest, type Knowledge } from '../knowledge';

type Preview = ReturnType<typeof prepareHandoff> & { file: HandoffFile };
const secondaryButton = 'min-h-9 rounded-lg border border-line-strong px-3 text-xs font-medium text-secondary hover:bg-interactive disabled:opacity-50';
const dialogStyle = 'm-auto max-h-[calc(100dvh-2rem)] max-w-[calc(100%-2rem)] flex-col overflow-hidden rounded-xl border border-line-strong bg-surface p-0 text-body shadow-xl backdrop:bg-scrim open:flex';

function Report({ preview }: { preview: Preview }) {
  const { document: report, originals } = preview;
  const evidenceDialog = useRef<HTMLDialogElement>(null);
  const [number, setNumber] = useState(0);
  const entry = report.index[number - 1];
  const openEvidence = (n: number) => {
    setNumber(n);
    evidenceDialog.current?.showModal();
  };
  const conclusionStyle = report.conclusion === '已人工确认' ? 'text-success'
    : report.conclusion === '已撤回' ? 'text-danger' : 'text-warning';

  return <>
    <div className="space-y-2 pb-4 text-xs leading-5 text-muted">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className={`text-sm font-semibold ${conclusionStyle}`}>{report.conclusion}</span>
        <span className={report.citations === '引用异常' ? 'font-medium text-danger' : ''}>
          {report.citations === '可回查' ? `${report.index.length} 条证据可回查` : report.citations}
        </span>
        <span>{report.progress}</span>
      </div>
      <p>生成时间：{report.generatedAt}</p>
      <details>
        <summary className="cursor-pointer text-accent hover:underline">调查与轮次 ID</summary>
        <p>调查 ID：{report.investigationId}</p>
        <p>截至轮次：{report.runId}</p>
      </details>
    </div>
    {report.sections.map(({ title, items }) => {
      const List = title === '下一步' ? 'ol' : 'ul';
      return <section key={title} className="border-t border-line py-4">
        <h3 className="mb-2 font-semibold text-foreground">{title}</h3>
        <List className={`space-y-2 pl-5 text-secondary marker:text-muted ${List === 'ol' ? 'list-decimal' : 'list-disc'}`}>
          {items.map((item, i) => <li key={i}>
            {item.label && <strong className="font-medium text-body">{item.label}：</strong>}
            <span className="whitespace-pre-wrap">{item.text}</span>
            {item.references?.map((n) => <button key={n} type="button" aria-haspopup="dialog"
              aria-label={`查看证据 ${n} 原文`} title={report.index[n - 1].id} onClick={() => openEvidence(n)}
              className="ml-1.5 rounded bg-accent-tint px-1.5 text-xs leading-6 text-accent hover:underline">
              [{n}]
            </button>)}
          </li>)}
        </List>
      </section>;
    })}
    <section className="border-t border-line pt-4">
      <h3 className="mb-2 font-semibold text-foreground">证据索引</h3>
      {!report.index.length && <p className="text-secondary">暂无可回查的证据。</p>}
      <ol className="space-y-2 text-xs leading-5">
        {report.index.map((row, i) => <li key={row.id}>
          <button type="button" aria-haspopup="dialog" onClick={() => openEvidence(i + 1)}
            className="w-full rounded-lg border border-line bg-canvas px-3 py-2 text-left hover:border-accent-line">
            <span className="font-medium text-accent">[{i + 1}] {row.tool} · 查看原文</span>
            {row.location && <span className="block text-secondary">{row.location}</span>}
            <span className="block text-muted">{row.id} · 轮次 {row.runId}</span>
          </button>
        </li>)}
      </ol>
    </section>
    <dialog ref={evidenceDialog} aria-label="证据原文" className={`${dialogStyle} w-3xl`}
      onClose={(event) => { event.stopPropagation(); setNumber(0); }}>
      <header className="flex items-center justify-between gap-3 border-b border-line p-4">
        <div>
          <h3 className="font-semibold text-foreground">证据 [{number}] · {entry?.tool}</h3>
          <p className="text-xs text-muted">仅供本机核对，以下工具原文不随报告导出。</p>
        </div>
        <button type="button" onClick={() => evidenceDialog.current?.close()}
          className={`${secondaryButton} shrink-0`}>返回报告</button>
      </header>
      {entry && <div className="overflow-y-auto overscroll-contain p-4 text-xs leading-5">
        <p>{entry.id} · 轮次 {entry.runId}</p>
        <p className="text-muted">{entry.location}</p>
        <pre className="mt-3 rounded-lg bg-inset p-3 whitespace-pre-wrap">{originals.get(entry.id)?.observation}</pre>
      </div>}
    </dialog>
  </>;
}

const saveMessages = {
  saving: '正在保存…',
  cancelled: '已取消保存。',
  saved: '交接报告已保存。',
  download: '已发起下载，请在下载记录中确认。',
  failed: '保存失败，请检查目标位置或复制 Markdown 源文。',
};

export default function HandoffButton({ apiUrl, busy, investigationId, runId, question }:
  HandoffTarget & { apiUrl: string; busy: boolean }) {
  const titleId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState('');
  const [source, setSource] = useState(false);
  const [saveState, setSaveState] = useState<keyof typeof saveMessages | null>(null);
  const saving = saveState === 'saving';

  useEffect(() => () => request.current?.abort(), []);

  const load = async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setError('');
    if (!dialog.current?.open) dialog.current?.showModal();
    try {
      // 重新读取归档和撤回状态。打开后只使用这份快照，导出不会换成未预览的新内容。
      const knowledge = await knowledgeRequest<Knowledge>(`${apiUrl}/investigations/${investigationId}/knowledge`, {
        cache: 'no-store', signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]),
      });
      if (controller.signal.aborted) return;
      const result = prepareHandoff(knowledge, { investigationId, runId, question });
      setPreview({ ...result, file: createHandoffFile(result.document) });
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof Error && failure.name === 'Error'
        ? failure.message : '无法读取调查资料，请检查本机服务后重试。');
    }
  };

  const save = async () => {
    if (!preview || saving) return;
    setSaveState('saving');
    try {
      setSaveState(await saveHandoff(preview.file));
    } catch {
      setSaveState('failed');
    }
  };

  return <>
    <button type="button" aria-haspopup="dialog" aria-label="交接报告" disabled={busy} onClick={() => void load()}
      title={busy ? '本轮结束后可预览交接报告' : '整理成交接记录，预览并导出 Markdown'}
      className={`${secondaryButton} shrink-0 max-[400px]:px-2 disabled:max-[480px]:hidden`}>
      交接<span className="max-[400px]:hidden">报告</span>
    </button>
    <dialog ref={dialog} aria-labelledby={titleId} className={`${dialogStyle} w-3xl text-sm leading-6 [overflow-wrap:anywhere]`}
      onKeyDown={(event) => { if (event.key === 'Escape') event.stopPropagation(); }}
      onCancel={(event) => { if (saving) event.preventDefault(); }}
      onClose={() => {
        request.current?.abort();
        setPreview(null);
        setError('');
        setSource(false);
        setSaveState(null);
      }}>
      <header className="flex flex-wrap items-center gap-1 border-b border-line px-3 py-3 sm:gap-2 sm:px-6">
        <h2 id={titleId} className="mr-auto font-semibold text-foreground sm:text-base">交接报告预览</h2>
        {preview && <button type="button" onClick={() => setSource(!source)}
          className="min-h-9 px-1 text-xs text-accent hover:underline">{source ? '返回预览' : 'Markdown 源文'}</button>}
        <button type="button" aria-label="关闭交接报告" onClick={() => dialog.current?.close()}
          disabled={saving} className={secondaryButton}>关闭</button>
      </header>
      {error ? <div className="space-y-3 p-6">
        <p role="alert" className="text-danger">{error}</p>
        <button type="button" onClick={() => void load()} className={secondaryButton}>重新读取</button>
      </div> : !preview ? <p role="status" className="p-6 text-muted">正在读取本次调查的报告和证据…</p> : <>
        <div hidden={source} tabIndex={0} className="overflow-y-auto overscroll-contain px-4 py-5 sm:px-6">
          <Report preview={preview} />
        </div>
        {source && <pre aria-label="Markdown 源文" tabIndex={0}
          className="overflow-y-auto overscroll-contain bg-canvas p-4 font-mono text-xs leading-5 whitespace-pre-wrap sm:p-6">
          {preview.file.markdown}
        </pre>}
        <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-3 sm:px-6">
          <div className="min-w-0 flex-1 text-xs leading-5 text-muted">
            <p>证据仅导出索引。分享前请检查描述和分析中的敏感信息。</p>
            {saveState && <p role={saveState === 'failed' ? 'alert' : 'status'}
              className={saveState === 'failed' ? 'text-danger' : 'text-body'}>{saveMessages[saveState]}</p>}
          </div>
          <button type="button" onClick={() => void save()} disabled={saving}
            className="min-h-9 rounded-lg bg-action px-3.5 text-xs font-semibold text-on-action hover:bg-action-hover disabled:opacity-50">
            导出 Markdown
          </button>
        </footer>
      </>}
    </dialog>
  </>;
}
