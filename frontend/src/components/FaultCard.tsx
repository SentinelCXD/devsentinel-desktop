import type { FaultInfo, Usage } from '../type';
import UsageChips from './UsageChips';

const SEVERITY_COLOR = {
  low: 'text-zinc-300 ring-zinc-600/50 bg-zinc-500/10',
  medium: 'text-amber-300 ring-amber-500/30 bg-amber-500/10',
  high: 'text-orange-300 ring-orange-500/30 bg-orange-500/10',
  critical: 'text-red-300 ring-red-500/30 bg-red-500/10',
} as const;

// 故障要素卡片：severity 染色徽章 + 字段网格 + 关键词标签
export default function FaultCard({ data, usage }: { data: FaultInfo; usage: Usage | null }) {
  return (
    <section className="overflow-hidden rounded-2xl border border-zinc-800 bg-zinc-900/40 text-sm">
      <div className="flex items-center justify-between px-5 pt-4">
        <span className="text-xs font-medium text-zinc-500">故障要素</span>
        <span className={`rounded-md px-2 py-0.5 font-mono text-[11px] ring-1 ${SEVERITY_COLOR[data.severity]}`}>
          {data.severity}
        </span>
      </div>
      <dl className="grid grid-cols-[5rem_1fr] gap-x-4 gap-y-3 px-5 py-4">
        <dt className="pt-0.5 text-xs text-zinc-500">服务</dt>
        <dd className="font-mono text-zinc-100">{data.service}</dd>
        <dt className="pt-0.5 text-xs text-zinc-500">错误类型</dt>
        <dd className="font-mono text-zinc-200">{data.error_type}</dd>
        <dt className="pt-1 text-xs text-zinc-500">关键词</dt>
        <dd className="flex flex-wrap gap-1.5">
          {data.keywords.map((k, i) => (
            <code key={i} className="rounded-md bg-zinc-800/80 px-2 py-0.5 font-mono text-xs text-zinc-300">{k}</code>
          ))}
        </dd>
      </dl>
      {usage && (
        <div className="border-t border-zinc-800/70 px-5 py-3">
          <UsageChips usage={usage} />
        </div>
      )}
    </section>
  );
}
