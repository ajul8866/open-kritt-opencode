import assert from 'node:assert/strict';
import fs from 'node:fs';
import { test } from 'node:test';

const source = fs.readFileSync(new URL('../prisma/seed.js', import.meta.url), 'utf8');

test('demo seed is additive and contains no destructive table wipes', () => {
  assert.doesNotMatch(source, /\.deleteMany\s*\(/);
  assert.doesNotMatch(source, /\bTRUNCATE\b|\bDROP\s+TABLE\b/i);
  assert.match(source, /existing data is preserved/i);
  assert.match(source, /findFirst/);
});

test('demo scans can never be claimed by a running engine', () => {
  const statuses = [...source.matchAll(/^ {4}status: '([^']+)'/gm)].map((match) => match[1]);

  assert.ok(statuses.length > 0);
  // The engine claims waiting and active scans, and completed scans whose
  // findings still need deduplication, ranking, or their post-script result.
  for (const status of statuses) assert.ok(['completed', 'paused', 'stopped', 'failed'].includes(status), status);
  assert.match(source, /dedupeIsCanonical: true/);
  assert.match(source, /bountyRank:/);
  assert.match(source, /vulnerabilityEnrichment\.create\(/);
});
