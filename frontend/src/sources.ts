export const MAX_SOURCE_BYTES = 5 * 1024 * 1024;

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
