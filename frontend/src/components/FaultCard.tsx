import type { FaultInfo, Usage } from '../type';
import UsageChips from './UsageChips';

const SEVERITY_COLOR = {
  low: 'text-secondary ring-line-strong bg-interactive',
  medium: 'text-warning ring-warning-line/40 bg-warning-tint',
  high: 'text-elevated-risk ring-elevated-risk/40 bg-elevated-risk-tint',
  critical: 'text-danger ring-danger-line/40 bg-danger-tint',
} as const;

// 故障要素卡片：severity 染色徽章 + 字段网格 + 关键词标签
export default function FaultCard({ data, usage }: { data: FaultInfo; usage: Usage | null }) {
  return (
    <section className="overflow-hidden rounded-2xl border border-line bg-surface text-sm">
      <div className="flex items-center justify-between px-5 pt-4">
        <span className="text-xs font-medium text-subtle">故障要素</span>
        <span className={`rounded-md px-2 py-0.5 font-mono text-[11px] ring-1 ${SEVERITY_COLOR[data.severity]}`}>
          {data.severity}
        </span>
      </div>
      <dl className="grid grid-cols-[5rem_1fr] gap-x-4 gap-y-3 px-5 py-4">
        <dt className="pt-0.5 text-xs text-subtle">服务</dt>
        <dd className="font-mono text-foreground">{data.service}</dd>
        <dt className="pt-0.5 text-xs text-subtle">错误类型</dt>
        <dd className="font-mono text-body">{data.error_type}</dd>
        <dt className="pt-1 text-xs text-subtle">关键词</dt>
        <dd className="flex flex-wrap gap-1.5">
          {data.keywords.map((k, i) => (
            <code key={i} className="rounded-md bg-interactive px-2 py-0.5 font-mono text-xs text-secondary">{k}</code>
          ))}
        </dd>
      </dl>
      {usage && (
        <div className="border-t border-line px-5 py-3">
          <UsageChips usage={usage} />
        </div>
      )}
    </section>
  );
}
