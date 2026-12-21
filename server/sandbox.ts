type Options = { language?: string; timeout?: number };
type Environment = Record<string, string | undefined>;

// Only server-owned probes use this adapter. Never expose the code execution endpoint.
export function difySandbox(env: Environment, parent?: AbortSignal, request: typeof fetch = fetch) {
  const base = env.SANDBOX_BASE_URL?.trim();
  const key = env.SANDBOX_API_KEY?.trim();
  if (!base || !key) return undefined;
  const url = new URL('/v1/sandbox/run', base);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) {
    throw new Error('Invalid SANDBOX_BASE_URL');
  }

  return {
    async runCode(code: string, { language = 'python', timeout = 5 }: Options = {}) {
      if (!['python', 'python3'].includes(language)) throw new Error('Unsupported probe language');
      const body = JSON.stringify({ language: 'python3', code, preload: '', enable_network: false });
      // The isolated gateway accepts up to 1 MiB. Larger uploads still get static checks.
      if (Buffer.byteLength(body) > 1024 * 1024) throw new Error('Sandbox request too large');
      const deadline = AbortSignal.timeout(Math.min(5000, Math.max(1, timeout * 1000)) + 1200);
      const signal = parent ? AbortSignal.any([parent, deadline]) : deadline;
      signal.throwIfAborted();
      const response = await request(url, {
        method: 'POST', signal, redirect: 'error',
        headers: { 'Content-Type': 'application/json', 'X-Api-Key': key },
        body,
      });
      if (!response.ok) {
        await response.body?.cancel();
        throw new Error(`Sandbox HTTP ${response.status}`);
      }
      const reply = await response.json() as {
        code?: number; data?: { error?: unknown; stdout?: unknown } | null;
      };
      // Dify may return HTTP 200 and code 0 even if the worker timed out.
      if (reply?.code !== 0 || !reply.data || reply.data.error ||
          typeof reply.data.stdout !== 'string' || !reply.data.stdout.trim()) {
        return { error: 'Sandbox execution failed' };
      }
      try {
        const results: unknown = JSON.parse(reply.data.stdout);
        if (results && typeof results === 'object' && !Array.isArray(results)) return { results };
      } catch { /* Invalid output must not count as a successful diagnostic. */ }
      return { error: 'Invalid sandbox output' };
    },
  };
}
