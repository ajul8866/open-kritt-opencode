import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { mcpServerForm, newMcpServerForm } from '../lib/mcpServers.js';
import { McpServerFields } from './McpServerEditor.jsx';
import { McpServerCard } from './McpServers.jsx';

const render = (props) =>
  renderToStaticMarkup(createElement(McpServerFields, { onChange: () => {}, reenterSecrets: false, ...props }));

describe('MCP server editor', () => {
  it('offers every selectable harness and explains the risks', () => {
    const html = render({ form: newMcpServerForm() });

    for (const label of ['Codex CLI', 'Claude Code', 'Grok Build', 'OpenCode']) expect(html).toContain(label);
    expect(html).not.toContain('Cursor');
    expect(html).toContain('untrusted code');
    expect(html).toContain('uvx is not');
  });

  it('shows saved secrets only as a placeholder', () => {
    const form = mcpServerForm({
      name: 'tickets',
      enabled: true,
      harnesses: ['codex'],
      transport: 'http',
      url: 'https://mcp.example.com/mcp',
      headers: [{ name: 'Authorization', hasValue: true }],
    });

    expect(render({ form })).toContain('Leave blank to keep');
    expect(render({ form, reenterSecrets: true })).toContain('Enter the value again');
    expect(render({ form })).toContain('localhost is the container itself');
  });

  it('exposes the on/off state of a server as a switch', () => {
    const server = { id: '1', name: 'docs', enabled: false, harnesses: ['codex'], transport: 'stdio', command: 'npx' };
    const html = renderToStaticMarkup(
      createElement(MemoryRouter, null, createElement(McpServerCard, { server, onToggle: () => {} }))
    );

    expect(html).toContain('role="switch"');
    expect(html).toContain('aria-checked="false"');
    expect(html).toContain('Local command · Codex CLI');
  });
});
