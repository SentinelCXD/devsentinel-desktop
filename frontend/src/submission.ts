import type { IncidentContext } from './incident';
import type { Evidence } from './knowledge';
import type { SourceAttachment } from './sources';
import type { ComposerMode, Message } from './type';

export type TurnTarget = { id: string; turn_id: string };
type Endpoint = Exclude<ComposerMode, 'approval'> | 'chat_once';
type Upload = Pick<SourceAttachment, 'name' | 'content'>;

// 预览和 fetch 使用同一份请求。文件只带显示名和文本，不带路径、文件句柄或前端状态。
export type SendRequest = {
  endpoint: Endpoint;
  body: {
    messages: (Message & { investigation?: TurnTarget })[];
    collaboration: boolean;
    mock_error?: string;
    incident_context?: IncidentContext;
    sources?: Upload[];
  };
};

export function investigationRequest(
  id: string, turn: { id: string; question: string }, context?: IncidentContext, sources: Upload[] = [],
): SendRequest {
  return {
    endpoint: 'diagnose_agent',
    body: {
      messages: [{ role: 'user', content: turn.question, investigation: { id, turn_id: turn.id } }],
      collaboration: true,
      incident_context: context && structuredClone(context),
      sources: sources.length ? sources.map(({ name, content }) => ({ name, content })) : undefined,
    },
  };
}

export function developerRequest(
  endpoint: Exclude<Endpoint, 'diagnose_agent'>, prompt: string, history: Message[], mockError: string,
): SendRequest {
  const chat = endpoint === 'chat' || endpoint === 'chat_once';
  const messages = chat ? history.map(({ role, content }) => ({ role, content })) : [];
  messages.push({ role: 'user', content: prompt });
  return { endpoint, body: { messages, collaboration: false, mock_error: chat && mockError || undefined } };
}

// 只展示第一跳的来源。后端可以独立配置模型，不能由 API 主机推断模型位置。
export function backendOrigin(apiUrl: string, base: string): string {
  try {
    const url = new URL(apiUrl, base);
    if (url.protocol === 'http:' || url.protocol === 'https:') return url.origin;
  } catch {
    // 配置中的用户名、路径或查询串可能包含敏感信息，解析失败也不回显。
  }
  return '地址无法识别';
}

export function reviewEvidence(investigationId: string, selected: string[], evidence: Evidence[]) {
  const rows = new Map(evidence.map((row) => [row.evidence_id, row]));
  return [...new Set(selected)].sort().map((id) => {
    const row = rows.get(id);
    if (!row || (row.investigation_id && row.investigation_id !== investigationId)) {
      throw new Error('所选证据与来源调查不符，请重新读取后核对。');
    }
    return row;
  });
}

// 最多同时渲染一页，5 MiB 的单行日志也能核对到末尾。页边界避免拆开代理对。
const PAGE_SIZE = 8192;
export function textPage(text: string, index: number) {
  const count = Math.max(1, Math.ceil(text.length / PAGE_SIZE));
  const boundary = (offset: number) => {
    const unit = text.charCodeAt(offset);
    return unit >= 0xdc00 && unit <= 0xdfff ? offset - 1 : offset;
  };
  return { count, content: text.slice(boundary(index * PAGE_SIZE), boundary((index + 1) * PAGE_SIZE)) };
}
