import { setTracingDisabled } from '@openai/agents';
import { getAgentEnv } from '../agents/_model';
import { createAgentServer } from './http';
import { difySandbox } from './sandbox';

setTracingDisabled(true);
getAgentEnv(process.env);
if (!process.env.AI_GATEWAY_MODEL || !process.env.CNB_KNOWLEDGE_BASE_TOKEN) {
  throw new Error('AI_GATEWAY_MODEL and CNB_KNOWLEDGE_BASE_TOKEN are required');
}
if (!difySandbox(process.env)) throw new Error('SANDBOX_BASE_URL and SANDBOX_API_KEY are required');

const port = Number(process.env.PORT || 9001);
const server = createAgentServer(process.env);
server.listen(port, process.env.HOST ?? '127.0.0.1', () => console.log('Agent online on port', port));
for (const signal of ['SIGTERM', 'SIGINT']) {
  process.once(signal, () => {
    server.close();
    setTimeout(() => server.closeAllConnections(), 8_000).unref();
  });
}
