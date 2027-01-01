import type { RefObject } from 'react';
import type { ComposerMode } from '../type';
import { MAX_SOURCE_COUNT, type SourceAttachment } from '../sources';

const DEVELOPER_MODES = {
  chat: { label: '普通聊天', action: '预览消息' },
  diagnose_workflow: { label: '工作流诊断', action: '预览工作流' },
  diagnose_structured: { label: '结构化诊断', action: '预览请求' },
  extract_fault: { label: '提取故障要素', action: '预览请求' },
  approval: { label: '审批联调', action: '运行审批联调' },
} satisfies Record<Exclude<ComposerMode, 'diagnose_agent'>, { label: string; action: string }>;

const selectClass =
  'composer-select h-9 max-w-full rounded-lg border border-line-strong bg-surface pr-8 pl-3 text-xs leading-5 text-body transition hover:border-accent-line focus-visible:outline-2 focus-visible:outline-accent-line disabled:opacity-50';

export default function Toolbar({ inputRef, ...props }: {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  prompt: string;
  onPromptChange: (v: string) => void;
  loading: boolean;
  stopping: boolean;
  syncUnavailable: boolean;
  hasInvestigation: boolean;
  mode: ComposerMode;
  onModeChange: (mode: ComposerMode) => void;
  streamMode: boolean;
  onStreamModeChange: (stream: boolean) => void;
  onSubmit: () => void;
  onStop: () => void;
  onCancel?: () => void;
  mockError: string;
  onMockErrorChange: (v: string) => void;
  sources: SourceAttachment[];
  readingSources: boolean;
  sourceError: string;
  onSourceSelected: (files: File[]) => void;
  onSourceRemove: (index?: number) => void;
  viewAction?: { label: string; onClick: () => void };
}) {
  const { mode, hasInvestigation } = props;
  const approvalDemo = mode === 'approval';
  const canSend = !props.loading && !(mode === 'diagnose_agent' &&
    (props.syncUnavailable || props.readingSources || props.sourceError)) &&
    (approvalDemo || props.prompt.trim().length > 0);
  let inputLabel = '故障描述';
  let placeholder = '粘贴报错或描述故障现象…';
  let action = '预览并诊断';
  if (mode !== 'diagnose_agent') {
    action = DEVELOPER_MODES[mode].action;
    if (mode === 'chat') {
      inputLabel = '聊天消息';
      placeholder = '输入聊天消息…';
    }
  } else if (hasInvestigation) {
    inputLabel = '追问或补充信息';
    placeholder = '继续追问或补充故障信息…';
    action = '预览追问';
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (!canSend) return;
        props.onSubmit();
        inputRef.current?.focus({ preventScroll: true });
      }}
      className="rounded-2xl border border-line bg-surface px-3 transition focus-within:border-accent-line"
    >
      {approvalDemo ? (
        <p className="px-3 py-3 text-sm leading-6 text-secondary">使用内置工单样例测试审批流程。</p>
      ) : (
        <textarea
          ref={inputRef}
          rows={1}
          className="block max-h-[min(10rem,25dvh)] min-h-12 w-full resize-none overflow-y-auto overscroll-y-contain border-x border-transparent bg-transparent px-3 pt-3 pb-2 text-base leading-6 text-foreground [field-sizing:content] placeholder:text-subtle focus:outline-none sm:text-sm"
          value={props.prompt}
          onChange={(event) => props.onPromptChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing || event.keyCode === 229) return;
            if (event.key !== 'Enter' || event.shiftKey) return;
            event.preventDefault();
            if (canSend) event.currentTarget.form?.requestSubmit();
          }}
          aria-label={inputLabel}
          placeholder={placeholder}
        />
      )}

      {mode === 'diagnose_agent' && (
        <div className="flex flex-wrap items-center gap-2 border-t border-line px-3 py-2 text-xs">
          <label className="min-h-8 cursor-pointer rounded-md px-2 py-1.5 text-secondary ring-1 ring-line-strong transition hover:bg-interactive has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-50">
            <input
              type="file"
              multiple
              accept=".log,.txt,.jsonl,.ndjson,text/plain"
              className="sr-only"
              disabled={props.loading || props.readingSources || props.sources.length >= MAX_SOURCE_COUNT}
              onChange={(event) => {
                props.onSourceSelected(Array.from(event.target.files ?? []));
                event.currentTarget.value = '';
              }}
            />
            {props.readingSources ? '正在读取…' : '选择日志文件'}
          </label>
          {props.sources.map((source, index) => (
            <span key={`${index}:${source.name}`} className="flex min-w-0 items-center gap-1.5 rounded-md bg-accent-tint px-2 py-1.5 text-accent">
              <span className="max-w-[min(13rem,54vw)] truncate" title={source.name}>{source.name}</span>
              <span className="shrink-0 text-[11px] text-muted">{Math.ceil(source.bytes / 1024)} KiB</span>
              <button type="button" aria-label={`移除已选择日志 ${source.name}`} disabled={props.readingSources}
                onClick={() => props.onSourceRemove(index)} className="px-1 text-muted hover:text-foreground">×</button>
            </span>
          ))}
          {props.sourceError && <span role="alert" className="min-w-0 text-danger [overflow-wrap:anywhere]">
            未加入本次选择。{props.sourceError}
            <button type="button" onClick={() => props.onSourceRemove()} className="ml-1 underline">忽略本次选择</button>
          </span>}
          {!props.sources.length && !props.sourceError && <span className="text-subtle">
            可同时选择部署和业务日志 · UTF-8，每轮最多 {MAX_SOURCE_COUNT} 个，每个 5 MiB、20 万行
          </span>}
        </div>
      )}

      {mode === 'chat' && (
        <div className="flex flex-wrap gap-x-3 gap-y-2 pb-2 text-xs text-muted">
          <label className="flex items-center gap-2">
            响应方式
            <select
              disabled={props.loading}
              value={props.streamMode ? 'stream' : 'once'}
              onChange={(event) => props.onStreamModeChange(event.target.value === 'stream')}
              className={selectClass}
            >
              <option value="stream">流式</option>
              <option value="once">非流式</option>
            </select>
          </label>
          <label className="flex items-center gap-2">
            模拟故障
            <select
              disabled={props.loading}
              value={props.mockError}
              onChange={(event) => props.onMockErrorChange(event.target.value)}
              className={selectClass}
            >
              <option value="">正常请求</option>
              <option value="auth">401 鉴权失败</option>
              <option value="rate_limit">429 请求受限</option>
              <option value="upstream">5xx 上游错误</option>
              <option value="timeout">超时</option>
              <option value="connection">断连</option>
            </select>
          </label>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 pb-3">
        <select
          aria-label="运行模式"
          value={mode}
          disabled={props.loading}
          onChange={(event) => props.onModeChange(event.target.value as ComposerMode)}
          className={selectClass}
        >
          <option value="diagnose_agent">Agent 调查</option>
          <optgroup label="开发工具">
            {Object.entries(DEVELOPER_MODES).map(([value, { label }]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </optgroup>
        </select>

        {props.viewAction && (
          <button
            type="button"
            onClick={props.viewAction.onClick}
            disabled={props.loading}
            className="min-h-9 rounded-md px-2 py-1.5 text-xs text-secondary transition hover:bg-interactive disabled:opacity-40"
          >
            {props.viewAction.label}
          </button>
        )}

        <div className="ml-auto flex items-center gap-2">
          <span className="hidden text-xs text-subtle lg:inline">
            {props.loading ? 'Esc 停止' : !approvalDemo && 'Enter 预览 · Shift + Enter 换行'}
          </span>
          {props.loading && props.onCancel && (
            <button
              type="button"
              onClick={props.onCancel}
              disabled={props.stopping}
              title="保留已取得的资料，结束本轮。可新发追问。"
              className="min-h-9 rounded-lg px-2 text-xs text-secondary hover:bg-interactive disabled:opacity-50"
            >
              取消本轮
            </button>
          )}
          {props.loading ? (
            <button
              type="button"
              onClick={props.onStop}
              disabled={props.stopping}
              aria-keyshortcuts="Escape"
              title={props.onCancel ? '停止后可重试本轮（Esc）' : 'Esc 停止'}
              className="flex min-h-9 items-center gap-1.5 rounded-lg bg-interactive px-3.5 text-xs font-medium text-foreground ring-1 ring-line-strong transition hover:bg-interactive-hover disabled:opacity-50"
            >
              <span aria-hidden="true" className="h-2 w-2 rounded-[2px] bg-danger-line" />
              {props.stopping ? '处理中…' : '停止'}
            </button>
          ) : (
            <button
              type="submit"
              disabled={!canSend}
              aria-haspopup={approvalDemo ? undefined : 'dialog'}
              title={approvalDemo ? undefined : 'Enter 预览，Shift + Enter 换行'}
              className="min-h-9 rounded-lg bg-action px-3.5 text-xs font-semibold text-on-action transition hover:bg-action-hover disabled:bg-interactive disabled:text-subtle"
            >
              {action}
            </button>
          )}
        </div>
      </div>
    </form>
  );
}
