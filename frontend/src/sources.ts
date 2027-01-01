export const MAX_SOURCE_BYTES = 5 * 1024 * 1024;
export const MAX_SOURCE_COUNT = 4;
export const MAX_SOURCE_LINES = 200_000;

export type SourceAttachment = {
  name: string;
  content: string;
  bytes: number;
};

export function sourceByteSize(content: string): number {
  return new TextEncoder().encode(content).byteLength;
}

export function validateSourceText(name: string, content: string, bytes = sourceByteSize(content)): void {
  if (!name.trim()) throw new Error('文件名为空，无法授权。');
  if (content.includes('\0')) throw new Error('日志内容包含 NUL 字符，无法读取。');
  if (bytes > MAX_SOURCE_BYTES) throw new Error('日志文件不能超过 5 MiB。');
  // 与后端 str.splitlines() 一致：CRLF 算一个换行，末尾换行不再多计一行。
  // eslint-disable-next-line no-control-regex -- Python 也将文件、组和记录分隔符视作换行。
  const separator = /\r\n|[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]/g;
  let lines = content ? 1 : 0;
  while (separator.test(content) && separator.lastIndex < content.length) {
    if (++lines > MAX_SOURCE_LINES) throw new Error(`日志文件不能超过 ${MAX_SOURCE_LINES} 行。`);
  }
}

export async function readSourceFile(file: File): Promise<SourceAttachment> {
  if (file.size > MAX_SOURCE_BYTES) throw new Error('日志文件不能超过 5 MiB。');
  const buffer = await file.arrayBuffer();
  let content: string;
  try {
    content = new TextDecoder('utf-8', { fatal: true }).decode(buffer);
  } catch {
    throw new Error('日志文件不是有效的 UTF-8 文本。');
  }
  const bytes = sourceByteSize(content);
  validateSourceText(file.name, content, bytes);
  return { name: file.name, content, bytes };
}

// 部署记录和请求日志可能分开导出。整组校验通过后再更新选择，避免部分读取失败时悄悄漏掉来源。
export async function addSourceFiles(selected: SourceAttachment[], files: File[]): Promise<SourceAttachment[]> {
  if (selected.length + files.length > MAX_SOURCE_COUNT) {
    throw new Error(`每轮最多选择 ${MAX_SOURCE_COUNT} 个日志文件。`);
  }
  const added = await Promise.all(files.map(async (file) => {
    try {
      return await readSourceFile(file);
    } catch (error) {
      throw new Error(`「${file.name}」${error instanceof Error ? error.message : '日志文件读取失败。'}`, { cause: error });
    }
  }));
  const next = [...selected];
  for (const item of added) {
    if (!next.some((source) => source.name === item.name && source.content === item.content)) next.push(item);
  }
  return next;
}
