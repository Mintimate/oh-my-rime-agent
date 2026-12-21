import assert from 'node:assert/strict';
import { once } from 'node:events';
import { test } from 'node:test';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { AddressInfo } from 'node:net';
import { createAgentServer } from '../server/http';
import { difySandbox } from '../server/sandbox';
import { openSessions } from '../server/sessions';
import { diagnoseUploadedRimeDirectory } from '../agents/chat/_uploads';
import { createSSEResponse, sseEvent } from '../agents/_shared';

const env = { SANDBOX_BASE_URL: 'http://gateway:8194', SANDBOX_API_KEY: 'offline-only' };

test('Dify receives an in-memory Python diagnostic with network disabled', async () => {
  let calls = 0;
  const sandbox = difySandbox(env, undefined, async (url, init) => {
    calls++;
    assert.equal(String(url), 'http://gateway:8194/v1/sandbox/run');
    assert.equal(new Headers(init?.headers).get('x-api-key'), env.SANDBOX_API_KEY);
    assert.equal(init?.redirect, 'error');
    const body = JSON.parse(String(init?.body));
    assert.equal(body.language, 'python3');
    assert.equal(body.enable_network, false);
    assert.equal(body.preload, '');
    assert.doesNotMatch(body.code, /pathlib|write_text|shutil|\/tmp\//);
    return Response.json({ code: 0, data: { stdout: '{"files":[{"tab_lines":[2]}]}', error: '' } });
  });
  const result = await diagnoseUploadedRimeDirectory([
    { path: 'weasel.custom.yaml', content: 'patch:\n\tfoo: 1' },
  ], sandbox, 'test-id');
  assert.equal(calls, 1);
  assert.equal(result?.report.sandbox.ok, true);
  assert.match(result!.summaryText, /tab_lines.*2/);
});

test('HTTP errors, invalid outputs, timeouts and large probes fail safely', async () => {
  for (const raw of [{ code: -400 }, { code: 0, data: { error: 'timeout', stdout: '{}' } },
    { code: 0, data: { stdout: 'not json' } }]) {
    const d = difySandbox(env, undefined, async () => Response.json(raw))!;
    assert.ok((await d.runCode('print(1)')).error);
  }
  const d = difySandbox(env, undefined, async () => new Response('private', { status: 401 }))!;
  await assert.rejects(d.runCode(''), /HTTP 401/);
  await assert.rejects(d.runCode('a'.repeat(1024 * 1024)), /too large/);
  const cancelled = difySandbox(env, AbortSignal.abort(), async () => assert.fail())!;
  await assert.rejects(cancelled.runCode(''), { name: 'AbortError' });
  const check = await diagnoseUploadedRimeDirectory([{ path: 'default.custom.yaml', content: 'patch:\n\tx: 1' }], d, 'test');
  assert.match(check!.summaryText, /tab_character/);
  assert.match(check!.summaryText, /Only static/);
  assert.doesNotMatch(check!.summaryText, /private/);
});

test('SQLite history survives reopening and remains isolated', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'omr-session-'));
  const file = join(dir, 'sessions.db');
  let store = openSessions(file);
  t.after(() => { store.close(); rmSync(dir, { recursive: true }); });
  const msg = { role: 'user' as const, content: 'hello' };
  await store.openaiSession('a').addItems([msg]);
  store.close();
  store = openSessions(file);
  assert.deepEqual(await store.openaiSession('a').getItems(), [msg]);
  assert.deepEqual(await store.openaiSession('b').getItems(), []);
  assert.deepEqual(await store.openaiSession('a').popItem(), msg);
  assert.deepEqual(await store.openaiSession('a').getItems(), []);
});

test('HTTP streams immediately, scopes stop, and rejects non-agent routes', { timeout: 8000 }, async t => {
  let stopped = false;
  const server = createAgentServer({ SESSION_DB: ':memory:', ...env }, async ctx => {
    assert.ok(ctx.sandbox);
    return createSSEResponse(async function* (signal) {
      yield sseEvent({ type: 'thinking', content: 'first' });
      await once(signal!, 'abort');
      stopped = true;
    }, ctx.request.signal);
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.closeAllConnections(); server.close(); });
  const url = 'http://127.0.0.1:' + (server.address() as AddressInfo).port;
  const post = (path: string, cookie = '') => fetch(url + path, {
    method: 'POST', headers: { cookie, 'content-type': 'application/json', 'makers-conversation-id': 'sample-123' },
    body: JSON.stringify({ message: 'hi', conversation_id: 'sample-123' }),
  });
  assert.equal((await fetch(url + '/health')).status, 200);
  assert.equal((await fetch(url + '/.env')).status, 404);
  assert.equal((await post('/v1/sandbox/run')).status, 404);
  const stream = await post('/chat');
  const cookie = stream.headers.get('set-cookie')!.split(';')[0];
  assert.match(stream.headers.get('content-type')!, /event-stream/);
  const first = await stream.body!.getReader().read();
  assert.match(new TextDecoder().decode(first.value), /first/);
  assert.equal((await post('/chat', cookie)).status, 409);
  assert.equal((await (await post('/stop')).json()).status, 'idle');
  assert.equal((await (await post('/stop', cookie)).json()).status, 'aborting');
  assert.equal(stopped, true);
});
