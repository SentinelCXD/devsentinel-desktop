import type { Usage } from '../type';

// token 用量胶囊行：三个模式共用，抽成小组件避免重复
const UsageChips: React.FC<{ usage: Usage }> = ({ usage }) => {
  const items = [
    ['输入', usage.prompt_tokens],
    ['输出', usage.completion_tokens],
    ['合计', usage.total_tokens],
  ] as const;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-zinc-500">
      <span className="text-zinc-600">Tokens</span>
      {items.map(([label, n]) => (
        <span key={label}>
          {label} <span className="font-mono text-zinc-300 tabular-nums">{n.toLocaleString()}</span>
        </span>
      ))}
    </div>
  );
};

export default UsageChips;
