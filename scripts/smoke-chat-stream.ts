import assert from 'node:assert/strict';
import test from 'node:test';
import { readChatStream } from '../src/lib/chatStream';

const encoder = new TextEncoder();
const headers = { 'Content-Type': 'text/event-stream; charset=utf-8' };
const answer = 'data: {"type":"ai_response","content":"部分回答"}\n\n';

test('reads CRLF frames split across chunks, including UTF-8 and multiline data', async () => {
  const bytes = encoder.encode(': heartbeat\r\ndata: {"type":"ai_response",\r\ndata:"content":"薄荷"}\r\n\r\ndata: [DONE]\r\n\r\n');
  let cancelled = false;
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
    },
    cancel() { cancelled = true; },
  });
  const events: unknown[] = [];

  await readChatStream(new Response(stream, { headers }), new AbortController().signal, (event) => events.push(event));

  assert.deepEqual(events, [{ type: 'ai_response', content: '薄荷' }]);
  assert.equal(cancelled, true);
  assert.equal(stream.locked, false);
});

test('keeps dispatched text and rejects EOF without a complete DONE frame', async () => {
  for (const suffix of ['', 'data: [DONE]', 'data: [DONE]\n']) {
    const received: unknown[] = [];
    const response = new Response(answer + suffix, { headers });

    await assert.rejects(
      readChatStream(response, new AbortController().signal, (event) => received.push(event.content)),
      /已中断/,
    );

    assert.deepEqual(received, ['部分回答']);
    assert.equal(response.body?.locked, false);
  }
});

test('accepts a DONE frame delimited by bare CR before EOF', { timeout: 1000 }, async () => {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) { controller.enqueue(encoder.encode('data: [DONE]\r\r')); },
  });
  const response = new Response(stream, { headers });
  await readChatStream(response, new AbortController().signal, () => assert.fail('Unexpected event'));
});

test('rejects non-stream success and HTTP failure before dispatching events', async () => {
  const html = new Response('<html>Not the agent</html>', { headers: { 'Content-Type': 'text/html' } });
  await assert.rejects(
    readChatStream(html, new AbortController().signal, () => assert.fail('Unexpected event')),
    /未返回有效的回答流/,
  );
  const failure = new Response(answer, { headers, status: 502 });
  await assert.rejects(
    readChatStream(failure, new AbortController().signal, () => assert.fail('Unexpected event')),
    /HTTP 502/,
  );
});

test('reports a transport read failure after delivering partial text', async () => {
  let delivered = false;
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (delivered) {
        controller.error(new TypeError('Connection reset'));
        return;
      }
      delivered = true;
      controller.enqueue(encoder.encode(answer));
    },
  });
  const received: unknown[] = [];

  await assert.rejects(
    readChatStream(new Response(stream, { headers }), new AbortController().signal, (event) => received.push(event.content)),
    /已中断/,
  );

  assert.deepEqual(received, ['部分回答']);
  assert.equal(stream.locked, false);
});

test('treats a server error frame as terminal even if DONE follows', async () => {
  const response = new Response(answer + 'data: {"type":"error_message","content":"模拟上游错误"}\n\ndata: [DONE]\n\n', { headers });
  const received: unknown[] = [];

  await assert.rejects(
    readChatStream(response, new AbortController().signal, (event) => received.push(event.content)),
    /模拟上游错误/,
  );

  assert.deepEqual(received, ['部分回答']);
  assert.equal(response.body?.locked, false);
});

test('a local stop cancels a blocked read and reports the abort reason', async () => {
  let cancelled = false;
  const stream = new ReadableStream<Uint8Array>({
    cancel() { cancelled = true; },
  });
  const controller = new AbortController();
  const pending = readChatStream(new Response(stream, { headers }), controller.signal, () => assert.fail('Unexpected event'));
  controller.abort();

  await assert.rejects(pending, { name: 'AbortError' });
  assert.equal(cancelled, true);
  assert.equal(stream.locked, false);
});
