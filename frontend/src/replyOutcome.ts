import type { Reply } from './investigations';
import type { LLMErrorInfo, ReplyRun } from './type';

type FinishedStatus = Extract<ReplyRun, { finishedAt: number }>['status'] | 'interrupted';

export function isBudgetStop(error: LLMErrorInfo | null): boolean {
  // 旧后端也把用量未知或上游异常归入同一 code，只迁移已知的预算达到提示。
  return error?.code === 'diagnosis_budget_stopped' && error.message.includes('已达到父子共享 token 软预算');
}

export function isRunStop(error: LLMErrorInfo | null): boolean {
  return error?.code === 'run_stopped' || error?.code === 'run_cancelled';
}

export function finishedStatus(
  stopped: boolean,
  error: LLMErrorInfo | null,
  budgetSummary = false,
  resumableRun = false,
): FinishedStatus {
  if (stopped) return 'stopped';
  if (error?.code === 'run_cancelled') return 'cancelled';
  if (error?.code === 'run_stopped') return 'stopped';
  if (error?.code === 'server_restarted' || error?.code === 'server_task_cancelled') return 'interrupted';
  if (resumableRun && (error?.code === 'stream_interrupted' || error?.code === 'client')) {
    return 'interrupted';
  }
  if (error) return isBudgetStop(error) ? 'limited' : 'failed';
  return budgetSummary ? 'limited' : 'completed';
}

export function normalizeBudgetStop<T extends Reply>(reply: T): T {
  if (!isBudgetStop(reply.error) || reply.run?.status !== 'failed') return reply;
  return { ...reply, run: { ...reply.run, status: 'limited' } };
}

export function recoverBudgetReport<T extends Reply>(reply: T, report: string): T {
  if (!report.trim() || !isBudgetStop(reply.error) ||
      (reply.run?.status !== 'failed' && reply.run?.status !== 'limited')) return reply;
  const recovered = normalizeBudgetStop(reply);
  if (recovered.output.includes(report)) return recovered;
  return { ...recovered, output: recovered.output ? `${recovered.output}\n\n${report}` : report };
}
