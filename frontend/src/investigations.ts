import { finalizeSteps, type TimelineStep } from './timeline';
import type { LLMErrorInfo, ReplyRun, Usage } from './type';
import { normalizeBudgetStop } from './replyOutcome';
import type { IncidentContext } from './incident';

export type Reply = {
  output: string;
  thinking: string;
  usage: Usage | null;
  steps: TimelineStep[];
  run: ReplyRun | null;
  error: LLMErrorInfo | null;
};

export type InvestigationTurn = Reply & { id: string; question: string; sentAt: number };

export type Investigation = {
  id: string;
  draft: string;
  turns: InvestigationTurn[];
  title?: string;
  pinned?: boolean;
  removedAt?: number;
  incident_context?: IncidentContext;
};

export function investigationTitle(investigation: Investigation): string {
  return investigation.title || investigation.turns[0].question.trim();
}

const STORE = 'investigations';

function openDatabase(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('devsentinel', 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: 'id' });
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export async function loadInvestigations(): Promise<Investigation[]> {
  const db = await openDatabase();
  try {
    const cases = await new Promise<Investigation[]>((resolve, reject) => {
      const request = db.transaction(STORE).objectStore(STORE).getAll();
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    return cases.map((investigation) => ({
      ...investigation,
      turns: investigation.turns.map((turn) =>
        turn.run?.status === 'running' || turn.run?.status === 'stopping' ||
        (turn.run?.status === 'interrupted' && turn.run.recovery !== 'confirmed')
          ? {
              ...turn,
              run: { status: 'interrupted' },
              steps: finalizeSteps(turn.steps),
            }
          : normalizeBudgetStop(turn),
      ),
    }));
  } finally {
    db.close();
  }
}

export async function saveInvestigations(cases: Investigation[]): Promise<void> {
  const db = await openDatabase();
  try {
    await new Promise<void>((resolve, reject) => {
      const transaction = db.transaction(STORE, 'readwrite');
      transaction.oncomplete = () => resolve();
      transaction.onabort = () => reject(transaction.error);
      const store = transaction.objectStore(STORE);
      for (const investigation of cases) store.put(investigation);
    });
  } finally {
    db.close();
  }
}
