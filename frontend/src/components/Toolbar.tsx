// 工具栏：输入框 + 全部操作按钮 + 故障注入下拉，纯展示组件，行为通过 props 回调
export default function Toolbar(props: {
  prompt: string;
  onPromptChange: (v: string) => void;
  loading: boolean;
  streamMode: boolean;
  onToggleStream: () => void;
  onDiagnose: () => void;
  onStop: () => void;
  onNewChat: () => void;
  onStructured: () => void;
  onExtract: () => void;
  onWorkflow: () => void;
  onAgent: () => void;
  mockError: string;
  onMockErrorChange: (v: string) => void;
}) {
  // 次要入口收成一排文字按钮，主操作只保留一个，避免一屏彩色按钮抢注意力
  const modes = [
    { label: 'Agent 诊断', onClick: props.onAgent },
    { label: '工作流诊断', onClick: props.onWorkflow },
    { label: '结构化诊断', onClick: props.onStructured },
    { label: '提取故障要素', onClick: props.onExtract },
  ];
  const ghost =
    'rounded-md px-2.5 py-1 text-xs text-zinc-400 transition hover:bg-zinc-800 hover:text-zinc-100 disabled:pointer-events-none disabled:opacity-40';

  return (
    <div className="rounded-2xl border border-zinc-800 bg-zinc-900/60 shadow-sm shadow-black/20 transition focus-within:border-zinc-700">
      <textarea
        rows={3}
        className="block w-full resize-none bg-transparent px-4 pt-4 pb-2 text-sm leading-6 text-zinc-100 placeholder:text-zinc-600 focus:outline-none"
        value={props.prompt}
        onChange={(e) => props.onPromptChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !props.loading) {
            e.preventDefault();
            props.onDiagnose();
          }
        }}
        placeholder="粘贴线上报错 / StackTrace，描述故障现象…"
      />

      <div className="flex flex-wrap items-center gap-1 border-t border-zinc-800/70 px-2 py-2">
        {modes.map((m) => (
          <button key={m.label} type="button" onClick={m.onClick} disabled={props.loading} className={ghost}>
            {m.label}
          </button>
        ))}

        <div className="ml-auto flex items-center gap-1.5">
          {/* 调试：故障注入。选一种错误码，后端直接返回对应错误，不用真把 DeepSeek 打挂 */}
          <select
            disabled={props.loading}
            value={props.mockError}
            onChange={(e) => props.onMockErrorChange(e.target.value)}
            title="故障注入（调试）"
            className={`cursor-pointer appearance-none rounded-md bg-transparent px-2 py-1 text-xs transition hover:bg-zinc-800 focus:outline-none disabled:opacity-40 ${
              props.mockError ? 'text-amber-400' : 'text-zinc-500'
            }`}
          >
            <option value="">正常请求</option>
            <option value="approval">审批流联调</option>
            <option value="auth">模拟 401</option>
            <option value="rate_limit">模拟 429</option>
            <option value="upstream">模拟 5xx</option>
            <option value="timeout">模拟超时</option>
            <option value="connection">模拟断连</option>
          </select>

          <button
            type="button"
            disabled={props.loading}
            onClick={props.onToggleStream}
            title="切换流式 / 非流式"
            className={`flex items-center gap-1.5 ${ghost}`}
          >
            <span className={`relative h-3.5 w-6 rounded-full transition ${props.streamMode ? 'bg-sky-500/80' : 'bg-zinc-700'}`}>
              <span className={`absolute top-0.5 h-2.5 w-2.5 rounded-full bg-white transition-all ${props.streamMode ? 'left-3' : 'left-0.5'}`} />
            </span>
            流式
          </button>

          <button type="button" disabled={props.loading} onClick={props.onNewChat} title="发起新对话" className={ghost}>
            新对话
          </button>

          {props.loading ? (
            <button
              type="button"
              onClick={props.onStop}
              className="flex items-center gap-1.5 rounded-lg bg-zinc-800 px-3.5 py-1.5 text-xs font-medium text-zinc-100 ring-1 ring-zinc-700 transition hover:bg-zinc-700"
            >
              <span className="h-2 w-2 rounded-[2px] bg-red-400" />
              停止
            </button>
          ) : (
            <button
              type="button"
              onClick={props.onDiagnose}
              title="⌘ / Ctrl + Enter"
              className="rounded-lg bg-sky-500 px-3.5 py-1.5 text-xs font-medium text-white shadow-sm shadow-sky-500/20 transition hover:bg-sky-400"
            >
              发起诊断
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
