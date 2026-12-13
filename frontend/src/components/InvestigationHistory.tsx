import { useId, useRef, useState } from 'react';
import { investigationTitle, type Investigation } from '../investigations';
import InvestigationActionDialog from './InvestigationActionDialog';

const formatDate = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' });
const menuButton = 'block w-full rounded-md px-2.5 py-1.5 text-left text-xs hover:bg-interactive focus-visible:outline-2 focus-visible:outline-accent-line';

export default function InvestigationHistory({ cases, activeId, disabled, loaded, storageError, onOpen, onNew, onUpdate, onClose }: {
  cases: Investigation[];
  activeId: string | null;
  disabled: boolean;
  loaded: boolean;
  storageError: boolean;
  onOpen: (investigation: Investigation) => void;
  onNew: () => void;
  onUpdate: (id: string, details: Pick<Investigation, 'title' | 'pinned' | 'removedAt'>) => void;
  onClose?: () => void;
}) {
  const [query, setQuery] = useState('');
  const [showRemoved, setShowRemoved] = useState(false);
  const [action, setAction] = useState<{ kind: 'rename' | 'remove'; investigation: Investigation } | null>(null);
  const [notice, setNotice] = useState('');
  const searchRef = useRef<HTMLInputElement>(null);
  const historyId = useId();
  const search = query.trim().toLowerCase();
  const currentCases = cases.filter((item) => Boolean(item.removedAt) === showRemoved);
  const visibleCases = currentCases.filter((item) =>
    !search || investigationTitle(item).toLowerCase().includes(search) ||
    item.turns.some((turn) => turn.question.toLowerCase().includes(search) || turn.output.toLowerCase().includes(search)),
  ).sort((a, b) => showRemoved
    ? (b.removedAt ?? 0) - (a.removedAt ?? 0)
    : Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)) ||
      b.turns[b.turns.length - 1].sentAt - a.turns[a.turns.length - 1].sentAt);

  const toggleRemoved = () => {
    setShowRemoved(!showRemoved);
    setQuery('');
    setNotice('');
  };

  const focusActions = (id: string) => {
    document.getElementById(`${historyId}-${id}-trigger`)?.focus();
  };

  return (
    <nav aria-label="历史调查" className="flex h-full min-h-0 flex-col">
      <div className="box-content flex h-14 shrink-0 items-center gap-2 border-b border-line px-3">
        <button
          type="button"
          onClick={onNew}
          disabled={disabled}
          className="flex h-9 flex-1 items-center gap-2 rounded-lg border border-line-strong px-3 text-sm leading-5 font-medium text-foreground transition hover:border-accent-line hover:bg-interactive disabled:opacity-45"
        >
          <span
            aria-hidden="true"
            className="grid size-3 shrink-0 place-items-center text-accent before:col-start-1 before:row-start-1 before:h-0.5 before:w-2.5 before:rounded-full before:bg-current after:col-start-1 after:row-start-1 after:h-2.5 after:w-0.5 after:rounded-full after:bg-current"
          />
          新调查
        </button>
        {onClose && (
          <button type="button" onClick={onClose} className="min-h-9 rounded-lg px-2 text-xs text-secondary hover:bg-interactive">
            关闭侧栏
          </button>
        )}
      </div>
      <div className="shrink-0 px-3 pt-3 pb-2">
        <input
          ref={searchRef}
          type="search"
          aria-label="搜索调查"
          placeholder="搜索调查"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          className="block h-9 w-full rounded-lg border border-line bg-surface px-3 text-base leading-5 text-foreground placeholder:text-muted focus-visible:outline-2 focus-visible:outline-accent-line md:text-sm"
        />
      </div>
      <h2 className="shrink-0 px-3 py-2 text-xs font-medium text-muted">
        {showRemoved ? '最近删除' : '历史调查'}
      </h2>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-y-contain px-3 pb-3">
        {storageError && <p role="status" className="px-2 pb-2 text-xs leading-5 text-warning">无法完整读取或保存本机历史。</p>}
        {!loaded && <p className="px-2 py-2 text-xs text-muted">正在加载历史…</p>}
        {loaded && currentCases.length === 0 && (
          <p className="px-2 py-2 text-xs text-muted">{showRemoved ? '最近删除为空。' : '暂无历史调查。'}</p>
        )}
        {loaded && currentCases.length > 0 && visibleCases.length === 0 && (
          <p role="status" className="px-2 py-2 text-xs text-muted">未找到匹配的调查。</p>
        )}
        <ul className="space-y-1">
          {visibleCases.map((investigation) => {
            const title = investigationTitle(investigation);
            const latest = investigation.turns[investigation.turns.length - 1];
            const active = activeId === investigation.id;
            const popoverId = `${historyId}-${investigation.id}`;
            const selectAction = (kind: 'rename' | 'remove') => {
              setNotice('');
              setAction({ kind, investigation });
            };
            const rowLabel = (
              <>
                <span className="block truncate text-sm text-foreground" title={title}>{title}</span>
                <span className="mt-1 block truncate text-xs text-muted">
                  {investigation.pinned && !showRemoved && <span className="text-accent">置顶 · </span>}
                  <time dateTime={new Date(investigation.removedAt ?? latest.sentAt).toISOString()}>
                    {formatDate.format(investigation.removedAt ?? latest.sentAt)}
                  </time>
                </span>
              </>
            );
            return (
              <li key={investigation.id}
                className={`flex items-center gap-1 rounded-lg border pr-1 ${active ? 'border-line-strong bg-interactive' : 'border-transparent'}`}
              >
                {showRemoved ? (
                  <>
                    <div className="min-w-0 flex-1 px-2.5 py-2">{rowLabel}</div>
                    <button
                      type="button"
                      aria-label={`恢复 ${title}`}
                      disabled={disabled}
                      onClick={() => {
                        onUpdate(investigation.id, { removedAt: undefined });
                        setNotice('已恢复到历史调查。');
                        searchRef.current?.focus();
                      }}
                      className="min-h-9 shrink-0 rounded-md px-2 text-xs text-accent hover:bg-interactive disabled:opacity-45"
                    >
                      恢复
                    </button>
                  </>
                ) : (
                  <>
                    <button
                      type="button"
                      aria-current={active ? 'true' : undefined}
                      disabled={disabled}
                      onClick={() => onOpen(investigation)}
                      className="min-w-0 flex-1 rounded-md px-2.5 py-2 text-left transition enabled:hover:bg-interactive disabled:cursor-default"
                    >
                      {rowLabel}
                    </button>
                    <button
                      id={`${popoverId}-trigger`}
                      type="button"
                      aria-label={`更多操作 ${title}`}
                      popoverTarget={popoverId}
                      disabled={disabled}
                      className="min-h-9 w-9 shrink-0 rounded-md text-base leading-none text-secondary hover:bg-interactive-hover focus-visible:outline-2 focus-visible:outline-accent-line disabled:opacity-45"
                    >
                      ···
                    </button>
                    <div id={popoverId} popover="auto"
                      onKeyDown={(event) => {
                        if (event.key === 'Escape') event.stopPropagation();
                      }}
                      className="fixed inset-auto m-0 mt-1 min-w-28 rounded-lg border border-line-strong bg-surface p-1 text-body shadow-xl [position-area:bottom_span-left] [position-try-fallbacks:flip-block]"
                    >
                      <button type="button" className={menuButton} popoverTarget={popoverId} popoverTargetAction="hide"
                        onClick={() => onUpdate(investigation.id, { pinned: !investigation.pinned })}
                      >
                        {investigation.pinned ? '取消置顶' : '置顶'}
                      </button>
                      <button type="button" className={menuButton} popoverTarget={popoverId} popoverTargetAction="hide"
                        onClick={() => selectAction('rename')}
                      >
                        重命名…
                      </button>
                      <button type="button" className={`${menuButton} text-danger`} popoverTarget={popoverId} popoverTargetAction="hide"
                        onClick={() => selectAction('remove')}
                      >
                        删除…
                      </button>
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      </div>
      <div className="shrink-0 border-t border-line px-3 pt-1 pb-[max(0.25rem,env(safe-area-inset-bottom))]">
        <p role="status" className={notice ? 'px-2 pt-2 text-xs text-muted' : 'sr-only'}>{notice}</p>
        <button
          type="button"
          onClick={toggleRemoved}
          className="min-h-9 w-full rounded-md px-2 text-left text-xs text-secondary hover:bg-interactive"
        >
          {showRemoved ? '返回历史调查' : '最近删除'}
        </button>
      </div>
      {action && (
        <InvestigationActionDialog
          action={action.kind}
          title={investigationTitle(action.investigation)}
          onCancel={() => {
            setAction(null);
            focusActions(action.investigation.id);
          }}
          onConfirm={(title) => {
            setAction(null);
            if (action.kind === 'rename') {
              onUpdate(action.investigation.id, { title });
              if (search) searchRef.current?.focus();
              else focusActions(action.investigation.id);
            } else {
              if (action.investigation.id !== activeId) searchRef.current?.focus();
              onUpdate(action.investigation.id, { removedAt: Date.now() });
              setNotice('已移到最近删除。');
            }
          }}
        />
      )}
    </nav>
  );
}
