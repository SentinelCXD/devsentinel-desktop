import { useState } from 'react';
import type { TimelineStep, ToolItem, ToolStatus } from '../timeline';

const TOOL_STATUS: Record<ToolStatus, { dot: string; text: string; textCls: string }> = {
  running: { dot: 'bg-sky-400 animate-pulse', text: '执行中', textCls: 'text-sky-400/80' },
  awaiting_approval: { dot: 'bg-amber-400 animate-pulse', text: '待审批', textCls: 'text-amber-400' },
  done: { dot: 'bg-emerald-500', text: '完成', textCls: 'text-zinc-500' },
  error: { dot: 'bg-red-500', text: '失败', textCls: 'text-red-400' },
  cancelled: { dot: 'bg-zinc-600', text: '已取消', textCls: 'text-zinc-600' },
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

const codeBlock = 'whitespace-pre-wrap rounded-lg bg-zinc-950/80 p-3 font-mono text-[11px] leading-5 ring-1 ring-zinc-800/80';

function ToolRow({ tool }: { tool: ToolItem }) {
  const st = TOOL_STATUS[tool.status];
  return (
    <details className="group rounded-lg border border-zinc-800/80 bg-zinc-900/60 transition open:bg-zinc-900">
      <summary className="flex cursor-pointer list-none items-center gap-2.5 px-3 py-2 text-xs select-none">
        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${st.dot}`} />
        <span className="font-mono text-zinc-200">{tool.name}</span>
        <span className={`ml-auto ${st.textCls}`}>{st.text}</span>
        <span className="text-zinc-600 transition-transform group-open:rotate-90">›</span>
      </summary>
      <div className="space-y-2.5 px-3 pb-3">
        <div>
          <div className="mb-1 text-[11px] text-zinc-500">参数</div>
          <pre className={`${codeBlock} text-zinc-300`}>{prettyArgs(tool.args)}</pre>
        </div>
        {tool.result !== undefined && (
          <div>
            <div className="mb-1 text-[11px] text-zinc-500">结果</div>
            <pre className={`${codeBlock} max-h-64 overflow-y-auto ${tool.status === 'error' ? 'text-red-300' : 'text-zinc-300'}`}>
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
      {!isLast && <span className="absolute top-6 bottom-0 left-[9px] w-px bg-zinc-800" />}
      <span
        className={`absolute top-0.5 left-0 flex h-5 w-5 items-center justify-center rounded-full font-mono text-[10px] ring-1 ${
          running ? 'bg-sky-500/10 text-sky-300 ring-sky-500/50' : 'bg-zinc-900 text-zinc-500 ring-zinc-700'
        }`}
      >
        {running ? <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-sky-400" /> : index + 1}
      </span>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        disabled={!hasBody}
        className="flex w-full items-center gap-2 py-0.5 text-left text-sm disabled:cursor-default"
      >
        <span className="font-medium text-zinc-200">{step.label}</span>
        {step.tools.length > 0 && <span className="text-[11px] text-zinc-500">· {step.tools.length} 次工具调用</span>}
        {isEmptyStep && (
          <span className="rounded px-1.5 py-0.5 text-[10px] text-zinc-400 ring-1 ring-zinc-700">无工具调用</span>
        )}
        <span className="ml-auto font-mono text-[11px] text-zinc-600 tabular-nums">{running ? '进行中…' : duration}</span>
        {hasBody && <span className={`text-zinc-600 transition-transform ${open ? 'rotate-90' : ''}`}>›</span>}
      </button>

      {open && hasBody && (
        <div className="mt-2 space-y-2">
          {step.thought && (
            <p className="border-l border-violet-500/40 pl-3 text-xs leading-5 whitespace-pre-wrap text-zinc-400">{step.thought}</p>
          )}
          {isEmptyStep && <p className="text-xs text-zinc-500">该步骤未记录工具调用。诊断内容与错误见页面对应区域。</p>}
          {step.tools.map((tool, i) => (
            <ToolRow key={tool.id ?? i} tool={tool} />
          ))}
          {step.outputs.map((data, i) => (
            <pre key={i} className={`${codeBlock} max-h-64 overflow-y-auto text-zinc-300`}>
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
    <section className="rounded-2xl border border-zinc-800 bg-zinc-900/40 px-5 py-4">
      <div className="mb-4 flex items-center justify-between">
        <span className="text-xs font-medium text-zinc-400">排查时间线</span>
        <span className="text-[11px] text-zinc-600">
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
