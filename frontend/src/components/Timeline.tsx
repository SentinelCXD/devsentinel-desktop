import { useState } from 'react';
import type { TimelineStep, ToolItem, ToolStatus } from '../timeline';

const TOOL_STATUS: Record<ToolStatus, { dot: string; text: string; textCls: string }> = {
  running: { dot: 'bg-accent-line animate-pulse', text: '执行中', textCls: 'text-accent' },
  awaiting_approval: { dot: 'bg-warning-line animate-pulse', text: '待审批', textCls: 'text-warning' },
  done: { dot: 'bg-success', text: '完成', textCls: 'text-subtle' },
  error: { dot: 'bg-danger-line', text: '失败', textCls: 'text-danger' },
  cancelled: { dot: 'bg-subtle', text: '已取消', textCls: 'text-muted' },
  no_result: { dot: 'bg-subtle', text: '未返回结果', textCls: 'text-muted' },
};

// 参数是 JSON 字符串就格式化成多行，解析失败（模型给了非法 JSON）原样展示
function prettyArgs(args: string): string {
  try {
    return JSON.stringify(JSON.parse(args), null, 2);
  } catch {
    return args;
  }
}

const formatDuration = (ms: number) => (ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`);

const codeBlock = 'whitespace-pre-wrap [overflow-wrap:anywhere] rounded-lg bg-inset p-3 font-mono text-[11px] leading-5 ring-1 ring-line';

function ToolRow({ tool }: { tool: ToolItem }) {
  const st = TOOL_STATUS[tool.status];
  return (
    <details className="group rounded-lg border border-line bg-surface transition open:bg-surface">
      <summary className="flex cursor-pointer list-none items-center gap-2.5 px-3 py-2 text-xs select-none">
        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${st.dot}`} />
        <span className="min-w-0 font-mono [overflow-wrap:anywhere] text-body">{tool.name}</span>
        <span className={`ml-auto shrink-0 ${st.textCls}`}>{st.text}</span>
        <span className="text-subtle transition-transform group-open:rotate-90">›</span>
      </summary>
      <div className="space-y-2.5 px-3 pb-3">
        <div>
          <div className="mb-1 text-[11px] text-subtle">参数</div>
          <pre className={`${codeBlock} text-secondary`}>{prettyArgs(tool.args)}</pre>
        </div>
        {tool.result !== undefined && (
          <div>
            <div className="mb-1 text-[11px] text-subtle">结果</div>
            <pre className={`${codeBlock} max-h-64 overflow-y-auto ${tool.status === 'error' ? 'text-danger' : 'text-secondary'}`}>
              {tool.result}
            </pre>
          </div>
        )}
      </div>
    </details>
  );
}

function StepItem({ step, index, isLast }: { step: TimelineStep; index: number; isLast: boolean }) {
  // 每一步自己管展开状态：默认展开，用户收起后不会被后续事件重置
  const [open, setOpen] = useState(true);
  const running = step.status === 'running';
  const duration = step.endedAt ? formatDuration(step.endedAt - step.startedAt) : null;
  // 没有工具记录不能证明答案生成成功，异常和取消也会关闭步骤。
  const isEmptyStep = step.status === 'done' && step.tools.length === 0 && !step.thought && step.outputs.length === 0;
  const hasBody = step.thought || step.tools.length > 0 || step.outputs.length > 0 || isEmptyStep;

  return (
    <li className="relative pb-4 pl-8 last:pb-0">
      {/* 竖线：连到下一步，最后一步不画 */}
      {!isLast && <span className="absolute top-6 bottom-0 left-[9px] w-px bg-interactive" />}
      <span
        className={`absolute top-0.5 left-0 flex h-5 w-5 items-center justify-center rounded-full font-mono text-[10px] ring-1 ${
          running ? 'bg-accent-tint text-accent ring-accent-line/50' : 'bg-surface text-subtle ring-line-strong'
        }`}
      >
        {running ? <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent-line" /> : index + 1}
      </span>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        disabled={!hasBody}
        aria-expanded={hasBody ? open : undefined}
        className="flex w-full items-center gap-2 py-0.5 text-left text-sm disabled:cursor-default"
      >
        <span className="font-medium text-body">{step.label}</span>
        {step.tools.length > 0 && <span className="text-[11px] text-subtle">· {step.tools.length} 次工具调用</span>}
        {isEmptyStep && (
          <span className="rounded px-1.5 py-0.5 text-[10px] text-muted ring-1 ring-line-strong">无工具调用</span>
        )}
        <span className="ml-auto font-mono text-[11px] text-subtle tabular-nums">{running ? '进行中…' : duration}</span>
        {hasBody && <span className={`text-subtle transition-transform ${open ? 'rotate-90' : ''}`}>›</span>}
      </button>

      {open && hasBody && (
        <div className="mt-2 space-y-2">
          {step.thought && (
            <p className="border-l border-reasoning/55 pl-3 text-xs leading-5 whitespace-pre-wrap [overflow-wrap:anywhere] text-muted">{step.thought}</p>
          )}
          {isEmptyStep && <p className="text-xs text-subtle">该步骤未记录工具调用。诊断内容与错误见页面对应区域。</p>}
          {step.tools.map((tool, i) => (
            <ToolRow key={tool.id ?? i} tool={tool} />
          ))}
          {step.outputs.map((data, i) => (
            <pre key={i} className={`${codeBlock} max-h-64 overflow-y-auto text-secondary`}>
              {typeof data === 'string' ? data : JSON.stringify(data, null, 2)}
            </pre>
          ))}
        </div>
      )}
    </li>
  );
}

// 排查时间线：每一步的思考 / 工具调用 / 结果，可展开
export default function Timeline({ steps }: { steps: TimelineStep[] }) {
  if (steps.length === 0) return null;
  const toolCount = steps.reduce((n, s) => n + s.tools.length, 0);
  return (
    <section className="rounded-2xl border border-line bg-surface px-5 py-4">
      <div className="mb-4 flex items-center justify-between">
        <span className="text-xs font-medium text-muted">排查时间线</span>
        <span className="text-[11px] text-subtle">
          {steps.length} 步 · {toolCount} 次工具调用
        </span>
      </div>
      <ol>
        {steps.map((step, i) => (
          <StepItem key={`${step.name}-${i}`} step={step} index={i} isLast={i === steps.length - 1} />
        ))}
      </ol>
    </section>
  );
}
