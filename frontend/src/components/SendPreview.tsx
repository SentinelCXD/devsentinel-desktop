import { useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { backendOrigin, textPage, type SendRequest } from '../submission';
import { sourceByteSize } from '../sources';
import type { AuthorizedSource } from '../knowledge';

const secondary = 'min-h-9 rounded-lg border border-line-strong px-3 text-xs font-medium text-secondary hover:bg-interactive disabled:opacity-40';
const link = 'cursor-pointer text-xs text-accent hover:underline';
const labels = {
  diagnose_agent: 'Agent 调查', diagnose_workflow: '工作流诊断', diagnose_structured: '结构化诊断',
  extract_fault: '提取故障要素', chat: '普通聊天 · 流式', chat_once: '普通聊天 · 非流式',
};

export function PreviewText({ text }: { text: string }) {
  const [page, setPage] = useState(0);
  const { count, content } = textPage(text, page);
  return <>
    <pre key={page} tabIndex={0}
      className="mt-1 max-h-56 overflow-auto overscroll-contain rounded-lg bg-inset p-3 font-mono text-xs leading-5 whitespace-pre-wrap [overflow-wrap:anywhere]">
      {text ? content : '（空文件）'}
    </pre>
    {count > 1 && <div className="mt-1 flex items-center justify-end gap-2 text-xs text-muted">
      <button type="button" className={secondary} disabled={page === 0} onClick={() => setPage(page - 1)}>上一页</button>
      <select className="min-h-9 rounded-md bg-canvas px-2" aria-label="原文页码" value={page}
        onChange={(event) => setPage(Number(event.target.value))}>
        {Array.from({ length: count }, (_, i) => <option key={i} value={i}>{i + 1} / {count}</option>)}
      </select>
      <button type="button" className={secondary} disabled={page === count - 1} onClick={() => setPage(page + 1)}>下一页</button>
    </div>}
  </>;
}

type DialogProps = {
  apiUrl: string;
  onCancel: () => void;
  onSend: () => void;
};

export function SendPreview({ apiUrl, label, children, action, disabled, mock, onCancel, onSend }: DialogProps & {
  label: string; children: ReactNode; action: string; disabled?: boolean; mock?: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const titleId = useId();
  const warningId = useId();
  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    title.current?.focus({ preventScroll: true });
    return () => element.close();
  }, []);

  return <dialog ref={dialog} aria-labelledby={titleId} aria-describedby={warningId}
    onKeyDown={(event) => { if (event.key === 'Escape') event.stopPropagation(); }}
    onCancel={(event) => { event.preventDefault(); onCancel(); }}
    className="m-auto max-h-[calc(100dvh-2rem)] w-2xl max-w-[calc(100%-2rem)] flex-col overflow-hidden rounded-xl border border-line-strong bg-surface p-0 text-sm leading-6 text-body shadow-xl [overflow-wrap:anywhere] backdrop:bg-scrim open:flex">
    <header className="flex flex-wrap items-baseline justify-between gap-x-3 border-b border-line px-4 py-3 sm:px-6">
      <h2 id={titleId} tabIndex={-1} ref={title} className="font-semibold text-foreground outline-none sm:text-base">发送前预览</h2>
      <span className="text-xs text-muted">{label}</span>
    </header>
    <div className="min-h-0 space-y-4 overflow-y-auto overscroll-contain px-4 py-4 sm:px-6">
      <div className="rounded-lg bg-warning-tint px-3 py-2.5 text-xs leading-5 text-warning" id={warningId}>
        <p className="font-semibold">接收后端：<bdi>{backendOrigin(apiUrl, document.baseURI)}</bdi></p>
        <p>{mock ? '模拟故障仍会向后端提交消息，本次不调用模型。'
          : '后端可能调用云端模型。桌面端无法核实模型地址或预览后续每次调用。已发出的内容无法收回。'}</p>
      </div>
      {children}
    </div>
    <footer className="flex flex-wrap items-center justify-end gap-2 border-t border-line px-4 py-3 sm:px-6">
      <button type="button" className={secondary} onClick={onCancel}>取消发送</button>
      <button type="button" disabled={disabled} onClick={onSend}
        className="min-h-9 rounded-lg bg-action px-3.5 text-xs font-semibold text-on-action hover:bg-action-hover disabled:bg-interactive disabled:text-subtle">
        {action}
      </button>
    </footer>
  </dialog>;
}

