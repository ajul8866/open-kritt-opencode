import assert from 'node:assert/strict';
import { tmpdir } from 'node:os';
import { test } from 'node:test';
import '../testing/isolateEnvironment.js';

const { PROJECT_ENV_FILE_PATH } = await import('../src/lib/environmentFile.js');
const { PROVIDER_CREDENTIALS_PATH } = await import('../src/lib/providerCredentials.js');
const { ENGINE_RUNTIME_CONFIG_PATH } = await import('../src/lib/runtimeSettings.js');

test('default paths of the tests never name the data of a running stack', () => {
  for (const path of [PROJECT_ENV_FILE_PATH, PROVIDER_CREDENTIALS_PATH, ENGINE_RUNTIME_CONFIG_PATH]) {
    assert.ok(path.startsWith(tmpdir()), path);
  }
  assert.equal(new URL(process.env.DATABASE_URL).port, '1');
});

test('npm test isolates every test file, not only this one', () => {
  if (process.env.npm_lifecycle_event !== 'test') return;
  assert.ok(process.execArgv.some((argument) => argument.includes('isolateEnvironment.js')));
});
