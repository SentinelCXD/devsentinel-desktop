import type { StreamEvent } from '../type';

// 审批事件：从 StreamEvent 里抽出来，App 持有同款状态传进来
export type ApprovalEvent = Extract<StreamEvent, { type: 'approval_required' }>;

// 风险等级徽章：write 黄色（有副作用），danger 红色（高危）
const LEVEL_BADGE: Record<ApprovalEvent['level'], { label: string; cls: string }> = {
  write: { label: 'write · 有副作用', cls: 'bg-warning-tint text-warning border-warning-line/40' },
  danger: { label: 'danger · 高危操作', cls: 'bg-danger-tint text-danger border-danger-line/40' },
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
export default function ApprovalModal({ approval, onResolve, onStop, onCancel, stopping, commandError }: {
  approval: ApprovalEvent;
  onResolve: (approved: boolean) => void;
  onStop: () => void;
  onCancel?: () => void;
  stopping: boolean;
  commandError: string;
}) {
  const badge = LEVEL_BADGE[approval.level];
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-scrim backdrop-blur-sm">
      <div className="mx-4 w-full max-w-lg overflow-hidden rounded-2xl border border-line bg-surface shadow-2xl shadow-scrim">
        <div className="flex flex-wrap items-center gap-2 px-4 pt-4 sm:px-5 sm:pt-5">
          <span className="flex h-7 w-7 items-center justify-center rounded-full bg-warning-tint ring-1 ring-warning-line/40">
            <svg viewBox="0 0 24 24" className="h-3.5 w-3.5 text-warning" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 9v4M12 17h.01M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" />
            </svg>
          </span>
          <span className="text-sm font-semibold text-foreground">工具执行审批</span>
          <span className={`ml-auto rounded-md border px-2 py-0.5 text-[10px] ${badge.cls}`}>{badge.label}</span>
        </div>

        <div className="space-y-3 px-4 py-4 sm:px-5">
          <p className="text-xs leading-5 text-muted">
            Agent 请求执行
            <code className="mx-1 rounded bg-interactive px-1.5 py-0.5 font-mono text-foreground">{approval.name}</code>
            ，该工具为 <code className="font-mono text-secondary">{approval.level}</code> 级，需要你确认后才会执行。
          </p>
          <div>
            <div className="mb-1 text-[11px] text-subtle">参数</div>
            <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap rounded-lg bg-inset p-3 font-mono text-[11px] leading-5 text-secondary ring-1 ring-line [overflow-wrap:anywhere]">
              {prettyArgs(approval.args)}
            </pre>
          </div>
          {commandError && <p role="alert" className="text-xs text-warning">{commandError}</p>}
        </div>

        <fieldset disabled={stopping} className="flex flex-wrap justify-end gap-2 border-t border-line bg-inset px-4 py-3 disabled:opacity-60 sm:px-5">
          {onCancel && <button type="button" onClick={onCancel} title="结束本轮并保留已取得的资料，可新发追问。"
            className="min-h-9 rounded-lg px-3 text-xs text-secondary transition hover:bg-interactive">取消本轮</button>}
          <button
            type="button"
            onClick={onStop}
            title="停止后可重试本轮"
            className="mr-auto min-h-9 rounded-lg px-3 text-xs text-secondary transition hover:bg-interactive"
          >
            停止本轮
          </button>
          <button
            type="button"
            onClick={() => onResolve(false)}
            className="min-h-9 rounded-lg px-4 text-xs text-secondary ring-1 ring-line-strong transition hover:bg-interactive"
          >
            拒绝
          </button>
          <button
            type="button"
            onClick={() => onResolve(true)}
            className="min-h-9 rounded-lg bg-warning-action px-4 text-xs font-medium text-on-warning transition hover:bg-warning-hover"
          >
            批准执行
          </button>
        </fieldset>
      </div>
    </div>
  );
}
