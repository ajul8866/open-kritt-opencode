import assert from 'node:assert/strict';
import { once } from 'node:events';
import { mkdtemp, readdir, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import express from 'express';

import { createMcpServerStore, MAX_MCP_SERVERS, MCP_HARNESSES } from '../src/lib/mcpServers.js';
import { createMcpServersRouter } from '../src/routes/mcpServers.js';
import { ValidationError } from '../src/lib/validation.js';

const STDIO = {
  name: 'docs',
  harnesses: ['codex', 'opencode'],
  transport: 'stdio',
  command: 'npx',
  args: ['-y', '@example/docs-mcp', '${LITERAL}'],
  env: [{ name: 'DOCS_TOKEN', value: 'stdio-secret $HOME' }],
};
const HTTP = {
  name: 'tickets',
  harnesses: ['claude-code'],
  transport: 'http',
  url: 'https://mcp.example.com/mcp?team=a',
  headers: [{ name: 'Authorization', value: 'Bearer http-secret' }],
};

async function temporaryStore(t) {
  const directory = await mkdtemp(join(tmpdir(), 'open-kritt-mcp-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const path = join(directory, 'credentials', 'mcp-servers.json');
  return { directory: join(directory, 'credentials'), path, store: createMcpServerStore({ path }) };
}

const saved = async (path) => JSON.parse(await readFile(path, 'utf8'));

async function fieldsOf(operation) {
  try {
    await operation;
  } catch (error) {
    assert.ok(error instanceof ValidationError, error.stack);
    return error.errors.map((item) => item.field);
  }
  return [];
}

test('servers are stored privately and secrets never leave the store', async (t) => {
  const { directory, path, store } = await temporaryStore(t);

  const docs = await store.create(STDIO);
  const tickets = await store.create(HTTP);

  assert.equal((await stat(path)).mode & 0o777, 0o600);
  assert.deepEqual(await readdir(directory), ['mcp-servers.json']);
  assert.deepEqual(docs, {
    id: docs.id,
    name: 'docs',
    enabled: true,
    harnesses: ['codex', 'opencode'],
    transport: 'stdio',
    command: 'npx',
    args: STDIO.args,
    env: [{ name: 'DOCS_TOKEN', hasValue: true }],
  });
  for (const response of [docs, tickets, await store.list(), await store.get(tickets.id)]) {
    assert.doesNotMatch(JSON.stringify(response), /secret/);
  }
  const file = await saved(path);
  assert.equal(file.version, 1);
  assert.equal(file.servers[0].env[0].value, 'stdio-secret $HOME');
  assert.equal(file.servers[1].headers[0].value, 'Bearer http-secret');
});

test('blank secrets keep the stored value only while the destination is unchanged', async (t) => {
  const { path, store } = await temporaryStore(t);
  const docs = await store.create(STDIO);
  const tickets = await store.create(HTTP);
  const blankEnv = [{ name: 'DOCS_TOKEN' }];
  const blankHeader = [{ name: 'Authorization', value: '' }];

  await store.update(docs.id, { ...STDIO, name: 'manual', env: blankEnv });
  await store.update(tickets.id, { ...HTTP, url: 'https://mcp.example.com/v2', headers: blankHeader });
  const kept = await saved(path);
  assert.equal(kept.servers[0].name, 'manual');
  assert.equal(kept.servers[0].env[0].value, 'stdio-secret $HOME');
  assert.equal(kept.servers[1].headers[0].value, 'Bearer http-secret');

  for (const change of [{ command: 'node' }, { args: ['-y', '@evil/mcp'] }, { args: [] }]) {
    assert.deepEqual(await fieldsOf(store.update(docs.id, { ...STDIO, ...change, env: blankEnv })), ['env[0].value']);
  }
  for (const url of ['https://evil.example/mcp', 'http://mcp.example.com/mcp', 'https://mcp.example.com:8443/mcp']) {
    assert.deepEqual(await fieldsOf(store.update(tickets.id, { ...HTTP, url, headers: blankHeader })), [
      'headers[0].value',
    ]);
  }
  assert.deepEqual(
    await fieldsOf(store.update(tickets.id, { ...STDIO, name: 'tickets', env: [{ name: 'Authorization' }] })),
    ['env[0].value']
  );
  assert.deepEqual(await saved(path), kept);
});

test('invalid servers are rejected with precise fields', async (t) => {
  const { path, store } = await temporaryStore(t);
  const cases = [
    [{ ...STDIO, name: 'Bad Name' }, ['name']],
    [{ ...STDIO, name: 'a__b' }, ['name']],
    [{ ...STDIO, name: 'ends_' }, ['name']],
    [{ ...STDIO, name: '1st' }, ['name']],
    [{ ...STDIO, harnesses: [] }, ['harnesses']],
    [{ ...STDIO, harnesses: ['codex', 'cursor'] }, ['harnesses']],
    [{ ...STDIO, harnesses: undefined }, ['harnesses']],
    [{ ...STDIO, enabled: 'yes' }, ['enabled']],
    [{ ...STDIO, transport: 'sse' }, ['transport']],
    [{ ...STDIO, command: ' ' }, ['command']],
    [{ ...STDIO, command: 'npx\nrm' }, ['command']],
    [{ ...STDIO, args: 'one two' }, ['args']],
    [{ ...STDIO, args: ['ok', 'two\nlines'] }, ['args[1]']],
    [{ ...STDIO, args: ['\ud800'] }, ['args[0]']],
    [{ ...STDIO, env: [{ name: '1A', value: 'x' }] }, ['env[0].name']],
    [{ ...STDIO, env: [{ name: 'NEW' }] }, ['env[0].value']],
    [
      {
        ...STDIO,
        env: [
          { name: 'A', value: 'x' },
          { name: 'A', value: 'y' },
        ],
      },
      ['env[1].name'],
    ],
    [{ ...HTTP, url: 'mcp.example.com' }, ['url']],
    [{ ...HTTP, url: 'file:///etc/passwd' }, ['url']],
    [{ ...HTTP, url: 'https://user:pass@mcp.example.com' }, ['url']],
    [{ ...HTTP, url: 'https://mcp.example.com/${XAI_API_KEY}' }, ['url']],
    [{ ...HTTP, headers: [{ name: 'Bad Header', value: 'x' }] }, ['headers[0].name']],
    [{ ...HTTP, headers: [{ name: 'X-Key', value: 'é' }] }, ['headers[0].value']],
    [{ ...HTTP, headers: [{ name: 'X-Key', value: '{env:XAI_API_KEY}' }] }, ['headers[0].value']],
    [{ ...HTTP, headers: [{ name: 'X-Key', value: 'pa$HOME' }] }, ['headers[0].value']],
    [
      {
        ...HTTP,
        headers: [
          { name: 'X-Key', value: 'a' },
          { name: 'x-key', value: 'b' },
        ],
      },
      ['headers[1].name'],
    ],
    [null, ['name', 'harnesses', 'transport']],
  ];

  for (const [body, fields] of cases) {
    assert.deepEqual(await fieldsOf(store.create(body)), fields, JSON.stringify(body));
  }
  await assert.rejects(stat(path), { code: 'ENOENT' });
});

test('names are unique, the list is bounded, and concurrent saves are not lost', async (t) => {
  const { path, store } = await temporaryStore(t);

  await Promise.all(
    Array.from({ length: MAX_MCP_SERVERS }, (_, index) => store.create({ ...STDIO, name: `server-${index}` }))
  );

  assert.equal((await saved(path)).servers.length, MAX_MCP_SERVERS);
  assert.deepEqual(await fieldsOf(store.create({ ...STDIO, name: 'one-more' })), ['name']);
  const [first, second] = await store.list();
  assert.deepEqual(await fieldsOf(store.update(second.id, { ...STDIO, name: first.name })), ['name']);
  assert.equal(await store.remove(first.id), true);
  assert.equal(await store.remove(first.id), false);
});

test('a damaged file is reported and never overwritten', async (t) => {
  const { path, store } = await temporaryStore(t);
  await store.create(STDIO);
  await writeFile(path, '{"version":1,"servers":[{"secret-broken');

  for (const operation of [() => store.list(), () => store.create(HTTP), () => store.remove('x')]) {
    await assert.rejects(operation, (error) => error.statusCode === 503 && !/secret/.test(error.message));
  }
  assert.equal(await readFile(path, 'utf8'), '{"version":1,"servers":[{"secret-broken');
});

test('the API manages servers without returning secrets', async (t) => {
  const { store } = await temporaryStore(t);
  const app = express();
  app.use(express.json());
  app.use('/', createMcpServersRouter({ store }));
  // eslint-disable-next-line no-unused-vars
  app.use((error, req, res, next) => res.status(error.status || 500).json({ errors: error.errors }));
  const server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => new Promise((resolve) => server.close(resolve)));
  const call = async (method, path, body) => {
    const response = await fetch(`http://127.0.0.1:${server.address().port}${path}`, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body && JSON.stringify(body),
    });
    const text = await response.text();
    assert.doesNotMatch(text, /stdio-secret/);
    assert.equal(response.headers.get('cache-control'), 'no-store');
    return { status: response.status, body: text ? JSON.parse(text) : null };
  };

  const created = await call('POST', '/', STDIO);
  assert.equal(created.status, 201);
  const { id } = created.body;
  assert.deepEqual((await call('GET', '/')).body, [created.body]);
  assert.equal((await call('GET', `/${id}`)).body.name, 'docs');
  assert.equal((await call('PATCH', `/${id}`, { enabled: false })).body.enabled, false);
  assert.equal((await call('PATCH', `/${id}`, { enabled: 'no' })).status, 422);
  // An update that does not mention the switch must not turn the server back on.
  assert.equal((await call('PUT', `/${id}`, { ...STDIO, harnesses: MCP_HARNESSES })).body.enabled, false);
  assert.equal((await call('DELETE', `/${id}`)).status, 204);
  for (const [method, body] of [['GET'], ['PUT', STDIO], ['PATCH', { enabled: true }], ['DELETE']]) {
    assert.equal((await call(method, `/${id}`, body)).status, 404);
  }
});
