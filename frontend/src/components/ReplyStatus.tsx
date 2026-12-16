import { useEffect, useState } from 'react';
import type { ReplyRun } from '../type';

const localTime = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const localDateTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium' });

export function MessageTime({ at, label }: { at: number; label: string }) {
  return (
    <time dateTime={new Date(at).toISOString()} title={`${label} ${localDateTime.format(at)}`} className="tabular-nums">
      {localTime.format(at)}
    </time>
  );
}

function formatElapsed(milliseconds: number) {
  const totalSeconds = Math.round(milliseconds / 100) / 10;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = Math.floor(totalSeconds % 60);
  return minutes > 0 ? `${minutes} 分 ${seconds} 秒` : `${totalSeconds} 秒`;
}

export function ElapsedTime({ startedAt }: { startedAt: number }) {
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    const tick = window.setInterval(() => setSeconds(Math.floor((performance.now() - startedAt) / 1000)), 1000);
    return () => window.clearInterval(tick);
  }, [startedAt]);

  return <span className="tabular-nums" aria-live="off">{formatElapsed(seconds * 1000)}</span>;
}

export default function ReplyStatus({ run, onRetry }: { run: ReplyRun | null; onRetry?: () => void }) {
  if (!run || run.status === 'running' || run.status === 'stopping') return null;
  const finished = 'finishedAt' in run;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-1 text-xs text-muted">
      <span role="status" className="flex flex-wrap items-center gap-x-3">
        {run.status === 'stopped' && <span className="text-warning">已停止</span>}
        {run.status === 'limited' && <span className="text-warning">预算已停止</span>}
        {run.status === 'failed' && <span className="text-danger">请求失败</span>}
        {run.status === 'interrupted' && <span className="text-warning">上次运行中断</span>}
        {finished && <MessageTime at={run.finishedAt} label="结束时间" />}
        {finished && <span className="tabular-nums">用时 {formatElapsed(run.elapsedMs)}</span>}
      </span>
      {(run.status === 'stopped' || run.status === 'interrupted') && onRetry && (
        <button type="button" onClick={onRetry} className="rounded-md px-2 py-1 text-accent transition hover:bg-accent-tint">
          重试本轮
        </button>
      )}
    </div>
  );
}
