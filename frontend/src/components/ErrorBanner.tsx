import type { LLMErrorInfo } from '../type';

// 错误态 banner：独立于 output 渲染，retryable 时才给「重试」按钮
export default function ErrorBanner({ error, loading, onRetry }: {
  error: LLMErrorInfo;
  loading: boolean;
  onRetry: () => void;
}) {
  return (
    <div className="flex items-center gap-3 rounded-xl border border-red-500/20 bg-red-500/5 px-4 py-3 text-sm">
      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-red-400" />
      <span className="min-w-0 flex-1 text-red-200/90">{error.message}</span>
      <code className="shrink-0 font-mono text-[11px] text-red-400/70">{error.code}</code>
      {error.retryable && (
        <button
          onClick={onRetry}
          disabled={loading}
          className="shrink-0 rounded-md px-2.5 py-1 text-xs text-red-300 ring-1 ring-red-500/30 transition hover:bg-red-500/10 disabled:opacity-50"
        >
          重试
        </button>
      )}
    </div>
  );
}
