import { useState, useRef } from 'react';
import type { Message, LLMErrorInfo, StreamEvent, DiagnosisResult, FaultInfo, Usage } from './type';
import Toolbar from './components/Toolbar';
import ErrorBanner from './components/ErrorBanner';
import ThinkingBlock from './components/ThinkingBlock';
import DiagnosisCard from './components/DiagnosisCard';
import FaultCard from './components/FaultCard';
import OutputPanel from './components/OutputPanel';
import Timeline from './components/Timeline';
import { applyEvent, finalizeSteps, isTimelineEvent, resolveApproval, type TimelineStep } from './timeline';
import ApprovalModal, { type ApprovalEvent } from './components/ApprovalModal';

const App: React.FC = () => {
  const [prompt, setPrompt] = useState('');
  const [output, setOutput] = useState('');
  // 思考过程
  const [thinking, setThinking] = useState('');
  const [loading, setLoading] = useState(false);
  const [usage, setUsage] = useState<Usage | null>(null);
  // 流式模式开关
  const [streamMode, setStreamMode] = useState(true);

  const [faultInfo, setFaultInfo] = useState<FaultInfo | null>(null);

  // 错误态：独立于 output——错误是「状态」不是文本，UI 上单独渲染成 banner
  const [error, setError] = useState<LLMErrorInfo | null>(null);
  // 调试：故障注入下拉框选的值（"" = 不注入），传给后端的 mock_error 字段
  const [mockError, setMockError] = useState('');

  // 维护历史对话记录
  const [history, setHistory] = useState<Message[]>([]);

  // 结构化诊断结果：独立状态，渲染成卡片而不是拼进 output 文本
  const [structured, setStructured] = useState<DiagnosisResult | null>(null);

  // 排查时间线：step / tool_call / tool_result 等过程事件折叠成的步骤列表
  const [steps, setSteps] = useState<TimelineStep[]>([]);

  // 待处理的人工审批：approval_required 事件到达时填上，用户点批准/拒绝后清空。
  // 后端 agent_loop 此时正挂起等 /api/agent/approve，SSE 流保持打开
  const [pendingApproval, setPendingApproval] = useState<ApprovalEvent | null>(null);

  // 用于取消请求
  const abortRef = useRef<AbortController | null>(null);

  /**
   * 发送一条对话的核心逻辑（流式/非流式共用）。
   * 抽出来的原因：「重试」按钮要复用它——参数就是要发的完整消息列表，
   * 重试时直接把 history（末尾是没得到回复的 user message）再传进来即可。
   */
  const send = async (messagesToSend: Message[], url = 'http://127.0.0.1:8000/api/agent/chat') => {
    setOutput('');
    setLoading(true);
    setUsage(null);
    setError(null);
    setStructured(null);
    setFaultInfo(null);
    setThinking('');
    setSteps([]);

    // ---------- 非流式 ----------
    if (!streamMode) {
      try {
        const res = await fetch('http://127.0.0.1:8000/api/agent/chat_once', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          // mockError 为空字符串时 undefined 字段会被 JSON.stringify 丢弃，不影响正常请求
          body: JSON.stringify({ messages: messagesToSend, mock_error: mockError || undefined }),
        });
        // 后端出错时返回 HTTPException，body 是 {detail: {code, message, retryable}}
        if (!res.ok) {
          const data = await res.json().catch(() => null);
          setError(
            data?.detail ?? { code: 'http_error', message: `HTTP ${res.status}`, retryable: false },
          );
          return;
        }
        const data = await res.json();
        setOutput(data.answer);
        setUsage(data.usage);
        // 成功才追加 assistant。user message 在 handleDiagnose 里已写进 history
        setHistory((prev) => [...prev, { role: 'assistant', content: data.answer }]);
      } catch (err) {
        setError({ code: 'client', message: `请求失败：${err}`, retryable: false });
      } finally {
        setLoading(false);
      }
      return;
    }

    // ---------- 流式（POST + 手动读流）----------
    abortRef.current = new AbortController();   // 每次请求都是新的，不能用旧的
    try {
      const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: messagesToSend, mock_error: mockError || undefined }),
        // body: JSON.stringify({ messages: messagesToSend, mock_error: mockError || undefined, stop: ["##", "-"] }),
        signal: abortRef.current.signal,        // 配合停止按钮（见最后）
      });

      if (!res.ok) {
        const data = await res.json().catch(() => null);
        setError(
          data?.detail ?? { code: 'http_error', message: `HTTP ${res.status}`, retryable: false },
        );
        return;
      }

      // 如果响应没有 body，抛出错误
      if (!res.body) throw new Error('响应没有 body');
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let fullText = '';
      let finished = false;

      /**
       * 真正的生产实现还会加一个保护：buffer 长度上限（比如 1MB）——如果后端出问题一直不发 \n\n，buffer 会无限膨胀撑爆内存
       * 如果出现撑爆现象：防御顺序：限上限（断连报错）→ 用更严谨的协议（长度前缀）→ 背压（让上游慢下来）
       */
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const parts = buffer.split('\n\n');
        buffer = parts.pop()!;

        for (const part of parts) {
          if (!part.startsWith('data: ')) continue;
          const raw = part.slice(6);
          // if (raw === '[DONE]') { finished = true; break; }

          const evt = JSON.parse(raw) as StreamEvent;
          if (evt.type === 'done') { finished = true; break; }
          // 过程事件统一交给时间线 reducer，不再拼进 output / thinking 文本
          if (isTimelineEvent(evt)) {
            setSteps((prev) => applyEvent(prev, evt));
            // 审批事件额外触发弹窗（时间线里同时把该工具标成"待审批"）
            if (evt.type === 'approval_required') {
              setPendingApproval(evt);
            }
          }
          else if (evt.type === 'reasoning') {
            setThinking((prev) => prev + evt.text);   // 打字机效果靠累积
          }
          else if (evt.type === 'content') {
            fullText += evt.text;
            setOutput((prev) => prev + evt.text);   // 打字机效果靠累积
          } else if (evt.type === 'usage') {
            setUsage({
              prompt_tokens: evt.prompt_tokens,
              completion_tokens: evt.completion_tokens,
              total_tokens: evt.total_tokens,
            });
          } else if (evt.type === 'error') {
            // 后端协议内错误（SSE 仍是 200 + 正常收尾）：已显示的内容保留，
            // error 进独立状态渲染成 banner
            setError({ code: evt.code, message: evt.message, retryable: evt.retryable });
            finished = true;
            break;
          }
        }
        if (finished) break;
      }

      // ★ 关键一步：成功才写回历史（模型才有"记忆"）。
      // 出错时不追加 assistant——此时 history 末尾还是那条 user message，
      // 正好留给重试复用。空回复（没收到任何 content）也不算成功
      if (fullText) {
        setHistory((prev) => [...prev, { role: 'assistant', content: fullText }]);
      }
    } catch (err) {
      if (err instanceof Error && err.name === 'AbortError') {
        // 用户主动取消：已收到的内容保留
        setOutput((prev) => prev + '\n[已停止]');
      } else {
        setError({ code: 'client', message: `请求失败：${err}`, retryable: false });
      }
    } finally {
      setLoading(false);      // 流式没有 loading 自然结束的时机，在这里兜底
      setSteps(finalizeSteps); // 不管正常结束、出错还是停止，都把没跑完的步骤 / 工具收尾
      setPendingApproval(null); // 流都结束了，审批框不可能再有结果——后端超时会自动按拒绝处理
    }
  };

  // 工作流诊断：固定流水线（提取→grep→总结），走 diagnose_workflow 接口
  const handleWorkflow = () => {
    if (!prompt.trim()) {
      setError({ code: 'input_required', message: '请输入故障描述', retryable: false });
      return;
    }
    send([{ role: 'user', content: prompt }], 'http://127.0.0.1:8000/api/agent/diagnose_workflow');
  };

  // Agent 诊断：模型自主决定调工具/停止（手写 Agent 循环）
  const handleAgent = () => {
    if (!prompt.trim()) {
      setError({ code: 'input_required', message: '请输入故障描述', retryable: false });
      return;
    }
    send([{ role: 'user', content: prompt }], 'http://127.0.0.1:8000/api/agent/diagnose_agent');
  };

  const handleDiagnose = () => {
    if (!prompt.trim()) {
      setError({ code: 'input_required', message: '请输入故障描述', retryable: false });
      return;
    }
    // user message 一旦「发出」就先写进 history——即使后端报错，这句话也是
    // 对话的一部分；失败时它留在末尾，「重试」直接拿整个 history 重发
    const newHistory = [...history, { role: 'user', content: prompt } as Message];
    setHistory(newHistory);
    send(newHistory);
  };

  // 重试：history 末尾应该是上次失败的 user message，原样重发
  const handleRetry = () => {
    if (history[history.length - 1]?.role === 'user') {
      send(history);
    }
  };

  // 人工审批决议：先收掉弹窗和时间线状态（不等网络），再 POST 唤醒后端挂起的 agent_loop。
  // 批准 → 工具继续执行等 tool_result；拒绝 → 后端把 [错误] observation 回传模型继续排查。
  // 请求失败不重试不弹错：后端 5 分钟超时会自动按拒绝收尾
  const handleApproval = async (approved: boolean) => {
    const approval = pendingApproval;
    if (!approval) return;
    setPendingApproval(null);
    setSteps((prev) => resolveApproval(prev, approval.approval_id, approved));
    try {
      await fetch('http://127.0.0.1:8000/api/agent/approve', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approval_id: approval.approval_id, approved }),
      });
    } catch {
      // 网络失败：时间线由后端超时拒绝的 tool_result 自然收尾
    }
  };

  // 结构化诊断：调 /api/agent/diagnose_structured，返回字段级数据渲染卡片
  const handleStructuredDiagnose = async () => {
    if (!prompt.trim()) return;
    setOutput('');
    setThinking('');
    setStructured(null);
    setUsage(null);
    setError(null);
    setLoading(true);
    setFaultInfo(null);
    setSteps([]);
    try {
      const res = await fetch('http://127.0.0.1:8000/api/agent/diagnose_structured', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          messages: [{ role: 'user', content: prompt }],
          mock_error: mockError || undefined,
        }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => null);
        setError(data?.detail ?? { code: 'http_error', message: `HTTP ${res.status}`, retryable: false });
        return;
      }
      const data = await res.json();
      setStructured(data.data);
      setUsage(data.usage);
    } catch (err) {
      setError({ code: 'client', message: `请求失败：${err}`, retryable: false });
    } finally {
      setLoading(false);
    }
  };

  // 故障要素提取：调 /api/agent/extract_fault，返回故障要素数据
  const handleExtractFault = async () => {
    if (!prompt.trim()) return;
    setOutput('');
    setThinking('');
    setStructured(null);
    setUsage(null);
    setError(null);
    setLoading(true);
    setSteps([]);
    try {
      const res = await fetch('http://127.0.0.1:8000/api/agent/extract_fault', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          messages: [{ role: 'user', content: prompt }],
          mock_error: mockError || undefined,
        }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => null);
        setError(data?.detail ?? { code: 'http_error', message: `HTTP ${res.status}`, retryable: false });
        return;
      }
      const data = await res.json();
      setFaultInfo(data.data);
      setUsage(data.usage);
    } catch (err) {
      setError({ code: 'client', message: `请求失败：${err}`, retryable: false });
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-zinc-950 font-sans text-zinc-200 antialiased">
      <header className="sticky top-0 z-40 border-b border-zinc-800/70 bg-zinc-950/80 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-3xl items-center gap-3 px-6">
          <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-sky-500/10 ring-1 ring-sky-500/30">
            <svg viewBox="0 0 24 24" className="h-4 w-4 text-sky-400" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 3l7 3v5c0 4.5-3 8.5-7 10-4-1.5-7-5.5-7-10V6l7-3z" />
            </svg>
          </div>
          <div className="flex items-baseline gap-2">
            <h1 className="text-[15px] font-semibold tracking-tight text-zinc-100">DevSentinel</h1>
            <span className="hidden text-xs text-zinc-500 sm:inline">AI 值班助手</span>
          </div>
          <div className="ml-auto flex items-center gap-2 text-xs text-zinc-500">
            <span className={`h-1.5 w-1.5 rounded-full ${loading ? 'animate-pulse bg-sky-400' : 'bg-emerald-500/80'}`} />
            {loading ? '诊断中' : '就绪'}
            <span className="ml-2 rounded-md border border-zinc-800 px-1.5 py-0.5 font-mono text-[10px]">v0.1.0</span>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-3xl space-y-5 px-6 py-8">
        <Toolbar
          prompt={prompt}
          onPromptChange={setPrompt}
          loading={loading}
          streamMode={streamMode}
          onToggleStream={() => setStreamMode(!streamMode)}
          onDiagnose={handleDiagnose}
          onStop={() => abortRef.current?.abort()}
          onNewChat={() => {
            setOutput('');
            setUsage(null);
            setHistory([]);
            setPrompt('');
            setError(null);
            setStructured(null);
            setFaultInfo(null);
            setThinking('');
            setSteps([]);
            setPendingApproval(null);
          }}
          onStructured={handleStructuredDiagnose}
          onExtract={handleExtractFault}
          onWorkflow={handleWorkflow}
          onAgent={handleAgent}
          mockError={mockError}
          onMockErrorChange={setMockError}
        />

        {error && <ErrorBanner error={error} loading={loading} onRetry={handleRetry} />}

        <ThinkingBlock thinking={thinking} />

        <Timeline steps={steps} />

        {structured && !faultInfo && <DiagnosisCard data={structured} usage={usage} />}

        {faultInfo && !structured && <FaultCard data={faultInfo} usage={usage} />}

        {!structured && !faultInfo && (
          <OutputPanel output={output} loading={loading} streamMode={streamMode} usage={usage} />
        )}
      </main>

      {pendingApproval && <ApprovalModal approval={pendingApproval} onResolve={handleApproval} />}
    </div>
  );
}

export default App;