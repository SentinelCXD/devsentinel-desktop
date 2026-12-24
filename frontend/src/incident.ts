export type IncidentSeverity = 'unknown' | 'low' | 'medium' | 'high' | 'critical';

export interface IncidentContext {
  incident_id?: string;
  service?: string;
  environment?: string;
  region?: string;
  cluster?: string;
  namespace?: string;
  severity?: IncidentSeverity;
  summary?: string;
  impact?: string;
  started_at?: string;
  ended_at?: string;
  release_id?: string;
  deployment_id?: string;
  request_ids?: string[];
  trace_ids?: string[];
  affected_components?: string[];
  labels?: Record<string, string>;
}

type TextField = 'incident_id' | 'service' | 'environment' | 'region' | 'cluster' | 'namespace' |
  'summary' | 'impact' | 'release_id' | 'deployment_id';
export type IncidentContextDraft = Record<TextField | 'started_at' | 'ended_at' |
  'request_ids' | 'trace_ids' | 'affected_components' | 'labels', string> & { severity: IncidentSeverity };

export const EMPTY_INCIDENT_DRAFT: IncidentContextDraft = {
  incident_id: '', service: '', environment: '', region: '', cluster: '', namespace: '',
  severity: 'unknown', summary: '', impact: '', started_at: '', ended_at: '',
  release_id: '', deployment_id: '', request_ids: '', trace_ids: '', affected_components: '', labels: '',
};

const TEXT_FIELDS: { key: TextField; label: string; limit: number; multiline?: boolean }[] = [
  { key: 'incident_id', label: '事故编号', limit: 200 },
  { key: 'service', label: '服务', limit: 120 },
  { key: 'environment', label: '环境', limit: 80 },
  { key: 'region', label: '区域', limit: 120 },
  { key: 'cluster', label: '集群', limit: 160 },
  { key: 'namespace', label: 'Namespace', limit: 160 },
  { key: 'release_id', label: '发布版本', limit: 200 },
  { key: 'deployment_id', label: '部署编号', limit: 200 },
  { key: 'summary', label: '事故摘要', limit: 1000, multiline: true },
  { key: 'impact', label: '已知影响', limit: 1500, multiline: true },
];
const hasControl = (value: string) => [...value].some((character) => {
  const code = character.codePointAt(0)!;
  return code <= 31 || (code >= 127 && code <= 159);
});
const codePoints = (value: string) => [...value].length;

function identifier(value: string, label: string, limit = 200): string {
  if (hasControl(value) || !value.trim() || codePoints(value.trim()) > limit) {
    throw new Error(`${label}需要填写 1–${limit} 个字符，不能包含控制字符。`);
  }
  return value.trim();
}

function parseIds(text: string, label: string): string[] {
  const entries = text.replaceAll('\r\n', '\n').split(/[\n,]/).filter((item) => item.trim());
  if (entries.length > 50) throw new Error(`${label}最多填写 50 项。`);
  return [...new Set(entries.map((value) => identifier(value, label)))].sort();
}

function parseLabels(text: string): Record<string, string> {
  const entries: [string, string][] = [];
  for (const line of text.replaceAll('\r\n', '\n').split('\n').filter((item) => item.trim())) {
    const separator = line.indexOf('=');
    if (separator < 1) throw new Error('标签请按每行 key=value 填写。');
    const key = identifier(line.slice(0, separator), '标签键');
    const value = identifier(line.slice(separator + 1), '标签值');
    if (entries.some(([existing]) => existing === key)) throw new Error(`标签键「${key}」重复。`);
    entries.push([key, value]);
  }
  if (entries.length > 30) throw new Error('标签最多填写 30 对。');
  return Object.fromEntries(entries);
}

function localTimeToIso(value: string, label: string): string | undefined {
  if (!value) return undefined;
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,3})?)?$/.test(value)) {
    throw new Error(`${label}格式无效，请重新选择日期和时间。`);
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) throw new Error(`${label}无效，请重新选择。`);
  const shifted = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  if (shifted.toISOString().slice(0, value.length) !== value) {
    throw new Error(`${label}在当前时区不存在，请重新选择。`);
  }
  return date.toISOString().replace('.000Z', 'Z');
}

export function incidentContextFromDraft(draft: IncidentContextDraft): IncidentContext | undefined {
  const context: IncidentContext = {};
  for (const field of TEXT_FIELDS) {
    const raw = draft[field.key];
    if (!raw.trim()) continue;
    if (codePoints(raw.trim()) > field.limit) throw new Error(`${field.label}最多填写 ${field.limit} 个字符。`);
    context[field.key] = field.multiline ? raw.trim() : identifier(raw, field.label, field.limit);
  }
  if (draft.severity !== 'unknown') context.severity = draft.severity;
  const start = localTimeToIso(draft.started_at, '故障开始时间');
  const end = localTimeToIso(draft.ended_at, '故障结束时间');
  if (start && end && Date.parse(end) < Date.parse(start)) throw new Error('故障结束时间不能早于开始时间。');
  if (start) context.started_at = start;
  if (end) context.ended_at = end;
  for (const [key, label] of [
    ['request_ids', '请求 ID'], ['trace_ids', 'Trace ID'], ['affected_components', '相关组件'],
  ] as const) {
    const values = parseIds(draft[key], label);
    if (values.length) context[key] = values;
  }
  const labels = parseLabels(draft.labels);
  if (Object.keys(labels).length) context.labels = labels;
  if (Object.keys(context).length === 0) return undefined;
  const normalized = { environment: 'unknown', severity: 'unknown', request_ids: [], trace_ids: [],
    affected_components: [], labels: {}, ...context };
  if (new TextEncoder().encode(JSON.stringify(normalized)).byteLength > 12000) {
    throw new Error('事故上下文总量超过 12,000 字节，请精简关联 ID 或文本。');
  }
  return context;
}

export function incidentContextToDraft(context?: IncidentContext | null): IncidentContextDraft {
  const result = { ...EMPTY_INCIDENT_DRAFT };
  if (!context) return result;
  for (const { key } of TEXT_FIELDS) result[key] = context[key] ?? '';
  if (result.environment === 'unknown') result.environment = '';
  result.severity = context.severity ?? 'unknown';
  for (const key of ['started_at', 'ended_at'] as const) {
    if (!context[key]) continue;
    const date = new Date(context[key]);
    if (!Number.isNaN(date.getTime())) {
      result[key] = new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 23);
    }
  }
  for (const key of ['request_ids', 'trace_ids', 'affected_components'] as const) result[key] = context[key]?.join('\n') ?? '';
  result.labels = Object.entries(context.labels ?? {}).map(([key, value]) => `${key}=${value}`).join('\n');
  return result;
}
