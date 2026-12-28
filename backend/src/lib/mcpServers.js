import { randomUUID } from 'node:crypto';
import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';

import { HARNESSES } from './constants.js';
import { PROVIDER_CREDENTIALS_PATH } from './providerCredentials.js';
import { ValidationError } from './validation.js';

// MCP servers can hold secrets, so they live beside the provider credentials and
// never in PostgreSQL. The engine reads this file when it prepares a job and
// applies the same rules again: engine/open_kritt_engine/mcp_servers.py.
export const MCP_SERVERS_PATH = join(dirname(PROVIDER_CREDENTIALS_PATH), 'mcp-servers.json');
export const MCP_HARNESSES = HARNESSES.filter((harness) => harness !== 'cursor');
export const MCP_TRANSPORTS = ['stdio', 'http'];
export const MAX_MCP_SERVERS = 50;

const MAX_FILE_BYTES = 4 * 1024 * 1024;
const MAX_LIST_ENTRIES = 100;
const MAX_VALUE_LENGTH = 16 * 1024;
const NAME_RE = /^(?!.*__)[a-z](?:[a-z0-9_-]{0,38}[a-z0-9])?$/;
const ENV_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;
const HEADER_NAME_RE = /^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}$/;
// Control characters and lone surrogates cannot be written safely to every
// harness configuration format.
const UNSAFE_TEXT_RE = /[\p{Cc}\p{Cs}]/u;
// The harness CLIs would replace these with environment variables or files.
const VARIABLE_REFERENCE_RE = /\$[A-Za-z_{]|\{env:|\{file:/;
const VARIABLE_REFERENCE_MESSAGE =
  'must not contain a variable reference such as ${NAME}, $NAME, {env:…}, or {file:…}.';

let writeQueue = Promise.resolve();

function queued(operation) {
  const pending = writeQueue.then(operation);
  writeQueue = pending.catch(() => {});
  return pending;
}

async function readStore(path) {
  try {
    const store = JSON.parse(await readFile(path, 'utf8'));
    if (store?.version !== 1 || !Array.isArray(store.servers) || store.servers.some((server) => !server?.id)) {
      throw new Error('Unexpected MCP server file.');
    }
    return store.servers;
  } catch (error) {
    if (error?.code === 'ENOENT') return [];
    // Never treat a damaged file as empty: the next save would erase it.
    throw Object.assign(
      new Error('MCP server settings could not be read. Restore or remove mcp-servers.json in the credentials folder.'),
      { statusCode: 503 }
    );
  }
}

async function writeStore(path, servers) {
  const content = `${JSON.stringify({ version: 1, servers }, null, 2)}\n`;
  if (Buffer.byteLength(content) > MAX_FILE_BYTES) {
    throw new ValidationError([{ field: 'name', message: 'All MCP servers together must stay under 4 MB.' }]);
  }
  await mkdir(dirname(path), { recursive: true, mode: 0o700 });
  const temporaryPath = join(dirname(path), `.mcp-servers.${process.pid}.${randomUUID()}.tmp`);
  try {
    await writeFile(temporaryPath, content, { encoding: 'utf8', mode: 0o600 });
    await rename(temporaryPath, path);
  } catch (error) {
    await rm(temporaryPath, { force: true }).catch(() => {});
    throw error;
  }
}

// Secret values are write-only: responses name them but never contain them.
export function publicMcpServer(server) {
  const names = (entries) => (entries || []).map(({ name }) => ({ name, hasValue: true }));
  return {
    id: server.id,
    name: server.name,
    enabled: server.enabled === true,
    harnesses: server.harnesses,
    transport: server.transport,
    ...(server.transport === 'http'
      ? { url: server.url, headers: names(server.headers) }
      : { command: server.command, args: server.args, env: names(server.env) }),
  };
}

function textProblem(value, label) {
  if (typeof value !== 'string' || !value.trim()) return `Enter ${label}.`;
  if (value.length > MAX_VALUE_LENGTH) return `Must be under ${MAX_VALUE_LENGTH / 1024} KB.`;
  if (UNSAFE_TEXT_RE.test(value)) return 'Must be a single line without control characters.';
  return null;
}

function normalizedUrl(value, push) {
  const raw = typeof value === 'string' ? value.trim() : '';
  const problem = textProblem(raw, 'the server URL');
  if (problem) {
    push('url', problem);
    return null;
  }
  let url;
  try {
    url = new URL(raw);
  } catch {
    push('url', 'Enter a complete URL such as https://mcp.example.com/mcp.');
    return null;
  }
  if (!['http:', 'https:'].includes(url.protocol)) push('url', 'Only http:// and https:// URLs are supported.');
  else if (url.username || url.password) push('url', 'Put credentials in a header instead of the URL.');
  else if (VARIABLE_REFERENCE_RE.test(raw) || VARIABLE_REFERENCE_RE.test(url.href)) {
    push('url', `The URL ${VARIABLE_REFERENCE_MESSAGE}`);
  }
  return url;
}

// Merge submitted name/value pairs with stored secrets. A blank value keeps the
// stored one, but only while it would still go to the same place.
function secretEntries(rawEntries, field, { nameRe, nameMessage, stored, keepStored, movedMessage, check }, push) {
  if (rawEntries === undefined || rawEntries === null) return [];
  if (!Array.isArray(rawEntries) || rawEntries.length > MAX_LIST_ENTRIES) {
    push(field, `Must be a list with at most ${MAX_LIST_ENTRIES} entries.`);
    return [];
  }
  const storedValues = new Map((stored || []).map((entry) => [entry.name, entry.value]));
  const seen = new Set();
  const entries = [];
  rawEntries.forEach((entry, index) => {
    const name = typeof entry?.name === 'string' ? entry.name.trim() : '';
    if (!nameRe.test(name)) {
      push(`${field}[${index}].name`, nameMessage);
      return;
    }
    const identity = field === 'headers' ? name.toLowerCase() : name;
    if (seen.has(identity)) {
      push(`${field}[${index}].name`, `"${name}" is listed more than once.`);
      return;
    }
    seen.add(identity);
    let value = entry.value;
    if (value === undefined || value === null || value === '') {
      if (storedValues.has(name) && !keepStored) {
        push(`${field}[${index}].value`, movedMessage);
        return;
      }
      value = storedValues.get(name);
    }
    const problem = textProblem(value, `a value for "${name}"`) || check?.(value);
    if (problem) push(`${field}[${index}].value`, problem);
    else entries.push({ name, value });
  });
  return entries;
}

export function validateMcpServer(body, { existing = null, others = [] } = {}) {
  const errors = [];
  const push = (field, message) => errors.push({ field, message });

  const name = typeof body?.name === 'string' ? body.name.trim() : '';
  if (!NAME_RE.test(name)) {
    push(
      'name',
      'Use 1–40 lowercase letters, digits, "-", or "_". Start with a letter, end with a letter or digit, and do not use "__".'
    );
  } else if (others.some((server) => server.name === name)) {
    push('name', 'Another MCP server already uses this name.');
  }

  const enabled = body?.enabled ?? existing?.enabled ?? true;
  if (typeof enabled !== 'boolean') push('enabled', 'Enabled must be true or false.');

  const harnesses = Array.isArray(body?.harnesses) ? MCP_HARNESSES.filter((id) => body.harnesses.includes(id)) : [];
  if (!harnesses.length || harnesses.length !== new Set(body.harnesses).size) {
    push('harnesses', `Choose one or more of: ${MCP_HARNESSES.join(', ')}.`);
  }

  const transport = body?.transport;
  const server = { id: existing?.id || randomUUID(), name, enabled, harnesses, transport };
  const sameTransport = existing?.transport === transport;

  if (transport === 'stdio') {
    const command = typeof body.command === 'string' ? body.command.trim() : '';
    const problem = textProblem(command, 'a command');
    if (problem) push('command', problem);
    const args = body.args ?? [];
    if (!Array.isArray(args) || args.length > MAX_LIST_ENTRIES) {
      push('args', `Arguments must be a list with at most ${MAX_LIST_ENTRIES} entries.`);
    } else {
      args.forEach((arg, index) => {
        if (typeof arg !== 'string' || arg.length > MAX_VALUE_LENGTH || UNSAFE_TEXT_RE.test(arg)) {
          push(`args[${index}]`, 'Each argument must be a single line of text under 16 KB.');
        }
      });
    }
    const env = secretEntries(
      body.env,
      'env',
      {
        nameRe: ENV_NAME_RE,
        nameMessage: 'Use letters, digits, and "_", and do not start with a digit.',
        stored: sameTransport ? existing.env : [],
        keepStored:
          sameTransport && existing.command === command && JSON.stringify(existing.args) === JSON.stringify(args),
        movedMessage: 'Enter this value again because the command or its arguments changed.',
      },
      push
    );
    Object.assign(server, { command, args, env });
  } else if (transport === 'http') {
    const url = normalizedUrl(body.url, push);
    const headers = secretEntries(
      body.headers,
      'headers',
      {
        nameRe: HEADER_NAME_RE,
        nameMessage: 'Enter a valid HTTP header name such as Authorization.',
        stored: sameTransport ? existing.headers : [],
        keepStored: sameTransport && url !== null && new URL(existing.url).origin === url.origin,
        movedMessage: 'Enter this value again because the server address changed.',
        check: (value) => {
          if (!/^[\x20-\x7e]*$/.test(value)) return 'Header values may contain only ASCII characters.';
          return VARIABLE_REFERENCE_RE.test(value) ? `The value ${VARIABLE_REFERENCE_MESSAGE}` : null;
        },
      },
      push
    );
    Object.assign(server, { url: url?.href, headers });
  } else {
    push('transport', `Transport must be one of: ${MCP_TRANSPORTS.join(', ')}.`);
  }

  if (errors.length) throw new ValidationError(errors);
  return server;
}

export function createMcpServerStore({ path = MCP_SERVERS_PATH } = {}) {
  return {
    async list() {
      return (await readStore(path)).map(publicMcpServer);
    },

    async get(id) {
      const server = (await readStore(path)).find((candidate) => candidate.id === id);
      return server ? publicMcpServer(server) : null;
    },

    create(body) {
      return queued(async () => {
        const servers = await readStore(path);
        if (servers.length >= MAX_MCP_SERVERS) {
          throw new ValidationError([
            { field: 'name', message: `At most ${MAX_MCP_SERVERS} MCP servers are allowed.` },
          ]);
        }
        const server = validateMcpServer(body, { others: servers });
        await writeStore(path, [...servers, server]);
        return publicMcpServer(server);
      });
    },

    update(id, body) {
      return queued(async () => {
        const servers = await readStore(path);
        const existing = servers.find((candidate) => candidate.id === id);
        if (!existing) return null;
        const server = validateMcpServer(body, { existing, others: servers.filter((other) => other !== existing) });
        await writeStore(
          path,
          servers.map((candidate) => (candidate === existing ? server : candidate))
        );
        return publicMcpServer(server);
      });
    },

    setEnabled(id, enabled) {
      return queued(async () => {
        if (typeof enabled !== 'boolean') {
          throw new ValidationError([{ field: 'enabled', message: 'Enabled must be true or false.' }]);
        }
        const servers = await readStore(path);
        const existing = servers.find((candidate) => candidate.id === id);
        if (!existing) return null;
        const server = { ...existing, enabled };
        await writeStore(
          path,
          servers.map((candidate) => (candidate === existing ? server : candidate))
        );
        return publicMcpServer(server);
      });
    },

    remove(id) {
      return queued(async () => {
        const servers = await readStore(path);
        const remaining = servers.filter((candidate) => candidate.id !== id);
        if (remaining.length === servers.length) return false;
        await writeStore(path, remaining);
        return true;
      });
    },
  };
}