export default function RequestPreview({ request, retry, savedSources, ...props }: DialogProps & {
  request: SendRequest; retry: boolean; savedSources?: AuthorizedSource[];
}) {
  const { endpoint, body } = request;
  const target = body.messages.at(-1)?.investigation;
  const [checked, setChecked] = useState<boolean[]>([]);
  const files = useMemo(() => body.sources?.map((file) => ({ ...file, bytes: sourceByteSize(file.content) })) ?? [], [body]);
  const pending = files.filter((_, i) => !checked[i]).length;
  const agent = endpoint === 'diagnose_agent';
  const continued = target && (retry || target.id !== target.turn_id);
  const previous = body.messages.slice(0, -1);
  return <SendPreview {...props} label={`${labels[endpoint]}${retry ? ' · 重试' : continued ? ' · 追问' : ''}`}
    mock={Boolean(body.mock_error)} disabled={pending > 0} action={retry ? '确认重试' : '确认发送'}>
    <section>
      <h3 className="font-medium text-foreground">本次消息</h3>
      <PreviewText text={body.messages.at(-1)!.content} />
      {previous.length > 0 && <details className="mt-2">
        <summary className={link}>同时发送的聊天记录 · {previous.length} 条</summary>
        {previous.map((message, index) => <div key={index} className="mt-2 text-xs text-muted">
          {message.role === 'user' ? '用户' : '助手'}
          <PreviewText text={message.content} />
        </div>)}
      </details>}
      {body.incident_context && <details className="mt-2" open>
        <summary className={link}>事故范围与关联标识</summary>
        <PreviewText text={JSON.stringify(body.incident_context, null, 2)} />
      </details>}
      {target && <details className="mt-2 text-xs leading-5 text-muted">
        <summary className={link}>调查和轮次 ID</summary>
        <p>调查：{target.id}</p><p>轮次：{target.turn_id}</p>
      </details>}
    </section>
    {files.length > 0 && <section className="space-y-2">
      <h3 className="font-medium text-foreground">本次上传 · {files.length} 个文件</h3>
      <p className="text-xs leading-5 text-muted">
        后端会保存完整文本，后续追问仍可读取。请逐个核对；如需移除，取消发送后修改选择。
      </p>
      {files.map((file, i) => <div key={i} className="rounded-lg border border-line px-3 py-2 text-xs">
        <label className="flex cursor-pointer items-start gap-2">
          <input type="checkbox" checked={Boolean(checked[i])} className="mt-1"
            onChange={(event) => {
              const next = [...checked];
              next[i] = event.target.checked;
              setChecked(next);
            }} />
          <span>本次上传 {i + 1} · <bdi className="font-medium">{file.name}</bdi> · {file.bytes.toLocaleString()} 字节</span>
        </label>
        <details className="mt-1 ml-5">
          <summary className={link}>查看上传全文</summary>
          <PreviewText text={file.content} />
        </details>
      </div>)}
      <p role="status" className="text-xs text-muted">{pending ? `还有 ${pending} 个文件待核对` : '已逐个核对本次上传'}</p>
    </section>}
    {continued && <section className="space-y-1 text-xs leading-5 text-secondary">
      <h3 className="text-sm font-medium text-foreground">后端可继续使用本调查的历史消息、证据和日志</h3>
      {savedSources ? <details>
        <summary className={link}>上次同步的来源 · {savedSources.length} 个</summary>
        {savedSources.map((row) => <p key={row.source_id}><bdi>{row.name}</bdi> · {row.lines} 行 · {row.source_id}</p>)}
      </details> : <p>尚未取得完整来源列表。请先在「证据与历史案例」中核对。</p>}
    </section>}
    {!body.mock_error && <section className="space-y-1 border-t border-line pt-3 text-xs leading-5 text-secondary">
      <h3 className="text-sm font-medium text-foreground">模型可能收到的内容</h3>
      {agent ? <>
        <p>消息、事故范围、文件名和摘要标识，以及工具读取的日志、代码或变更片段。关联历史案例可能包含署名和证据节选。</p>
        <p>本轮可多次调用模型和工具，包括子调查及阶段性报告。停止或取消本轮会保留已取得的资料。</p>
      </> : endpoint === 'diagnose_workflow'
        ? <p>消息、提取的故障要素和后端检索的日志片段。工作流会多次调用模型。</p>
        : <p>上述消息和系统提示。后端在请求失败或结构校验失败时可能重试。</p>}
    </section>}
  </SendPreview>;
}
