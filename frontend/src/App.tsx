import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ComposerMode, Message, LLMErrorInfo, ReplyRun, StreamEvent, DiagnosisResult, FaultInfo } from './type';
import Toolbar from './components/Toolbar';
import ErrorBanner from './components/ErrorBanner';
import ThinkingBlock from './components/ThinkingBlock';
import DiagnosisCard from './components/DiagnosisCard';
import FaultCard from './components/FaultCard';
import OutputPanel from './components/OutputPanel';
import ReplyStatus, { ElapsedTime, MessageTime } from './components/ReplyStatus';
import Timeline from './components/Timeline';
import { applyEvent, finalizeSteps, isTimelineEvent, resolveApproval } from './timeline';
import ApprovalModal, { type ApprovalEvent } from './components/ApprovalModal';
import InvestigationHistory from './components/InvestigationHistory';
import ThemeToggle from './components/ThemeToggle';
import KnowledgePanel from './components/KnowledgePanel';
import RequestPreview from './components/SendPreview';
import HandoffButton from './components/HandoffButton';
import IncidentContextForm from './components/IncidentContextForm';
import { EMPTY_INCIDENT_DRAFT, incidentContextFromDraft, incidentContextToDraft, type IncidentContext } from './incident';
import { finishedStatus, isRunStop, recoverBudgetReport } from './replyOutcome';
import { investigationTitle, loadInvestigations, saveInvestigations, type Investigation, type InvestigationTurn, type Reply } from './investigations';
import { addSourceFiles, type SourceAttachment } from './sources';
import { needsRecovery, pendingFromRun, recoverReply, watchRun } from './runRecovery';
import { developerRequest as prepareDeveloperRequest, investigationRequest, type SendRequest, type TurnTarget } from './submission';
import type { AuthorizedSource } from './knowledge';

const API_URL = import.meta.env.VITE_AGENT_API_URL ?? 'http://127.0.0.1:8000/api/agent';
const NEAR_BOTTOM_PX = 48;

const EMPTY_REPLY: Reply = { output: '', thinking: '', usage: null, steps: [], run: null, error: null };
const EMPTY_TURNS: InvestigationTurn[] = [];

function withIncidentContext(previous: Investigation[], investigationId: string, context: IncidentContext | null | undefined): Investigation[] {
  if (!context) return previous;
  return previous.map((investigation) =>
    investigation.id === investigationId && JSON.stringify(investigation.incident_context) !== JSON.stringify(context)
      ? { ...investigation, incident_context: context } : investigation);
}

