import type { Usage } from '../type';
import UsageChips from './UsageChips';

// 输出面板：头部状态指示 + 正文 + usage 胶囊行
export default function OutputPanel({ output, loading, streamMode, usage, chat = false }: {
  output: string;
  loading: boolean;
  streamMode: boolean;
  usage: Usage | null;
  chat?: boolean;
}) {
  // 空闲且无内容：只给一个轻量的空态提示，不画大面积空框
  if (!output && !loading) {
    return (
      <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-line py-16 text-center">
        <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-full bg-surface ring-1 ring-line">
          <svg viewBox="0 0 24 24" className="h-4 w-4 text-subtle" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="11" cy="11" r="7" />
            <path d="M20 20l-3.5-3.5" />
          </svg>
        </div>
        <p className="text-sm text-muted">输入故障描述，发起诊断</p>
        <p className="mt-1 text-xs text-subtle">Agent 会读日志、搜代码、查 git 变更定位根因</p>
      </div>
    );
  }

  return (
    <section aria-label={chat ? 'Agent 回复' : undefined} className="overflow-hidden rounded-2xl border border-line bg-surface">
      {!chat && (
        <div className="flex items-center justify-between px-5 pt-4">
          <div className="flex items-center gap-2">
            <span className={`h-1.5 w-1.5 rounded-full ${loading ? 'animate-pulse bg-accent-line' : 'bg-success'}`} />
            <span className="text-xs font-medium text-muted">{loading ? 'Agent 排查中…' : '排查结果'}</span>
          </div>
          <span className="font-mono text-[10px] text-subtle">{streamMode ? 'SSE · stream' : 'HTTP · json'}</span>
        </div>
      )}
      <div className={`text-sm leading-7 whitespace-pre-wrap [overflow-wrap:anywhere] text-body ${chat ? 'px-4 py-3 sm:px-5' : 'min-h-40 px-5 py-4'}`}>
        {output || (
          <span className="text-muted">{chat ? '正在排查…' : streamMode ? '正在接收响应…' : '模型生成中，请稍候…'}</span>
        )}
        {loading && output && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-accent-line align-text-bottom" />}
      </div>
      {usage && (
        <div className="border-t border-line px-5 py-3">
          <UsageChips usage={usage} />
        </div>
      )}
    </section>
  );
}
