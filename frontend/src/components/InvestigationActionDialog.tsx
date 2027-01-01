import { useId, useLayoutEffect, useRef, useState } from 'react';

const TITLE_LIMIT = 80;

export default function InvestigationActionDialog({ action, title, onCancel, onConfirm }: {
  action: 'rename' | 'remove';
  title: string;
  onCancel: () => void;
  onConfirm: (title: string) => void;
}) {
  const [name, setName] = useState(title.slice(0, TITLE_LIMIT));
  const dialogRef = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  const rename = action === 'rename';

  useLayoutEffect(() => {
    dialogRef.current?.showModal();
    if (rename) {
      inputRef.current?.focus();
      inputRef.current?.select();
    } else {
      cancelRef.current?.focus();
    }
  }, [rename]);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      aria-describedby={rename ? undefined : descriptionId}
      onClose={onCancel}
      onKeyDown={(event) => {
        if (event.key === 'Escape') event.stopPropagation();
      }}
      className="m-auto max-h-[calc(100dvh-2rem)] w-96 max-w-[calc(100%-2rem)] overflow-y-auto rounded-xl border border-line-strong bg-surface p-4 text-body shadow-xl backdrop:bg-scrim"
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (rename && !name.trim()) return;
          dialogRef.current?.close();
          onConfirm(name.trim());
        }}
      >
        <h2 id={titleId} className="mb-3 text-sm font-semibold text-foreground">
          {rename ? '重命名调查' : '删除调查'}
        </h2>
        {rename ? (
          <input
            ref={inputRef}
            aria-label="调查名称"
            value={name}
            onChange={(event) => setName(event.target.value)}
            maxLength={TITLE_LIMIT}
            required
            className="w-full rounded-lg border border-line-strong bg-canvas px-3 py-2 text-base text-foreground focus-visible:outline-2 focus-visible:outline-accent-line sm:text-sm"
          />
        ) : (
          <p id={descriptionId} className="text-sm leading-6 text-secondary [overflow-wrap:anywhere]">
            将「{title.slice(0, TITLE_LIMIT)}{title.length > TITLE_LIMIT ? '…' : ''}」移到「最近删除」。你可以在那里恢复调查。
            此操作保留本机历史和后端的日志、证据与案例，已发送的内容也无法收回。
          </p>
        )}
        <div className="mt-4 flex justify-end gap-2">
          <button ref={cancelRef} type="button" onClick={() => dialogRef.current?.close()} className="min-h-9 rounded-lg px-3 text-sm hover:bg-interactive">
            取消
          </button>
          <button
            type="submit"
            disabled={rename && !name.trim()}
            className={`min-h-9 rounded-lg px-3 text-sm font-medium disabled:opacity-40 ${rename ? 'bg-action text-on-action hover:bg-action-hover' : 'bg-danger-tint text-danger hover:bg-danger-hover'}`}
          >
            {rename ? '保存' : '移到最近删除'}
          </button>
        </div>
      </form>
    </dialog>
  );
}
