import type { LLMErrorInfo } from '../type';

// 错误态 banner：独立于 output 渲染，retryable 时才给「重试」按钮
export default function ErrorBanner({ error, loading, onRetry }: {
  error: LLMErrorInfo;
  loading: boolean;
  onRetry?: () => void;
}) {
  return (
    <div className="flex items-center gap-3 rounded-xl border border-danger-line/30 bg-danger-tint px-4 py-3 text-sm">
      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-danger-line" />
      <span className="min-w-0 flex-1 text-danger">{error.message}</span>
      <code className="shrink-0 font-mono text-[11px] text-danger">{error.code}</code>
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
