// Keep tests away from the stack they run beside. In the backend container, the
// inherited environment names the real .env, credential store, logins, and database,
// and a test that forgets to pass its own path would overwrite them.
//
// `npm test` loads this before every test file. It lives outside test/ because
// `node --test` runs every file in that folder.
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const INHERITED = /^(OPEN_KRITT_|ENGINE_|EXECUTOR_VIEW_)|(_API_KEY|_TOKEN|_LOGIN_CONFIGURED)$/;
for (const key of Object.keys(process.env)) {
  if (INHERITED.test(key)) delete process.env[key];
}

const root = mkdtempSync(join(tmpdir(), 'open-kritt-test-'));
process.on('exit', () => rmSync(root, { recursive: true, force: true }));

Object.assign(process.env, {
  // Nothing listens on port 1. Prisma would read an unset URL from a local .env.
  DATABASE_URL: 'postgresql://test:test@127.0.0.1:1/test',
  EXECUTOR_VIEW_URL: 'http://127.0.0.1:1',
  EXECUTOR_VIEW_INTERNAL_TOKEN_FILE: join(root, 'internal-token'),
  LOCAL_REPOS_PATH: join(root, 'local-repos'),
  OPEN_KRITT_ENV_FILE_PATH: join(root, 'project.env'),
  OPEN_KRITT_PROVIDER_CREDENTIALS_PATH: join(root, 'credentials', 'providers.json'),
  OPEN_KRITT_ENGINE_RUNTIME_CONFIG_PATH: join(root, 'engine-runtime.env'),
  OPEN_KRITT_CODEX_HOME_DIR: join(root, 'codex'),
  OPEN_KRITT_CODEX_ACCOUNTS_DIR: join(root, 'codex-accounts'),
  OPEN_KRITT_CLAUDE_HOME: join(root, 'claude'),
  OPEN_KRITT_CLAUDE_ACCOUNTS_DIR: join(root, 'claude-accounts'),
  OPEN_KRITT_GROK_HOME_DIR: join(root, 'grok'),
  OPEN_KRITT_GROK_ACCOUNTS_DIR: join(root, 'grok-accounts'),
});
