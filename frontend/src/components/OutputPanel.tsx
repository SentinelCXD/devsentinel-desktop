import type { Usage } from '../type';
import UsageChips from './UsageChips';

// 输出面板：头部状态指示 + 正文 + usage 胶囊行
export default function OutputPanel({ output, loading, streamMode, usage }: {
  output: string;
  loading: boolean;
  streamMode: boolean;
  usage: Usage | null;
}) {
  // 空闲且无内容：只给一个轻量的空态提示，不画大面积空框
  if (!output && !loading) {
    return (
      <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-zinc-800 py-16 text-center">
        <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-full bg-zinc-900 ring-1 ring-zinc-800">
          <svg viewBox="0 0 24 24" className="h-4 w-4 text-zinc-500" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="11" cy="11" r="7" />
            <path d="M20 20l-3.5-3.5" />
          </svg>
        </div>
        <p className="text-sm text-zinc-400">输入故障描述，发起诊断</p>
        <p className="mt-1 text-xs text-zinc-600">Agent 会读日志、搜代码、查 git 变更定位根因</p>
      </div>
    );
  }

  return (
    <section className="overflow-hidden rounded-2xl border border-zinc-800 bg-zinc-900/40">
      <div className="flex items-center justify-between px-5 pt-4">
        <div className="flex items-center gap-2">
          <span className={`h-1.5 w-1.5 rounded-full ${loading ? 'animate-pulse bg-sky-400' : 'bg-emerald-500'}`} />
          <span className="text-xs font-medium text-zinc-400">{loading ? 'Agent 排查中…' : '排查结果'}</span>
        </div>
        <span className="font-mono text-[10px] text-zinc-600">{streamMode ? 'SSE · stream' : 'HTTP · json'}</span>
      </div>
      <div className="min-h-40 px-5 py-4 text-sm leading-7 whitespace-pre-wrap text-zinc-200">
        {output || (
          <span className="text-zinc-600">{streamMode ? '正在接收响应…' : '模型生成中，请稍候…'}</span>
        )}
        {loading && output && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-sky-400/80 align-text-bottom" />}
      </div>
      {usage && (
        <div className="border-t border-zinc-800/70 px-5 py-3">
          <UsageChips usage={usage} />
        </div>
      )}
    </section>
  );
}
