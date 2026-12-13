// 思考过程：左侧强调线标识这是「过程」而非结论，原生 details 折叠
export default function ThinkingBlock({ thinking }: { thinking: string }) {
  if (!thinking) return null;
  return (
    <details className="group rounded-xl border border-line bg-surface px-4 py-3 text-sm">
      <summary className="flex cursor-pointer list-none items-center gap-2 text-xs font-medium text-muted select-none hover:text-body">
        <span className="text-subtle transition-transform group-open:rotate-90">›</span>
        思考过程
      </summary>
      <p className="mt-3 max-h-72 overflow-y-auto border-l border-reasoning/55 pl-3 text-[13px] leading-6 whitespace-pre-wrap text-muted">
        {thinking}
      </p>
    </details>
  );
}
