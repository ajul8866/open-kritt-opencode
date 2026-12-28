import { describe, expect, it } from 'vitest';
import {
  mcpHarnessSummary,
  mcpSecretsMustBeReentered,
  mcpServerForm,
  mcpServerFormErrors,
  mcpServerPayload,
  newMcpServerForm,
} from './mcpServers.js';

const stdio = {
  id: '1',
  name: 'docs',
  enabled: false,
  harnesses: ['codex'],
  transport: 'stdio',
  command: 'npx',
  args: ['-y', 'two words'],
  env: [{ name: 'TOKEN', hasValue: true }],
};
const http = {
  id: '2',
  name: 'tickets',
  enabled: true,
  harnesses: ['opencode'],
  transport: 'http',
  url: 'https://mcp.example.com/mcp',
  headers: [{ name: 'Authorization', hasValue: true }],
};

describe('MCP server form', () => {
  it('round-trips a saved server without a value for its secrets', () => {
    expect(mcpServerFormErrors(mcpServerForm(stdio), stdio)).toEqual([]);
    expect(mcpServerPayload(mcpServerForm(stdio))).toEqual({
      name: 'docs',
      enabled: false,
      harnesses: ['codex'],
      transport: 'stdio',
      command: 'npx',
      args: ['-y', 'two words'],
      env: [{ name: 'TOKEN' }],
    });
    expect(mcpServerPayload(mcpServerForm(http))).toEqual({
      name: 'tickets',
      enabled: true,
      harnesses: ['opencode'],
      transport: 'http',
      url: 'https://mcp.example.com/mcp',
      headers: [{ name: 'Authorization' }],
    });
  });

  it('asks for saved secrets again when the server moves', () => {
    const moved = [
      [{ ...mcpServerForm(stdio), command: 'node' }, stdio],
      [{ ...mcpServerForm(stdio), args: '-y\nother' }, stdio],
      [{ ...mcpServerForm(http), url: 'https://other.example/mcp' }, http],
      [{ ...mcpServerForm(http), transport: 'stdio', command: 'npx' }, http],
    ];
    for (const [form, server] of moved) expect(mcpSecretsMustBeReentered(form, server)).toBe(true);
    expect(mcpServerFormErrors(moved[0][0], stdio)).toEqual(['Enter a value for TOKEN']);
    expect(mcpSecretsMustBeReentered({ ...mcpServerForm(http), url: 'https://mcp.example.com/v2' }, http)).toBe(false);
  });

  it('explains what a new server still needs', () => {
    expect(mcpServerFormErrors(newMcpServerForm())).toEqual(['Name the server', 'Enter a command']);
    expect(
      mcpServerFormErrors({
        ...newMcpServerForm(),
        name: 'Bad Name',
        harnesses: [],
        transport: 'http',
        url: 'ftp://x',
        headers: [
          { name: '', value: 'x' },
          { name: 'A', value: '' },
        ],
      })
    ).toEqual([
      'Use lowercase letters, digits, "-", or "_" in the name',
      'Choose at least one harness',
      'Enter an http(s) URL',
      'Name every header',
      'Enter a value for A',
    ]);
  });

  it('labels harnesses', () => {
    expect(mcpHarnessSummary(['codex', 'opencode'])).toBe('Codex CLI, OpenCode');
  });
});
