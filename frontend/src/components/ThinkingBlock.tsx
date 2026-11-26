// 思考过程：左侧强调线标识这是「过程」而非结论，原生 details 折叠
export default function ThinkingBlock({ thinking }: { thinking: string }) {
  if (!thinking) return null;
  return (
    <details className="group rounded-xl border border-zinc-800/80 bg-zinc-900/40 px-4 py-3 text-sm">
      <summary className="flex cursor-pointer list-none items-center gap-2 text-xs font-medium text-zinc-400 select-none hover:text-zinc-200">
        <span className="text-zinc-600 transition-transform group-open:rotate-90">›</span>
        思考过程
      </summary>
      <p className="mt-3 max-h-72 overflow-y-auto border-l border-violet-500/40 pl-3 text-[13px] leading-6 whitespace-pre-wrap text-zinc-400">
        {thinking}
      </p>
    </details>
  );
}
