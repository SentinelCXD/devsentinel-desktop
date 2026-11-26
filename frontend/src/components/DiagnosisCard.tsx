import type { DiagnosisResult, Usage } from '../type';
import UsageChips from './UsageChips';

// 结构化诊断结果卡片：按字段渲染，不是一段文本
export default function DiagnosisCard({ data, usage }: { data: DiagnosisResult; usage: Usage | null }) {
  const pct = Math.round(data.confidence * 100);
  const tone = data.confidence >= 0.7 ? 'bg-emerald-500' : data.confidence >= 0.4 ? 'bg-amber-500' : 'bg-red-500';
  return (
    <section className="overflow-hidden rounded-2xl border border-zinc-800 bg-zinc-900/40 text-sm">
      <div className="space-y-5 px-5 py-5">
        <div>
          <div className="mb-2 flex items-center justify-between">
            <span className="text-xs font-medium text-zinc-500">根因</span>
            <span className="flex items-center gap-2 text-xs text-zinc-500">
              <span className="h-1 w-16 overflow-hidden rounded-full bg-zinc-800">
                <span className={`block h-full rounded-full ${tone}`} style={{ width: `${pct}%` }} />
              </span>
              <span className="font-mono tabular-nums text-zinc-300">{pct}%</span>
            </span>
          </div>
          <p className="text-[15px] leading-7 text-zinc-100">{data.root_cause}</p>
        </div>

        <div>
          <div className="mb-2 text-xs font-medium text-zinc-500">证据</div>
          <ul className="space-y-1.5 text-zinc-300">
            {data.evidence.map((item, i) => (
              <li key={i} className="flex gap-2.5 leading-6">
                <span className="mt-2.5 h-1 w-1 shrink-0 rounded-full bg-zinc-600" />
                {item}
              </li>
            ))}
          </ul>
        </div>

        <div>
          <div className="mb-2 text-xs font-medium text-zinc-500">建议动作</div>
          <ol className="space-y-1.5 text-zinc-300">
            {data.suggested_actions.map((item, i) => (
              <li key={i} className="flex gap-2.5 leading-6">
                <span className="shrink-0 font-mono text-xs leading-6 text-zinc-600">{i + 1}.</span>
                {item}
              </li>
            ))}
          </ol>
        </div>
      </div>
      {usage && (
        <div className="border-t border-zinc-800/70 px-5 py-3">
          <UsageChips usage={usage} />
        </div>
      )}
    </section>
  );
}
