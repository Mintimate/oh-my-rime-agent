import { DatabaseSync } from 'node:sqlite';
import { mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import type { AgentInputItem, Session } from '@openai/agents';

// Keep complete turns together, so trimming cannot strand a tool call without its result.
export function openSessions(file: string) {
  if (file !== ':memory:') mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
  const db = new DatabaseSync(file);
  db.exec(`
    PRAGMA journal_mode=WAL;
    PRAGMA busy_timeout=3000;
    CREATE TABLE IF NOT EXISTS turns (
      id INTEGER PRIMARY KEY, conversation TEXT NOT NULL, items TEXT NOT NULL, created INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS conversation_turns ON turns(conversation,id);
    CREATE INDEX IF NOT EXISTS turns_age ON turns(created);
  `);
  const expire = db.prepare('DELETE FROM turns WHERE created < unixepoch() - 7 * 86400');
  const history = db.prepare('SELECT items FROM turns WHERE conversation=? ORDER BY id');
  const last = db.prepare('SELECT id, items FROM turns WHERE conversation=? ORDER BY id DESC LIMIT 1');
  const remove = db.prepare('DELETE FROM turns WHERE id=?');
  const replace = db.prepare('UPDATE turns SET items=? WHERE id=?');
  const insert = db.prepare('INSERT INTO turns(conversation,items,created) VALUES(?,?,unixepoch())');
  const clear = db.prepare('DELETE FROM turns WHERE conversation=?');
  const trim = db.prepare(`DELETE FROM turns WHERE conversation=? AND id NOT IN
    (SELECT id FROM turns WHERE conversation=? ORDER BY id DESC LIMIT 10)`);
  const cleanup = () => expire.run();
  cleanup();
  const timer = setInterval(cleanup, 3600000);
  timer.unref();

  function openaiSession(id: string): Session {
    return {
      async getSessionId() { return id; },
      async getItems(limit) {
        const items: AgentInputItem[] = history.all(id).flatMap(row => JSON.parse(String(row.items)));
        if (limit === undefined) return items;
        return limit > 0 ? items.slice(-limit) : [];
      },
      async addItems(items) {
        if (!items.length) return;
        // Don't retain image payloads or resend them with every subsequent question.
        const json = JSON.stringify(items, (_, value) =>
          value?.type === 'input_image' ? { type: 'input_text', text: '[先前上传的截图]' } : value);
        db.exec('BEGIN');
        try {
          insert.run(id, json);
          trim.run(id, id);
          db.exec('COMMIT');
        } catch (err) {
          db.exec('ROLLBACK');
          throw err;
        }
      },
      async popItem() {
        const row = last.get(id);
        if (!row) return undefined;
        const items: AgentInputItem[] = JSON.parse(String(row.items));
        const item = items.pop();
        if (items.length) replace.run(JSON.stringify(items), row.id);
        else remove.run(row.id);
        return item;
      },
      async clearSession() { clear.run(id); },
    };
  }
  return { openaiSession, close() { clearInterval(timer); db.close(); } };
}
