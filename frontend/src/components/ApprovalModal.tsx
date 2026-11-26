import type { StreamEvent } from '../type';

// 审批事件：从 StreamEvent 里抽出来，App 持有同款状态传进来
export type ApprovalEvent = Extract<StreamEvent, { type: 'approval_required' }>;

// 风险等级徽章：write 黄色（有副作用），danger 红色（高危）
const LEVEL_BADGE: Record<ApprovalEvent['level'], { label: string; cls: string }> = {
  write: { label: 'write · 有副作用', cls: 'bg-amber-500/10 text-amber-300 border-amber-500/30' },
  danger: { label: 'danger · 高危操作', cls: 'bg-red-500/10 text-red-300 border-red-500/30' },
};

// 参数是 JSON 字符串就格式化成多行，解析失败原样展示（与 Timeline 的 prettyArgs 同约定）
function prettyArgs(args: string | Record<string, unknown>): string {
  return typeof args === 'string' ? (() => {
    try {
      return JSON.stringify(JSON.parse(args), null, 2);
    } catch {
      return args;
    }
  })() : JSON.stringify(args, null, 2);
}

// 人工审批弹窗：Agent 想执行 write/danger 级工具时挂起等决定。
// 不点「批准」绝不执行；「拒绝」后后端把错误 observation 喂回模型继续排查
export default function ApprovalModal({ approval, onResolve }: {
  approval: ApprovalEvent;
  onResolve: (approved: boolean) => void;
}) {
  const badge = LEVEL_BADGE[approval.level];
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm">
      <div className="mx-4 w-full max-w-lg overflow-hidden rounded-2xl border border-zinc-800 bg-zinc-900 shadow-2xl shadow-black/50">
        <div className="flex items-center gap-2.5 px-5 pt-5">
          <span className="flex h-7 w-7 items-center justify-center rounded-full bg-amber-500/10 ring-1 ring-amber-500/30">
            <svg viewBox="0 0 24 24" className="h-3.5 w-3.5 text-amber-400" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 9v4M12 17h.01M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" />
            </svg>
          </span>
          <span className="text-sm font-semibold text-zinc-100">工具执行审批</span>
          <span className={`ml-auto rounded-md border px-2 py-0.5 text-[10px] ${badge.cls}`}>{badge.label}</span>
        </div>

        <div className="space-y-3 px-5 py-4">
          <p className="text-xs leading-5 text-zinc-400">
            Agent 请求执行
            <code className="mx-1 rounded bg-zinc-800 px-1.5 py-0.5 font-mono text-zinc-100">{approval.name}</code>
            ，该工具为 <code className="font-mono text-zinc-300">{approval.level}</code> 级，需要你确认后才会执行。
          </p>
          <div>
            <div className="mb-1 text-[11px] text-zinc-500">参数</div>
            <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap rounded-lg bg-zinc-950/80 p-3 font-mono text-[11px] leading-5 text-zinc-300 ring-1 ring-zinc-800">
              {prettyArgs(approval.args)}
            </pre>
          </div>
        </div>

        <div className="flex justify-end gap-2 border-t border-zinc-800/70 bg-zinc-950/30 px-5 py-3">
          <button
            type="button"
            onClick={() => onResolve(false)}
            className="rounded-lg px-4 py-1.5 text-xs text-zinc-300 ring-1 ring-zinc-700 transition hover:bg-zinc-800"
          >
            拒绝
          </button>
          <button
            type="button"
            onClick={() => onResolve(true)}
            className="rounded-lg bg-amber-500 px-4 py-1.5 text-xs font-medium text-zinc-950 transition hover:bg-amber-400"
          >
            批准执行
          </button>
        </div>
      </div>
    </div>
  );
}
