import type { IncidentContext } from './incident.ts';
import type { RCAReport } from './knowledge.ts';

// v1 报告中的事实已有出处和显示标题。只按标题排版，不从模型正文或日志猜测发布状态。
const headings = ['影响范围', '部署记录', '变更 diff', '请求与 Trace', '业务时间线'] as const;
export type Section = (typeof headings)[number];
export type AttributionItem = { text: string; ids: string[] };

export function attributionGroups(report: Pick<RCAReport, 'assertions' | 'evidence'>) {
  const groups = new Map<Section, AttributionItem[]>();
  const evidence = new Map(report.evidence.map((row, index) => [
    row.evidence_id, { tool: row.tool, number: index + 1 },
  ]));
  let unresolved = false;
  for (const assertion of report.assertions) {
    if (assertion.kind !== 'fact' || assertion.status !== 'observed') continue;
    const heading = headings.find((title) => assertion.text.startsWith(`【${title}】`));
    if (!heading) continue;
    const ids = [...new Set(assertion.evidence_ids)];
    const tools = ids.map((id) => evidence.get(id)?.tool);
    const logsOnly = tools.every((tool) => tool === 'read_log' || tool === 'read_authorized_log');
    const validDiff = tools.includes('git_show') && tools.every((tool) =>
      tool === 'git_show' || tool === 'read_authorized_log' || tool === 'read_log');
    if (!ids.length || !(heading === '变更 diff' ? validDiff : logsOnly)) {
      unresolved = true;
      continue;
    }
    const text = assertion.text.slice(heading.length + 2);
    const items = groups.get(heading) ?? [];
    items.push({ text, ids });
    groups.set(heading, items);
  }
  return {
    sections: headings.flatMap((title) => groups.has(title) ? [{ title, items: groups.get(title)! }] : []),
    evidence, unresolved,
  };
}

export function attributionDeclarations(context?: IncidentContext | null) {
  if (!context) return [];
  return [
    ['服务', context.service], ['环境', context.environment === 'unknown' ? undefined : context.environment],
    ['区域', context.region], ['集群', context.cluster], ['命名空间', context.namespace],
    ['故障开始', context.started_at], ['故障结束', context.ended_at],
    ['发布版本', context.release_id], ['部署编号', context.deployment_id],
    ['请求 ID', context.request_ids?.join('、')], ['Trace ID', context.trace_ids?.join('、')],
    ['相关组件', context.affected_components?.join('、')], ['影响描述', context.impact],
  ].flatMap(([label, value]) => value ? [`${label}：${value}`] : []);
}
