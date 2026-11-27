interface ChatStreamEvent {
  type: string;
  content?: string;
  name?: string;
  input_tokens?: number;
  output_tokens?: number;
  total_tokens?: number;
}

const interruptedMessage = '回答连接已中断，已收到的内容可能不完整。请重试。';

export async function readChatStream(
  response: Response,
  signal: AbortSignal,
  onEvent: (event: ChatStreamEvent) => void,
) {
  const mediaType = response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase();
  if (!response.ok || mediaType !== 'text/event-stream' || !response.body) {
    void response.body?.cancel().catch(() => undefined);
    throw new Error(response.ok ? 'Agent 未返回有效的回答流。请重试。' : `Agent 请求失败（HTTP ${response.status}）。`);
  }

  const reader = response.body.getReader();
  const cancelReader = () => { void reader.cancel().catch(() => undefined); };
  signal.addEventListener('abort', cancelReader, { once: true });
  const decoder = new TextDecoder();
  const dataLines: string[] = [];
  let buffer = '';
  let afterCR = false;

  try {
    signal.throwIfAborted();
    while (true) {
      const { done, value } = await reader.read().catch(() => {
        signal.throwIfAborted();
        throw new Error(interruptedMessage);
      });
      signal.throwIfAborted();
      const chunk = done ? decoder.decode() : decoder.decode(value, { stream: true });
      if (chunk) {
        // A CR ends the line even if the LF in a CRLF pair arrives later.
        buffer += afterCR && chunk.startsWith('\n') ? chunk.slice(1) : chunk;
        afterCR = chunk.endsWith('\r');
      }

      let offset = 0;
      for (const ending of buffer.matchAll(/\r\n?|\n/g)) {
        const line = buffer.slice(offset, ending.index);
        offset = ending.index + ending[0].length;
        if (line === 'data') dataLines.push('');
        if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''));
        if (line !== '' || dataLines.length === 0) continue;

        const data = dataLines.join('\n');
        dataLines.length = 0;
        if (!data) continue;
        if (data === '[DONE]') return;

        let event: ChatStreamEvent;
        try {
          event = JSON.parse(data);
          if (typeof event?.type !== 'string') throw new Error();
        } catch {
          throw new Error('Agent 返回了无法解析的回答数据。请重试。');
        }
        if (event.type === 'error_message') {
          throw new Error(event.content || 'Agent 未能完成回答。请重试。');
        }
        onEvent(event);
        signal.throwIfAborted();
      }

      if (done) throw new Error(interruptedMessage);
      buffer = buffer.slice(offset);
    }
  } finally {
    signal.removeEventListener('abort', cancelReader);
    cancelReader();
    reader.releaseLock();
  }
}
