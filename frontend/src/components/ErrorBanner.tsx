import type { LLMErrorInfo } from '../type';
import { isBudgetStop } from '../replyOutcome';

// 错误态 banner：独立于 output 渲染，retryable 时才给「重试」按钮
export default function ErrorBanner({ error, loading, onRetry }: {
  error: LLMErrorInfo;
  loading: boolean;
  onRetry?: () => void;
}) {
  if (isBudgetStop(error)) {
    return (
      <div role="status" className="space-y-2 rounded-xl border border-warning-line/30 bg-warning-tint px-4 py-3 text-sm text-warning">
        <p>本轮已达到预算，已停止新增调查。可核对已有证据，或补充信息继续追问。</p>
        <details className="text-xs">
          <summary className="cursor-pointer">技术详情</summary>
          <p className="mt-1 break-words">{error.message}</p>
          <code className="break-all">{error.code}</code>
        </details>
      </div>
    );
  }
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3 rounded-xl border border-danger-line/30 bg-danger-tint px-4 py-3 text-sm">
      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-danger-line" />
      <span className="min-w-0 flex-1 break-words text-danger">{error.message}</span>
      <code className="max-w-full break-all font-mono text-[11px] text-danger">{error.code}</code>
      {error.retryable && onRetry && (
        <button
          onClick={onRetry}
          disabled={loading}
          className="shrink-0 rounded-md px-2.5 py-1 text-xs text-danger ring-1 ring-danger-line/40 transition hover:bg-danger-tint disabled:opacity-50"
        >
          重试
        </button>
      )}
    </div>
  );
}
