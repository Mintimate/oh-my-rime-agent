import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import { randomUUID } from 'node:crypto';
import { createReadStream, statSync } from 'node:fs';
import { extname, join, resolve, sep } from 'node:path';
import { pipeline } from 'node:stream/promises';
import { onRequest as chat } from '../agents/chat/index';
import { onRequest as stop } from '../agents/stop/index';
import { difySandbox } from './sandbox';
import { openSessions } from './sessions';

type Env = Record<string, string | undefined>;
const types: Record<string, string> = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.woff2': 'font/woff2',
  '.png': 'image/png', '.ico': 'image/x-icon', '.webp': 'image/webp',
};
const MAX_BODY = 20 * 1024 * 1024;
const validId = /^[a-zA-Z0-9_.-]{6,100}$/;

class HttpError extends Error {
  constructor(readonly status: number, message: string) { super(message); }
}

async function readJSON(req: IncomingMessage) {
  if (!/^application\/json(?:;|$)/i.test(req.headers['content-type'] ?? '')) {
    throw new HttpError(415, 'Expected application/json');
  }
  const chunks: Buffer[] = [];
  let size = 0;
  if (Number(req.headers['content-length']) > MAX_BODY) throw new HttpError(413, 'Payload too large');
  for await (const part of req.iterator({ destroyOnReturn: false })) {
    size += part.length;
    if (size > MAX_BODY) throw new HttpError(413, 'Payload too large');
    chunks.push(part);
  }
  try {
    const body = JSON.parse(Buffer.concat(chunks).toString());
    if (body && typeof body === 'object' && !Array.isArray(body)) return body;
  } catch { /* report invalid JSON below */ }
  throw new HttpError(400, 'Invalid JSON body');
}

function send(res: ServerResponse, status: number, data: object) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(data));
}

async function serveSite(req: IncomingMessage, res: ServerResponse, root: string, path: string) {
  const file = resolve(root, '.' + (path === '/' ? '/index.html' : path));
  const mime = types[extname(file)];
  if (!mime || !file.startsWith(root + sep) || !statSync(file, { throwIfNoEntry: false })?.isFile()) {
    throw new HttpError(404, 'Not found');
  }
  res.setHeader('Content-Type', mime);
  res.setHeader('Cache-Control', path.startsWith('/assets/') ? 'public, max-age=31536000, immutable' : 'no-cache');
  if (req.method === 'HEAD') return void res.end();
  await pipeline(createReadStream(file), res);
}

// A browser session is scoped to an HttpOnly cookie. Header-only clients should
// retain cookies for history and /stop, or send the server-side service token.
function namespace(req: IncomingMessage, res: ServerResponse, env: Env) {
  if (env.AGENT_SERVICE_TOKEN && req.headers.authorization === 'Bearer ' + env.AGENT_SERVICE_TOKEN) {
    return 'service';
  }
  const cookie = req.headers.cookie?.match(/(?:^|;\s*)omr_sid=([0-9a-f-]{36})(?:;|$)/)?.[1];
  if (cookie) return cookie;
  const id = randomUUID();
  const secure = req.headers['x-forwarded-proto'] === 'https' ? '; Secure' : '';
  res.setHeader('Set-Cookie', 'omr_sid=' + id + '; HttpOnly; Path=/; SameSite=Strict; Max-Age=604800' + secure);
  return id;
}

export function createAgentServer(env: Env, handleChat = chat) {
  const root = resolve(env.STATIC_DIR ?? 'dist');
  const sessions = openSessions(env.SESSION_DB ?? join('data', 'agent.sqlite'));
  const active = new Map<string, AbortController>();
  const server = createServer(async (req, res) => {
    res.setHeader('X-Content-Type-Options', 'nosniff');
    try {
      const path = new URL(req.url ?? '/', 'http://localhost').pathname;
      if (req.method === 'GET' && path === '/health') {
        return send(res, 200, { status: 'ok', version: env.APP_VERSION ?? 'dev' });
      }
      if (req.method === 'GET' || req.method === 'HEAD') return await serveSite(req, res, root, path);
      if (req.method !== 'POST' || !['/chat', '/stop'].includes(path)) throw new HttpError(404, 'Not found');
      const body = await readJSON(req);
      const id = path === '/chat' ? req.headers['makers-conversation-id'] : body.conversation_id;
      if (typeof id !== 'string' || !validId.test(id)) throw new HttpError(400, 'Invalid conversation id');
      const sessionId = namespace(req, res, env) + ':' + id;

      if (path === '/stop') {
        const response = await stop({ request: { body }, utils: {
          abortActiveRun() {
            const controller = active.get(sessionId);
            controller?.abort();
            return { aborted: Boolean(controller) };
          },
        } });
        return send(res, response.status, await response.json() as object);
      }
      if (active.has(sessionId)) throw new HttpError(409, 'Conversation is already running');
      if (active.size >= 8) throw new HttpError(429, 'Busy, please retry later');

      const controller = new AbortController();
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(180_000)]);
      active.set(sessionId, controller);
      res.once('close', () => controller.abort());
      try {
        const response = await handleChat({
          env, request: { body, signal }, conversation_id: id,
          store: { openaiSession: () => sessions.openaiSession(sessionId) },
          sandbox: difySandbox(env, signal),
        });
        res.writeHead(response.status, Object.fromEntries(response.headers));
        res.flushHeaders();
        if (response.body) await pipeline(response.body, res, { signal });
        else res.end();
      } finally {
        active.delete(sessionId);
      }
    } catch (error) {
      if (res.destroyed || res.writableEnded) return;
      if (res.headersSent) return res.end();
      if (error instanceof HttpError) {
        if (error.status === 413) res.setHeader('Connection', 'close');
        send(res, error.status, { error: error.message });
      } else {
        send(res, 500, { error: 'Agent request failed' });
      }
    }
  });
  server.on('close', () => sessions.close());
  return server;
}
