import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

import { MODEL_PROVIDER_HARNESSES, THINKING_EFFORTS } from '../src/lib/constants.js';

const here = path.dirname(fileURLToPath(import.meta.url));
const migrationDir = path.resolve(here, '../../database/init');

test('database init migrations do not drop columns or tables', () => {
  for (const filename of fs.readdirSync(migrationDir).filter((name) => name.endsWith('.sql'))) {
    const sql = fs.readFileSync(path.join(migrationDir, filename), 'utf8');
    assert.doesNotMatch(sql, /\bDROP\s+(?:COLUMN|TABLE)\b/i, `${filename} must remain forward-only`);
  }
});

test('one migration owns the generation provider, harness, and effort checks', () => {
  // Every file runs again on each backend start. An older file that re-adds a
  // narrower check fails as soon as a row uses a newer provider or harness.
  const owners = fs
    .readdirSync(migrationDir)
    .filter((name) => name.endsWith('.sql'))
    .filter((name) =>
      /ADD\s+CONSTRAINT\s+generations_\w*check/i.test(fs.readFileSync(path.join(migrationDir, name), 'utf8'))
    );

  assert.deepEqual(owners, ['034_opencode_harness.sql']);
});

test('generation storage permits exactly the supported provider and harness pairs', () => {
  const sql = fs.readFileSync(path.join(migrationDir, '034_opencode_harness.sql'), 'utf8');
  const quoted = (list) => [...list.matchAll(/'([^']+)'/g)].map((match) => match[1]);
  const pairs = Object.fromEntries(
    [...sql.matchAll(/model_provider = '([^']+)' AND harness IN \(([^)]*)\)/g)].map((match) => [
      match[1],
      quoted(match[2]).sort(),
    ])
  );
  const expected = Object.fromEntries(
    Object.entries(MODEL_PROVIDER_HARNESSES).map(([provider, harnesses]) => [provider, [...harnesses].sort()])
  );

  assert.deepEqual(pairs, expected);
  const efforts = quoted(sql.match(/thinking_effort IN \(([^)]*)\)/)[1]);
  assert.deepEqual(efforts.sort(), [...THINKING_EFFORTS].sort());
});
