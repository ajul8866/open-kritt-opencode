import { HARNESS_LABELS } from './modelProviders.js';

export const MCP_HARNESSES = ['codex', 'claude-code', 'grok-build', 'opencode'];
export const MCP_TRANSPORT_LABELS = { stdio: 'Local command', http: 'Remote URL' };

const NAME_RE = /^(?!.*__)[a-z](?:[a-z0-9_-]{0,38}[a-z0-9])?$/;

export function mcpHarnessSummary(harnesses = []) {
  return harnesses.map((harness) => HARNESS_LABELS[harness] || harness).join(', ');
}

export function mcpServerDestination(server) {
  return server.transport === 'http' ? server.url : [server.command, ...(server.args || [])].join(' ');
}

export function newMcpServerForm() {
  return {
    name: '',
    enabled: true,
    harnesses: [...MCP_HARNESSES],
    transport: 'stdio',
    command: '',
    args: '',
    url: '',
    env: [],
    headers: [],
  };
}

// Saved values never reach the browser. `saved` marks a row whose value the
// backend already has, so its input can stay empty.
export function mcpServerForm(server) {
  const rows = (entries) => (entries || []).map(({ name }) => ({ name, value: '', saved: true }));
  return {
    ...newMcpServerForm(),
    name: server.name,
    enabled: server.enabled,
    harnesses: [...server.harnesses],
    transport: server.transport,
    command: server.command || '',
    args: (server.args || []).join('\n'),
    url: server.url || '',
    env: rows(server.env),
    headers: rows(server.headers),
  };
}

export function mcpServerArgs(text) {
  return text.split(/\r?\n/).filter((line) => line !== '');
}

function urlOrigin(value) {
  try {
    return new URL(value.trim()).origin;
  } catch {
    return null;
  }
}

// Mirrors the backend rule: a stored secret must never follow a server to
// another command or address, so it has to be entered again there.
export function mcpSecretsMustBeReentered(form, server) {
  if (!server || server.transport !== form.transport) return true;
  if (form.transport === 'http') return urlOrigin(form.url) !== urlOrigin(server.url);
  return (
    form.command.trim() !== server.command ||
    JSON.stringify(mcpServerArgs(form.args)) !== JSON.stringify(server.args || [])
  );
}

const activeRows = (form) => (form.transport === 'http' ? form.headers : form.env);

export function mcpServerFormErrors(form, server = null) {
  const errors = [];
  if (!NAME_RE.test(form.name.trim())) {
    errors.push(form.name.trim() ? 'Use lowercase letters, digits, "-", or "_" in the name' : 'Name the server');
  }
  if (!form.harnesses.length) errors.push('Choose at least one harness');
  if (form.transport === 'http') {
    if (!/^https?:\/\//i.test(form.url.trim()) || !urlOrigin(form.url)) errors.push('Enter an http(s) URL');
  } else if (!form.command.trim()) {
    errors.push('Enter a command');
  }
  const reenter = mcpSecretsMustBeReentered(form, server);
  for (const row of activeRows(form)) {
    const name = row.name.trim();
    if (!name) errors.push(form.transport === 'http' ? 'Name every header' : 'Name every variable');
    else if (!row.value && (!row.saved || reenter)) errors.push(`Enter a value for ${name}`);
  }
  return errors;
}

export function mcpServerPayload(form) {
  const rows = activeRows(form).map(({ name, value }) => ({ name: name.trim(), ...(value ? { value } : {}) }));
  return {
    name: form.name.trim(),
    enabled: form.enabled,
    harnesses: form.harnesses,
    transport: form.transport,
    ...(form.transport === 'http'
      ? { url: form.url.trim(), headers: rows }
      : { command: form.command.trim(), args: mcpServerArgs(form.args), env: rows }),
  };
}
