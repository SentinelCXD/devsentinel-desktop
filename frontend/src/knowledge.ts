import type { IncidentContext } from './incident';

export type AuthorizedSource = {
  source_id: string;
  investigation_id: string;
  name: string;
  sha256: string;
  bytes: number;
  lines: number;
  created_at: string;
};

export type Evidence = {
  evidence_id: string;
  run_id: string;
  tool?: string;
  args?: { source_id?: string };
  source: string;
  observation: string;
  investigation_id?: string;
  incident_context?: IncidentContext;
};

export type HistoricalCase = {
  case_id: string;
  investigation_id: string;
  confirmation_run_id?: string;
  revision: number;
  status: 'active' | 'retracted';
  service: string;
  symptom: string;
  root_cause: string;
  applicability: string;
  confirmed_by: string;
  confirmed_at: string;
  retracted_by?: string;
  reason: string;
  evidence: Evidence[];
};

export type RCAAssertion = {
  kind: 'fact' | 'hypothesis';
  status: 'observed' | 'candidate' | 'confirmed' | 'contradicted';
  text: string;
  evidence_ids: string[];
};

export type RCAReport = {
  schema_version: '1';
  investigation_id: string;
  run_id: string | null;
  status: 'unconfirmed' | 'confirmed' | 'retracted';
  summary: string;
  latest_answer: string;
  assertions: RCAAssertion[];
  evidence: { evidence_id: string; run_id: string; tool: string; source: string; excerpt: string }[];
  citation_status: 'none' | 'valid' | 'invalid';
  invalid_evidence_ids: string[];
  gaps: string[];
  next_steps: string[];
  generated_at: string;
};

export type RunState = {
  run_id: string;
  investigation_id: string;
  question: string;
  status: 'queued' | 'running' | 'awaiting_approval' | 'stopping'
    | 'completed' | 'failed' | 'limited' | 'stopped' | 'cancelled' | 'interrupted';
  attempt: number;
  stop_requested: boolean;
  stop_kind?: 'stopped' | 'cancelled' | null;
  error_code?: string | null;
  error_message?: string | null;
  started_at?: string | null;
  updated_at: string;
  finished_at?: string | null;
  last_event_seq: number;
};

export const runStatusLabels: Record<RunState['status'], string> = {
  queued: '服务端运行中', running: '服务端运行中', awaiting_approval: '等待审批', stopping: '服务端停止中',
  completed: '已完成', limited: '预算停止', stopped: '已停止', cancelled: '已取消',
  interrupted: '已中断', failed: '失败',
};

export type Knowledge = {
  incident_context?: IncidentContext | null;
  sources?: AuthorizedSource[];
  budget_report?: string | null;
  budget_reports?: Record<string, string>;
  evidence: Evidence[];
  case: HistoricalCase | null;
  revisions: HistoricalCase[];
  usage: { run_id: string; known_total_tokens: number; total_tokens: number | null; sdk_requests: number }[];
  runs?: RunState[];
  rca_report?: RCAReport;
};

export async function knowledgeRequest<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data?.detail;
    throw new Error(typeof detail === 'string' ? detail
      : detail?.review ? `${detail.message}：${detail.review.reason}`
      : detail?.message ?? `请求失败（HTTP ${response.status}），请刷新后重试。`);
  }
  return data as T;
}