const App: React.FC = () => {
  const [prompt, setPrompt] = useState('');
  const [incidentDraft, setIncidentDraft] = useState({ ...EMPTY_INCIDENT_DRAFT });
  const [incidentError, setIncidentError] = useState('');
  const [mode, setMode] = useState<ComposerMode>('diagnose_agent');
  const [streamMode, setStreamMode] = useState(true);
  const [faultInfo, setFaultInfo] = useState<FaultInfo | null>(null);
  const [mockError, setMockError] = useState('');
  const [sources, setSources] = useState<SourceAttachment[]>([]);
  const [readingSources, setReadingSources] = useState(false);
  const sourceSelection = useRef(0);
  const [sourceError, setSourceError] = useState('');
  const [retrySources, setRetrySources] = useState<SendRequest['body']['sources']>();
  const [savedSources, setSavedSources] = useState<{ runId: string; sources: AuthorizedSource[] }>();
  const [preview, setPreview] = useState<{ request: SendRequest; retry: boolean } | null>(null);
  const [history, setHistory] = useState<Message[]>([]);
  const [structured, setStructured] = useState<DiagnosisResult | null>(null);
  const [pendingApproval, setPendingApproval] = useState<ApprovalEvent | null>(null);
  const [runCommand, setRunCommand] = useState<'stop' | 'cancel' | null>(null);
  const [commandError, setCommandError] = useState('');
  const [unknownUsageRun, setUnknownUsageRun] = useState<string | null>(null);
  const [reply, setReply] = useState(EMPTY_REPLY);
  const [investigations, setInvestigations] = useState<Investigation[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [storageError, setStorageError] = useState(false);
  const [showInvestigation, setShowInvestigation] = useState(true);
  const [developerRequest, setDeveloperRequest] = useState<SendRequest | null>(null);
  const [showLatestButton, setShowLatestButton] = useState(false);
  const storedCases = useRef(new Map<string, Investigation>());
  const pendingHistoryWrite = useRef(Promise.resolve());
  const abortRef = useRef<AbortController | null>(null);
  const scrollAreaRef = useRef<HTMLElement>(null);
  const transcriptRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const historyDrawerRef = useRef<HTMLDialogElement>(null);
  const followLatest = useRef(true);

  const activeInvestigation = investigations.find((investigation) => investigation.id === activeId);
  const turns = activeInvestigation?.turns ?? EMPTY_TURNS;
  const latestTurn = turns.at(-1);
  const latestTurnId = latestTurn?.id;
  const currentTarget = showInvestigation && activeId && latestTurnId ? { id: activeId, turn_id: latestTurnId } : undefined;
  const currentRun = showInvestigation ? latestTurn?.run : reply.run;
  const recoveryId = showInvestigation && needsRecovery(currentRun) ? latestTurnId : undefined;
  const syncing = Boolean(recoveryId && currentRun?.status === 'interrupted');
  const syncUnavailable = currentRun?.status === 'interrupted' && currentRun.recovery === 'unavailable';
  const stopping = currentRun?.status === 'stopping' || Boolean(runCommand);
  const loading = currentRun?.status === 'running' || stopping || syncing;
  const developerLoading = !showInvestigation && loading;

  useEffect(() => {
    const desktop = window.matchMedia('(min-width: 48rem)');
    const closeDrawerOnDesktop = () => {
      if (desktop.matches) historyDrawerRef.current?.close();
    };
    desktop.addEventListener('change', closeDrawerOnDesktop);
    return () => desktop.removeEventListener('change', closeDrawerOnDesktop);
  }, []);

  useEffect(() => {
    let cancelled = false;
    loadInvestigations().then((cases) => {
      if (cancelled) return;
      storedCases.current = new Map(cases.map((investigation) => [investigation.id, investigation]));
      setInvestigations(cases);
      // 只跟随最近的未结束调查。其余历史在用户打开时再补取，避免并发重放旧记录。
      const unfinished = cases.filter((item) => !item.removedAt && needsRecovery(item.turns.at(-1)?.run))
        .sort((a, b) => b.turns.at(-1)!.sentAt - a.turns.at(-1)!.sentAt)[0];
      if (unfinished) {
        setActiveId(unfinished.id);
        setPrompt(unfinished.draft);
      }
      setHistoryLoaded(true);
    }).catch(() => {
      if (cancelled) return;
      setStorageError(true);
      setHistoryLoaded(true);
    });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!historyLoaded) return;
    const changed = investigations.filter((investigation) => storedCases.current.get(investigation.id) !== investigation);
    if (changed.length === 0) return;
    for (const investigation of changed) storedCases.current.set(investigation.id, investigation);
    pendingHistoryWrite.current = pendingHistoryWrite.current.then(() => saveInvestigations(changed)).catch(() => {
      for (const investigation of changed) {
        if (storedCases.current.get(investigation.id) === investigation) storedCases.current.delete(investigation.id);
      }
      setStorageError(true);
    });
  }, [historyLoaded, investigations]);

  const updateScrollPosition = useCallback((area: HTMLElement) => {
    const distance = area.scrollHeight - area.clientHeight - area.scrollTop;
    followLatest.current = distance <= NEAR_BOTTOM_PX;
    setShowLatestButton(!followLatest.current);
  }, []);

  const scrollToLatest = () => {
    followLatest.current = true;
    const area = scrollAreaRef.current;
    if (area) area.scrollTop = area.scrollHeight;
    setShowLatestButton(false);
  };

  useLayoutEffect(() => {
    const area = scrollAreaRef.current;
    if (area && followLatest.current) area.scrollTop = area.scrollHeight;
  }, [activeId, faultInfo, reply, showInvestigation, structured, turns]);

  useEffect(() => {
    const area = scrollAreaRef.current;
    const transcript = transcriptRef.current;
    if (!area || !transcript) return;

    const observer = new ResizeObserver((entries) => {
      // 输入框长高或窗口缩小时，保持正在跟随的回复可见。展开证据时只更新滚动状态。
      if (followLatest.current && entries.some((entry) => entry.target === area)) {
        area.scrollTop = area.scrollHeight;
      }
      updateScrollPosition(area);
    });
    observer.observe(area);
    observer.observe(transcript);
    return () => observer.disconnect();
  }, [updateScrollPosition]);

  const updateReply = useCallback((target: TurnTarget | undefined, update: (value: Reply) => Reply) => {
    if (target) {
      setInvestigations((prev) => prev.map((investigation) => investigation.id === target.id ? {
        ...investigation,
        turns: investigation.turns.map((turn) => turn.id === target.turn_id ? { ...turn, ...update(turn) } : turn),
      } : investigation));
    } else {
      setReply(update);
    }
  }, []);

  useEffect(() => {
    if (!activeId || !recoveryId) return;
    const target = { id: activeId, turn_id: recoveryId };
    return watchRun(API_URL, activeId, recoveryId, (snapshot) => {
      updateReply(target, (prev) => needsRecovery(prev.run) ? recoverReply(prev, snapshot) : prev);
      setPendingApproval(pendingFromRun(snapshot));
    }, (recovery) => {
      updateReply(target, (prev) => needsRecovery(prev.run)
        ? { ...prev, run: { status: 'interrupted', recovery }, error: null, steps: finalizeSteps(prev.steps) }
        : prev);
      setPendingApproval(null);
    });
  }, [activeId, recoveryId, updateReply]);

  const resync = useCallback((id: string, turnId: string) => {
    updateReply({ id, turn_id: turnId }, (prev) => prev.run?.status === 'interrupted'
      ? { ...prev, run: { status: 'interrupted' }, error: null } : prev);
  }, [updateReply]);

  useEffect(() => {
    if (!activeId || !latestTurnId || currentRun?.status !== 'interrupted' || currentRun.recovery !== 'unavailable') return;
    const online = () => resync(activeId, latestTurnId);
    window.addEventListener('online', online);
    return () => window.removeEventListener('online', online);
  }, [activeId, latestTurnId, currentRun, resync]);

  const recoverBudgetReports = useCallback((investigationId: string, reports: Record<string, string>) => {
    setInvestigations((previous) => {
      let changed = false;
      const updated = previous.map((investigation) => {
        if (investigation.id !== investigationId) return investigation;
        const turns = investigation.turns.map((turn) => {
          const recovered = reports[turn.id] ? recoverBudgetReport(turn, reports[turn.id]) : turn;
          if (recovered !== turn) changed = true;
          return recovered;
        });
        return changed ? { ...investigation, turns } : investigation;
      });
      return changed ? updated : previous;
    });
  }, []);

  const recoverIncidentContext = useCallback((investigationId: string, context: IncidentContext | null | undefined) => {
    setInvestigations((previous) => withIncidentContext(previous, investigationId, context));
  }, []);

  const send = async (request: SendRequest) => {
    if (abortRef.current || loading) return;
    setCommandError('');
    scrollToLatest();
    const { endpoint, body } = request;
    const { messages } = body;
    const target = messages.at(-1)?.investigation;
    const controller = new AbortController();
    // eslint-disable-next-line react-hooks/purity -- send 仅由提交或重试事件调用，在此记录本轮真实开始时间。
    const startedAt = performance.now();
    abortRef.current = controller;
    const update = (change: (value: Reply) => Reply) => updateReply(target, change);
    update((prev) => ({
      ...EMPTY_REPLY,
      steps: target ? prev.steps : [],
      run: { status: 'running', startedAt },
    }));
    if (target) {
      setShowInvestigation(true);
    } else {
      setDeveloperRequest(request);
      setShowInvestigation(false);
      setStructured(null);
      setFaultInfo(null);
    }

    let failure: LLMErrorInfo | null = null;
    let budgetSummary = false;
    try {
      const res = await fetch(`${API_URL}/${endpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      controller.signal.throwIfAborted();

      if (!res.ok) {
        const data = await res.json().catch(() => null);
        const detail = data?.detail;
        failure = Array.isArray(detail)
          ? { code: 'validation_error', message: detail.map((item: { loc?: string[]; msg?: string }) =>
              `${item.loc?.slice(1).join('.') ?? '请求'}：${item.msg ?? '内容无效'}`).join('；'), retryable: false }
          : typeof detail?.message === 'string'
          ? { code: detail.code ?? 'http_error', message: detail.message, retryable: detail.retryable === true }
          : { code: 'http_error', message: typeof detail === 'string' ? detail : `HTTP ${res.status}`, retryable: false };
        return;
      }

      if (endpoint === 'chat_once' || endpoint === 'diagnose_structured' || endpoint === 'extract_fault') {
        const data = await res.json();
        controller.signal.throwIfAborted();
        if (endpoint === 'chat_once') {
          update((prev) => ({ ...prev, output: data.answer, usage: data.usage }));
          setHistory([...messages, { role: 'assistant', content: data.answer }]);
        } else {
          update((prev) => ({ ...prev, usage: data.usage }));
          if (endpoint === 'diagnose_structured') setStructured(data.data);
          else setFaultInfo(data.data);
        }
        return;
      }

      if (!res.body) throw new Error('响应没有 body');
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let fullText = '';

      while (true) {
        const { done, value } = await reader.read();
        controller.signal.throwIfAborted();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const parts = buffer.split('\n\n');
        buffer = parts.pop()!;

        for (const part of parts) {
          if (!part.startsWith('data: ')) continue;
          const evt = JSON.parse(part.slice(6)) as StreamEvent;
          if (evt.type === 'done') {
            if (endpoint === 'chat' && fullText) {
              setHistory([...messages, { role: 'assistant', content: fullText }]);
            }
            return;
          }
          if (isTimelineEvent(evt)) {
            // 服务端已保存本轮及来源，后续同轮重试只需原标识。此前断开时重试仍需重新核对文件。
            if (target && evt.type === 'step' && evt.name === 'diagnosis_context') setRetrySources(undefined);
            if (evt.type === 'step_result' && evt.name === 'budget_summary') budgetSummary = true;
            if (evt.type === 'step_result' && evt.name === 'incident_context' && target && evt.data && typeof evt.data === 'object') {
              const scope = evt.data as { investigation_id?: string; run_id?: string; incident_context?: IncidentContext };
              if (scope.investigation_id === target.id && scope.run_id === target.turn_id) {
                setInvestigations((previous) => withIncidentContext(previous, target.id, scope.incident_context));
              }
            }
            update((prev) => ({ ...prev, steps: applyEvent(prev.steps, evt) }));
            if (evt.type === 'approval_required') setPendingApproval(evt);
            if (evt.type === 'tool_result') {
              setPendingApproval((current) => current?.tool_call_id === evt.id ? null : current);
            }
          } else if (evt.type === 'reasoning') {
            update((prev) => ({ ...prev, thinking: prev.thinking + evt.text }));
          } else if (evt.type === 'content') {
            fullText += evt.text;
            const answer = fullText;
            update((prev) => ({ ...prev, output: answer }));
          } else if (evt.type === 'usage') {
            update((prev) => ({
              ...prev,
              usage: {
                prompt_tokens: evt.prompt_tokens,
                completion_tokens: evt.completion_tokens,
                total_tokens: evt.total_tokens,
              },
            }));
          } else if (evt.type === 'error') {
            failure = { code: evt.code, message: evt.message, retryable: evt.retryable };
          }
        }
      }
      failure = { code: 'stream_interrupted', message: '响应在结束前断开。', retryable: true };
    } catch (err) {
      if (!controller.signal.aborted) {
        failure = { code: 'client', message: `请求失败：${err}`, retryable: !!target };
      }
    } finally {
      // 已提交的调查即使浏览器停止读取，也要由服务端确认实际终态。
      const aborted = controller.signal.aborted;
      const status = aborted && target ? 'interrupted' : finishedStatus(aborted, failure, budgetSummary, Boolean(target));
      const run: ReplyRun = status === 'interrupted' ? { status } : {
        status, finishedAt: Date.now(), elapsedMs: performance.now() - startedAt,
      };
      const error = aborted || isRunStop(failure) || status === 'interrupted' ? null : failure;
      controller.abort();
      abortRef.current = null;
      update((prev) => ({ ...prev, steps: finalizeSteps(prev.steps), run, error }));
      setPendingApproval(null);
    }
  };

  const stopRequest = async (action: 'stop' | 'cancel' = 'stop') => {
    if (!loading || stopping) return;
    const controller = abortRef.current;
    const target = currentTarget;
    if (!target) {
      controller?.abort();
    } else {
      setRunCommand(action);
      setCommandError('');
      try {
        const response = await fetch(`${API_URL}/investigations/${target.id}/runs/${target.turn_id}/${action}`,
          { method: 'POST', signal: AbortSignal.timeout(8000) });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        // 只有服务端确认后才关闭本地读取。若 SSE 收尾还没到达，补取最终快照。
        if (controller && controller === abortRef.current) controller.abort();
      } catch {
        setCommandError(`服务端尚未确认${action === 'cancel' ? '取消' : '停止'}，请核对运行状态后重试。`);
        return;
      } finally {
        setRunCommand(null);
      }
    }
    setPendingApproval(null);
    composerRef.current?.focus({ preventScroll: true });
  };

  const retryLastRequest = () => {
    if (loading || preview || abortRef.current) return;
    const request = showInvestigation
      ? activeId && latestTurn && investigationRequest(activeId, latestTurn, activeInvestigation?.incident_context, retrySources)
      : developerRequest;
    if (request) setPreview({ request, retry: true });
  };

  const confirmSend = () => {
    if (!preview || loading || abortRef.current) return;
    const { request, retry } = preview;
    const message = request.body.messages.at(-1)!;
    if (message.investigation && !retry) {
      const { id, turn_id } = message.investigation;
      // eslint-disable-next-line react-hooks/purity -- 仅在点击确认发送时计时，取消预览不创建历史记录。
      const turn: InvestigationTurn = { ...EMPTY_REPLY, id: turn_id, question: message.content, sentAt: Date.now() };
      setRetrySources(request.body.sources);
      setActiveId(id);
      setInvestigations((prev) => activeId ? prev.map((investigation) => investigation.id === id
        ? { ...investigation, draft: '', turns: [...investigation.turns, turn] }
        : investigation) : [{ id, draft: '', turns: [turn], incident_context: request.body.incident_context }, ...prev]);
      setPrompt('');
      setSources([]);
      setSourceError('');
    }
    setPreview(null);
    void send(request);
  };

  const handleSourceSelected = async (files: File[]) => {
    if (!files.length || readingSources) return;
    const selection = ++sourceSelection.current;
    setReadingSources(true);
    setSourceError('');
    try {
      const next = await addSourceFiles(sources, files);
      if (selection === sourceSelection.current) setSources(next);
    } catch (error) {
      if (selection === sourceSelection.current) {
        setSourceError(error instanceof Error ? error.message : '日志文件读取失败。');
      }
    } finally {
      if (selection === sourceSelection.current) setReadingSources(false);
    }
  };

  const handleSubmit = () => {
    if (!historyLoaded || loading || preview || abortRef.current ||
        (mode === 'diagnose_agent' && (syncUnavailable || readingSources || sourceError))) return;
    if (mode === 'approval') {
      send({
        endpoint: 'diagnose_agent',
        body: { messages: [{ role: 'user', content: '审批联调' }], collaboration: true, mock_error: 'approval' },
      });
      return;
    }
    if (!prompt.trim()) return;
    if (mode === 'diagnose_agent') {
      try {
        const context = activeId ? activeInvestigation?.incident_context : incidentContextFromDraft(incidentDraft);
        const turn = { id: crypto.randomUUID(), question: prompt };
        setIncidentError('');
        setPreview({ request: investigationRequest(activeId ?? turn.id, turn, context, sources), retry: false });
      } catch (error) {
        setIncidentError(error instanceof Error ? error.message : '请检查事故上下文。');
      }
      return;
    }
    const endpoint = mode === 'chat' && !streamMode ? 'chat_once' : mode;
    setPreview({ request: prepareDeveloperRequest(endpoint, prompt, history, mockError), retry: false });
  };

  // 人工审批决议：先收掉弹窗和时间线状态（不等网络），再 POST 唤醒后端挂起的 agent_loop。
  // 批准 → 工具继续执行等 tool_result；拒绝 → 后端把 [错误] observation 回传模型继续排查。
  // 请求失败不重试不弹错：后端 5 分钟超时会自动按拒绝收尾
  const handleApproval = async (approved: boolean) => {
    const approval = pendingApproval;
    if (!approval) return;
    setPendingApproval(null);
    updateReply(currentTarget, (prev) => ({
      ...prev,
      steps: resolveApproval(prev.steps, approval.approval_id, approved),
    }));
    try {
      await fetch(`${API_URL}/approve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approval_id: approval.approval_id, approved }),
      });
    } catch {
      // 网络失败：时间线由后端超时拒绝的 tool_result 自然收尾
    }
  };

  const changeMode = (nextMode: ComposerMode) => {
    setMode(nextMode);
    if (nextMode === 'diagnose_agent' && !showInvestigation) {
      scrollToLatest();
      setShowInvestigation(true);
    }
  };

  const switchView = () => {
    if (abortRef.current) return;
    scrollToLatest();
    if (!showInvestigation) setMode('diagnose_agent');
    setShowInvestigation(!showInvestigation);
    composerRef.current?.focus({ preventScroll: true });
  };

  const openInvestigation = (investigation?: Investigation) => {
    if (abortRef.current) return;
    historyDrawerRef.current?.close();
    scrollToLatest();
    const nextId = investigation?.id ?? null;
    if (activeId !== nextId) {
      setInvestigations((prev) => prev.map((item) => item.id === activeId && item.draft !== prompt
        ? { ...item, draft: prompt }
        : item));
      setPrompt(investigation?.draft ?? '');
    } else if (!nextId) {
      setPrompt('');
    }
    setActiveId(nextId);
    setCommandError('');
    setIncidentError('');
    if (!investigation) setIncidentDraft({ ...EMPTY_INCIDENT_DRAFT });
    setShowInvestigation(true);
    setReply(EMPTY_REPLY);
    setHistory([]);
    setMode('diagnose_agent');
    setMockError('');
    sourceSelection.current += 1;
    setReadingSources(false);
    setSources([]);
    setSourceError('');
    setRetrySources(undefined);
    setSavedSources(undefined);
    setStructured(null);
    setFaultInfo(null);
    setPendingApproval(null);
    setDeveloperRequest(null);
    composerRef.current?.focus({ preventScroll: true });
  };

  const updateInvestigationDetails = (id: string, details: Pick<Investigation, 'title' | 'pinned' | 'removedAt'>) => {
    if (abortRef.current) return;
    if (id === activeId && details.removedAt !== undefined) openInvestigation();
    setInvestigations((prev) => prev.map((item) => item.id === id ? { ...item, ...details } : item));
  };

  const historyProps = {
    cases: investigations,
    activeId: showInvestigation ? activeId : null,
    disabled: !historyLoaded || loading,
    loaded: historyLoaded,
    storageError,
    onOpen: openInvestigation,
    onNew: () => openInvestigation(),
    onUpdate: updateInvestigationDetails,
  };

  return (
    <div
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || event.defaultPrevented || event.nativeEvent.isComposing ||
            event.keyCode === 229 || !loading || stopping || pendingApproval) return;
        event.preventDefault();
        stopRequest();
      }}
      className="flex h-dvh overflow-hidden bg-canvas font-sans text-body antialiased"
    >
      <aside className="hidden w-60 shrink-0 border-r border-line bg-sidebar md:block lg:w-64">
        <InvestigationHistory {...historyProps} />
      </aside>

      <dialog
        ref={historyDrawerRef}
        id="investigation-drawer"
        aria-label="调查侧栏"
        onClick={(event) => {
          if (event.target === event.currentTarget) event.currentTarget.close();
        }}
        onKeyDown={(event) => {
          if (event.key === 'Escape') event.stopPropagation();
        }}
        className="fixed inset-y-0 left-0 m-0 h-dvh max-h-none w-64 max-w-[85vw] border-r border-line-strong bg-surface p-0 text-body backdrop:bg-scrim"
      >
        <InvestigationHistory {...historyProps} onClose={() => historyDrawerRef.current?.close()} />
      </dialog>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="shrink-0 border-b border-line">
          <div className="workspace-scroll overflow-hidden">
            <div className="workspace-column flex h-14 items-center gap-2 sm:gap-3">
              <button
                type="button"
                aria-label="打开历史调查"
                aria-haspopup="dialog"
                aria-controls="investigation-drawer"
                onClick={() => historyDrawerRef.current?.showModal()}
                className="min-h-9 shrink-0 rounded-lg border border-line-strong px-2.5 text-xs font-medium text-secondary hover:bg-interactive md:hidden"
              >
                历史
              </button>
              <div className="hidden h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-accent-tint ring-1 ring-accent-line/35 min-[400px]:flex">
                <svg viewBox="0 0 24 24" className="h-4 w-4 text-accent" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M12 3l7 3v5c0 4.5-3 8.5-7 10-4-1.5-7-5.5-7-10V6l7-3z" />
                </svg>
              </div>
              <div className="flex min-w-0 items-baseline gap-2">
                <h1 className="truncate text-[15px] font-semibold tracking-tight text-foreground sm:shrink-0">DevSentinel</h1>
                {showInvestigation && activeInvestigation && (
                  <span className="hidden min-w-0 truncate text-xs text-muted sm:inline" title={investigationTitle(activeInvestigation)}>
                    {investigationTitle(activeInvestigation)}
                  </span>
                )}
              </div>
              <div className="ml-auto flex shrink-0 items-center gap-2 text-xs text-muted">
                <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full max-[400px]:hidden ${loading ? 'animate-pulse bg-accent-line' : 'bg-success'}`} />
                <span role="status">{!historyLoaded ? '加载中' : runCommand === 'cancel' ? '取消中' : stopping ? '停止中'
                  : syncing ? '正在同步' : pendingApproval ? '待审批' : loading ? (showInvestigation ? '诊断中' : '运行中') : '就绪'}</span>
                {currentRun?.status === 'running' && (
                  <ElapsedTime key={currentRun.startedAt} startedAt={currentRun.startedAt} />
                )}
              </div>
              {showInvestigation && activeInvestigation && latestTurn && (
                <HandoffButton key={`${activeInvestigation.id}:${latestTurn.id}`} apiUrl={API_URL}
                  investigationId={activeInvestigation.id} runId={latestTurn.id}
                  question={turns[0].question} busy={loading} />
              )}
              <ThemeToggle />
            </div>
          </div>
        </header>

        <main
          ref={scrollAreaRef}
          aria-label={showInvestigation ? '调查对话' : '开发工具结果'}
          tabIndex={0}
          onScroll={(event) => updateScrollPosition(event.currentTarget)}
          className="workspace-scroll min-h-0 flex-1 overflow-y-auto overscroll-y-contain focus-visible:-outline-offset-2 focus-visible:outline-accent-line"
        >
          <div ref={transcriptRef} className="workspace-column flex min-h-full flex-col gap-5 py-5 sm:py-8">
            <div hidden={!showInvestigation} className="flex flex-1 flex-col gap-5">
              {mode === 'diagnose_agent' && <IncidentContextForm
                value={activeInvestigation ? incidentContextToDraft(activeInvestigation.incident_context) : incidentDraft}
                onChange={(next) => { setIncidentDraft(next); setIncidentError(''); }}
                locked={Boolean(activeInvestigation) || loading}
                hasContext={Boolean(activeInvestigation?.incident_context)} error={incidentError} />}
              {turns.length === 0
                ? (
                  <div className="m-auto max-w-md py-8 text-center">
                    <h2 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">要排查什么故障？</h2>
                    <p className="mt-3 text-sm leading-6 text-muted">粘贴告警、日志或报错，开始调查。</p>
                  </div>
                )
                : turns.map((turn) => {
                  const latestRequest = latestTurn?.id === turn.id;
                  const running = showInvestigation && loading && latestRequest;
                  const usageBlocked = latestRequest && !loading && unknownUsageRun === turn.id &&
                    (turn.run?.status === 'stopped' || turn.run?.status === 'failed' ||
                     (turn.run?.status === 'interrupted' && turn.run.recovery === 'confirmed'));
                  const retry = latestRequest && !loading && !usageBlocked ? retryLastRequest : undefined;
                  return (
                    <article key={turn.id} className="space-y-3">
                      <div className="flex flex-col items-end gap-1.5">
                        <p className="max-w-[90%] rounded-2xl bg-accent-tint px-4 py-3 text-sm leading-6 whitespace-pre-wrap [overflow-wrap:anywhere] text-foreground">
                          {turn.question}
                        </p>
                        <div className="px-1 text-xs text-muted">
                          <MessageTime at={turn.sentAt} label="发送时间" />
                        </div>
                      </div>
                      <ThinkingBlock thinking={turn.thinking} />
                      {/* 同一轮结束后保留用户正在查看的工具详情。 */}
                      {turn.steps.length > 0 && (
                        <details open={latestRequest} className="rounded-xl border border-line px-4 py-3 text-sm text-muted">
                          <summary className="cursor-pointer">查看本轮排查过程</summary>
                          <div className="mt-3"><Timeline steps={turn.steps} /></div>
                        </details>
                      )}
                      {(running || turn.output) && (
                        <OutputPanel output={turn.output} loading={running} streamMode usage={turn.usage} chat />
                      )}
                      <ReplyStatus run={turn.run} onRetry={retry}
                        onResync={latestRequest && !loading && activeId ? () => resync(activeId, turn.id) : undefined} />
                      {usageBlocked && <p role="status" className="px-1 text-xs text-warning">
                        本轮模型用量未知，无法在原预算内重试。请核对已有证据后继续追问。
                      </p>}
                      {turn.error && <ErrorBanner error={turn.error} loading={loading} onRetry={retry} />}
                    </article>
                  );
                })}
              {activeId && latestTurn && <KnowledgePanel key={activeId} apiUrl={API_URL}
                investigationId={activeId} runId={latestTurn.id} question={turns[0]?.question ?? latestTurn.question}
                busy={loading} onBudgetReports={recoverBudgetReports} onIncidentContext={recoverIncidentContext}
                onUnknownUsage={setUnknownUsageRun} onSources={setSavedSources} />}
            </div>
            <div hidden={showInvestigation} className="flex flex-col gap-5">
              <ThinkingBlock thinking={reply.thinking} />
              <Timeline steps={reply.steps} />
              {structured && <DiagnosisCard data={structured} usage={reply.usage} />}
              {faultInfo && <FaultCard data={faultInfo} usage={reply.usage} />}
              {!structured && !faultInfo && (reply.output || developerLoading) && (
                <OutputPanel output={reply.output} loading={developerLoading}
                  streamMode={developerRequest?.endpoint !== 'chat_once'} usage={reply.usage} />
              )}
              <ReplyStatus run={reply.run} onRetry={retryLastRequest} />
              {reply.error && <ErrorBanner error={reply.error} loading={developerLoading} onRetry={retryLastRequest} />}
            </div>
          </div>
        </main>

        <footer className="relative shrink-0 border-t border-line bg-canvas">
          {showLatestButton && (
            <button
              type="button"
              onClick={() => {
                scrollToLatest();
                scrollAreaRef.current?.focus({ preventScroll: true });
              }}
              className="absolute bottom-full left-1/2 z-10 mb-3 -translate-x-1/2 rounded-full border border-line-strong bg-surface px-3 py-1.5 text-xs text-body shadow-lg transition hover:bg-interactive"
            >
              <span aria-hidden="true">↓ </span>回到最新
            </button>
          )}
          <div className="workspace-scroll overflow-hidden">
            <div className="workspace-column py-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
              {commandError && loading && !pendingApproval && <p role="alert" className="mb-2 text-xs text-warning">{commandError}</p>}
              <Toolbar
                inputRef={composerRef}
                prompt={prompt}
                onPromptChange={setPrompt}
                loading={loading}
                stopping={stopping}
                syncUnavailable={syncUnavailable}
                hasInvestigation={turns.length > 0}
                mode={mode}
                onModeChange={changeMode}
                streamMode={streamMode}
                onStreamModeChange={setStreamMode}
                onSubmit={handleSubmit}
                onStop={() => stopRequest()}
                onCancel={showInvestigation ? () => stopRequest('cancel') : undefined}
                mockError={mockError}
                onMockErrorChange={setMockError}
                sources={sources}
                readingSources={readingSources}
                sourceError={sourceError}
                onSourceSelected={handleSourceSelected}
                onSourceRemove={(index) => {
                  if (index !== undefined) setSources((prev) => prev.filter((_, i) => i !== index));
                  setSourceError('');
                }}
                viewAction={developerRequest ? {
                  label: showInvestigation ? '查看开发结果' : '返回调查',
                  onClick: switchView,
                } : undefined}
              />
            </div>
          </div>
        </footer>
      </div>

      {preview && <RequestPreview apiUrl={API_URL} {...preview} onCancel={() => setPreview(null)} onSend={confirmSend}
        savedSources={savedSources && savedSources.runId === latestTurnId ? savedSources.sources : undefined} />}
      {pendingApproval && <ApprovalModal approval={pendingApproval} onResolve={handleApproval}
        onStop={() => stopRequest()} onCancel={showInvestigation ? () => stopRequest('cancel') : undefined}
        stopping={stopping} commandError={commandError} />}
    </div>
  );
}

export default App;
