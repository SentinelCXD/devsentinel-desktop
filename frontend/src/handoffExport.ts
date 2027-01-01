import type { Handoff } from './handoff.ts';

export type HandoffFile = { name: string; markdown: string };

// 用户描述、文件名和候选分析都是纯文本。每一行都留在原列表项里，避免生成新标题、图片或 HTML。
function markdownText(value: string, indent = 2): string {
  return value.split(/\r\n?|\n|\u2028|\u2029/).map((line) => line
    .replace(/[\p{Cc}\p{Bidi_Control}]/gu, ' ').trim()
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replace(/[\\`*[\]~|#]|(?<!\w)_|_(?!\w)/g, '\\$&')
    .replace(/^[-+=]/, '\\$&').replace(/^(\d+)([.)])/, '$1\\$2')
  ).filter(Boolean).join('  \n' + ' '.repeat(indent));
}

/** 只接受交接文档；预览中的证据原文不会传入序列化函数。 */
export function createHandoffFile(report: Handoff): HandoffFile {
  const lines = [
    '# DevSentinel · RCA 交接报告', '',
    `- 结论状态：${report.conclusion}`,
    `- 证据引用：${report.citations}`,
    `- 调查进度：${markdownText(report.progress)}`,
    `- 生成时间：${markdownText(report.generatedAt)}`,
    `- 调查 ID：${markdownText(report.investigationId)}`,
    `- 截至轮次：${markdownText(report.runId)}`,
  ];
  for (const section of report.sections) {
    lines.push('', `## ${section.title}`, '');
    for (const [i, item] of section.items.entries()) {
      const prefix = section.title === '下一步' ? `${i + 1}. ` : '- ';
      const label = item.label ? `**${markdownText(item.label)}**：` : '';
      const refs = item.references?.map((n) => ` [${n}]`).join('') ?? '';
      const text = markdownText(item.text, prefix.length);
      lines.push(`${prefix}${label}${text}${refs}`);
    }
  }
  lines.push('', '## 证据索引', '');
  if (!report.index.length) lines.push('暂无可回查的证据。');
  else {
    lines.push('按编号在本机调查中回查对应证据，文件不附工具原文。', '');
    for (const [i, entry] of report.index.entries()) {
      const metadata = [entry.id, entry.tool, entry.location, `轮次 ${entry.runId}`];
      lines.push(`${i + 1}. ${metadata.filter(Boolean).map((field) => markdownText(field)).join(' · ')}`);
    }
  }
  const timestamp = report.generatedAt.replace(/\D/g, '').slice(0, 14);
  const id = report.investigationId.replace(/[^a-zA-Z0-9]/g, '').slice(0, 12);
  return { name: `DevSentinel-RCA-${timestamp}-${id}.md`, markdown: lines.join('\n') + '\n' };
}

type SaveWindow = Window & {
  showSaveFilePicker?: (options: {
    suggestedName: string;
    types: { description: string; accept: Record<string, string[]> }[];
  }) => Promise<FileSystemFileHandle>;
};

/** 仅由用户在预览中点击触发。取消选择或写入失败时不能再触发一次下载。 */
export async function saveHandoff(file: HandoffFile): Promise<'saved' | 'cancelled' | 'download'> {
  const host = window as SaveWindow;
  if (host.showSaveFilePicker) {
    let handle: FileSystemFileHandle;
    try {
      handle = await host.showSaveFilePicker({
        suggestedName: file.name,
        types: [{ description: 'Markdown', accept: { 'text/markdown': ['.md'] } }],
      });
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return 'cancelled';
      throw error;
    }
    const stream = await handle.createWritable();
    try {
      await stream.write(file.markdown);
      await stream.close();
    } catch (error) {
      await stream.abort().catch(() => {});
      throw error;
    }
    return 'saved';
  }

  const link = document.createElement('a');
  link.download = file.name;
  link.href = URL.createObjectURL(new Blob([file.markdown], { type: 'text/markdown;charset=utf-8' }));
  try {
    link.click();
    return 'download';
  } finally {
    // 给下载管理器留出接管 Blob 的时间。
    setTimeout(() => URL.revokeObjectURL(link.href), 30_000);
  }
}
