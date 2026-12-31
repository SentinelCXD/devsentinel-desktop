import { applyEvent, finalizeSteps, isTimelineEvent, type TimelineStep } from './timeline.ts';
import type { Reply } from './investigations.ts';
import type { LLMErrorInfo, ReplyRun, StreamEvent, Usage } from './type.ts';
import type { RunState } from './knowledge.ts';

export type PersistedRunEvent = {
  sequence: number;
  event: StreamEvent;
  created_at: string;
};

export type PersistedRun = {
  run: RunState;
  events: PersistedRunEvent[];
};

export function needsRecovery(run: ReplyRun | null | undefined): boolean {
  if (run?.status === 'interrupted') return !run.recovery;
  return Boolean(run && 'recovered' in run && run.recovered);
}

function isActive(state: RunState) {
  return state.status === 'running' || state.status === 'queued' ||
    state.status === 'awaiting_approval' || state.status === 'stopping';
}

function toReplyRun(state: RunState): ReplyRun {
  const started = Date.parse(state.started_at ?? '');
  const end = Date.parse(state.finished_at ?? state.updated_at);
  const finishedAt = Number.isFinite(end) ? end : Date.now();
  if (isActive(state)) {
    const elapsed = Number.isFinite(started) ? Math.max(0, Date.now() - started) : 0;
    return { status: state.status === 'stopping' ? 'stopping' : 'running',
      startedAt: performance.now() - elapsed, recovered: true };
  }
  if (state.status === 'completed' || state.status === 'limited' || state.status === 'failed' ||
      state.status === 'stopped' || state.status === 'cancelled') {
    return { status: state.status, finishedAt, elapsedMs: Number.isFinite(started) ? Math.max(0, finishedAt - started) : 0 };
  }
  return { status: 'interrupted', recovery: 'confirmed' };
}

export function pendingFromRun({ run, events }: PersistedRun) {
  const last = events.at(-1);
  return run.status === 'awaiting_approval' && !run.stop_requested &&
    last?.sequence === run.last_event_seq && last.event.type === 'approval_required' ? last.event : null;
}

export function recoverReply(reply: Reply, persisted: PersistedRun): Reply {
  const run = toReplyRun(persisted.run);
  const pending = pendingFromRun(persisted);
  const active = isActive(persisted.run);
  const lastDone = persisted.events.findLast((row) => row.event.type === 'done')?.sequence ?? 0;
  let steps: TimelineStep[] = [];
  let output = '';
  let thinking = '';
  let usage: Usage | null = null;
  let error: LLMErrorInfo | null = null;

  // 旧尝试的工具证据仍可查看；正文、用量和错误只属于最后一次尝试。
  const last = persisted.events.at(-1);
  for (const row of persisted.events) {
    const event = row.event;
    const at = Date.parse(row.created_at);
    const now = Number.isFinite(at) ? at : undefined;
    if (event.type === 'done') {
      steps = finalizeSteps(steps, now);
      if (row !== last || active) {
        output = thinking = '';
        usage = null;
        error = null;
      }
    } else if (isTimelineEvent(event)) {
      if (event.type === 'approval_required' && active && row.sequence > lastDone && event !== pending) continue;
      steps = applyEvent(steps, event, now);
    } else if (event.type === 'content') {
      output += event.text;
    } else if (event.type === 'reasoning') {
      thinking += event.text;
    } else if (event.type === 'usage') {
      usage = {
        prompt_tokens: event.prompt_tokens,
        completion_tokens: event.completion_tokens,
        total_tokens: event.total_tokens,
      };
    } else if (event.type === 'error') {
      error = { code: event.code, message: event.message, retryable: event.retryable };
    }
  }

  if (run.status === 'failed' && !error) {
    error = { code: persisted.run.error_code ?? 'run_failed',
      message: persisted.run.error_message ?? '服务端运行失败。', retryable: true };
  }
  const hasEvents = persisted.events.length > 0;
  if (!hasEvents) steps = reply.steps;
  return {
    ...reply,
    output: hasEvents ? output : reply.output,
    thinking: hasEvents ? thinking : reply.thinking,
    usage: hasEvents ? usage : reply.usage,
    steps: active ? steps : finalizeSteps(steps, 'finishedAt' in run ? run.finishedAt : undefined),
    run,
    error: run.status === 'failed' || run.status === 'limited' ? error : null,
  };
}

// 只根据连续写入的序号推进游标，重复读取同一批事件不会追加两次。
export function mergeRunEvents(previous: PersistedRun | undefined, next: PersistedRun): PersistedRun {
  if (previous && (previous.run.run_id !== next.run.run_id ||
      previous.run.investigation_id !== next.run.investigation_id ||
      previous.run.attempt > next.run.attempt)) throw new Error('运行记录不匹配');
  const events = previous ? [...previous.events] : [];
  for (const row of next.events) {
    if (row.sequence <= events.length) continue;
    if (row.sequence !== events.length + 1) throw new Error('事件序号不连续');
    events.push(row);
  }
  if (events.length !== next.run.last_event_seq) throw new Error('事件快照不完整');
  return { run: next.run, events };
}

/** 只读补取，绝不为断线重发模型请求。切换调查、重试或卸载时终止订阅。 */
export function watchRun(
  apiUrl: string, investigationId: string, turnId: string,
  onChange: (value: PersistedRun) => void,
  onFailure: (reason: 'unavailable' | 'missing') => void,
): () => void {
  const controller = new AbortController();
  const { signal } = controller;
  let timer: ReturnType<typeof setTimeout>;
  let snapshot: PersistedRun | undefined;
  let failures = 0;
  const read = async () => {
    try {
      const cursor = snapshot?.run.last_event_seq ?? 0;
      const response = await fetch(`${apiUrl}/investigations/${investigationId}/runs/${turnId}/events?after=${cursor}`,
        { signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]) });
      if (signal.aborted) return;
      if (response.status === 404) {
        onFailure('missing');
        return;
      }
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const page = await response.json() as PersistedRun;
      if (signal.aborted) return;
      if (page.run.investigation_id !== investigationId || page.run.run_id !== turnId) {
        throw new Error('调查标识不匹配');
      }
      const next = mergeRunEvents(snapshot, page);
      if (!snapshot || next.run.status !== snapshot.run.status || next.run.attempt !== snapshot.run.attempt ||
          next.run.last_event_seq !== cursor) onChange(next);
      snapshot = next;
      failures = 0;
      if (!isActive(next.run)) return;
      timer = setTimeout(read, 1000);
    } catch {
      if (signal.aborted) return;
      if (++failures >= 3) {
        onFailure('unavailable');
        return;
      }
      timer = setTimeout(read, 500 * failures);
    }
  };
  void read();
  return () => {
    controller.abort();
    clearTimeout(timer);
  };
}
