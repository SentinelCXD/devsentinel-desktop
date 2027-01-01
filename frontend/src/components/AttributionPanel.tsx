import { attributionDeclarations, attributionGroups } from '../attribution';
import type { IncidentContext } from '../incident';
import type { AuthorizedSource, Evidence, RCAReport } from '../knowledge';

function revealEvidence(id: string) {
  const target = document.getElementById(`evidence-${id}`);
  if (target instanceof HTMLDetailsElement) {
    target.open = true;
    target.querySelector('summary')?.focus({ preventScroll: true });
  }
}

function PatchExcerpt({ text }: { text: string }) {
  const [description, ...lines] = text.split('\n');
  return <>
    <p>{description}</p>
    <pre className="mt-2 rounded-md border border-line bg-surface p-2 font-mono whitespace-pre-wrap">
      {lines.map((line, index) => (
        <span key={index} className={`block ${line.startsWith('+') ? 'text-success'
          : line.startsWith('-') ? 'text-danger' : 'text-muted'}`}>{line}</span>
      ))}
    </pre>
  </>;
}

export default function AttributionPanel({ report, context, records, sources }: {
  report: RCAReport; context?: IncidentContext | null; records: Evidence[]; sources?: AuthorizedSource[];
}) {
  const files = new Map(sources?.map((source) => [source.source_id, source.name]));
  const originals = new Map(records.map((row) => [row.evidence_id, files.get(row.args?.source_id ?? '')]));
  const { sections, evidence, unresolved } = attributionGroups({
    assertions: report.assertions,
    evidence: report.evidence.filter((row) => originals.has(row.evidence_id)),
  });
  const declared = attributionDeclarations(context);
  const hasSources = Boolean(sources?.length) || report.evidence.some(({ tool }) =>
    tool === 'read_authorized_log' || tool === 'git_show');
  if (!sections.length && !unresolved && !declared.length && !hasSources) return null;
  return (
    <section aria-label="发布与影响归因" className="space-y-3 border-y border-line py-3 text-xs leading-5 [overflow-wrap:anywhere]">
      <h4 className="text-sm font-medium text-foreground">发布与影响归因</h4>
      {declared.length > 0 && <details className="text-muted">
        <summary className="cursor-pointer">用户声明 · 待日志核对</summary>
        <ul className="mt-1 space-y-1">{declared.map((item) => <li key={item}>{item}</li>)}</ul>
      </details>}
      {unresolved && <p role="alert" className="text-danger">部分归因缺少可回查的证据，已隐藏相关条目。</p>}
      {sections.length === 0 ? <p className="text-muted">尚未取得可关联的部署、变更或业务记录。</p> :
        <p className="text-muted">仅覆盖已取回的样本。带时区的时间统一为 UTC；时间先后和版本对应不能单独证明因果。</p>}
      {sections.map(({ title, items }) => (
        <div key={title} className="space-y-1.5">
          <h5 className="font-medium text-foreground">{title}
            {title === '业务时间线' && <span className="ml-2 font-normal text-muted">展示 {items.length} 条</span>}
          </h5>
          <ol className="space-y-2">
            {items.map(({ text, ids }, index) => (
              <li key={index} className={`text-secondary ${title === '业务时间线'
                ? 'border-l-2 border-accent-line/60 pl-3 tabular-nums'
                : title === '影响范围' ? 'rounded-md border border-line bg-surface p-2.5' : ''}`}>
                {title === '变更 diff' ? <PatchExcerpt text={text} /> :
                  <p className="whitespace-pre-wrap">{text}</p>}
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {ids.map((id) => {
                    const ref = evidence.get(id)!;
                    const label = originals.get(id) ?? (ref.tool === 'git_show' ? 'Git' : '日志');
                    return (
                      <a key={id} href={`#evidence-${id}`} title={`${label} · ${id}`} aria-label={`查看证据 ${ref.number}：${label}，${id}`}
                        onClick={() => revealEvidence(id)}
                        className="max-w-full truncate rounded bg-accent-tint px-1.5 text-[11px] text-accent hover:underline">
                        {label} · {ref.number}
                      </a>
                    );
                  })}
                </div>
              </li>
            ))}
          </ol>
        </div>
      ))}
    </section>
  );
}
