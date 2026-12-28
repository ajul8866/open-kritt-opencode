import { useState } from 'react';
import { Button, CardLinkOverlay, EmptyState, ErrorState, Spinner } from '../components/ui.jsx';
import { api } from '../api/client.js';
import { useFetch } from '../lib/useFetch.js';
import { usePageChrome } from '../context/ui.jsx';
import { MCP_TRANSPORT_LABELS, mcpHarnessSummary, mcpServerDestination } from '../lib/mcpServers.js';

export default function McpServers() {
  usePageChrome([{ label: 'MCP servers', active: true }], { label: '+ New server', to: '/mcp-servers/new' }, []);
  const { data, loading, error, reload, setData } = useFetch(() => api.mcpServers(), []);
  const [busyId, setBusyId] = useState(null);
  const [toggleError, setToggleError] = useState(null);

  const toggle = async (server) => {
    setBusyId(server.id);
    setToggleError(null);
    try {
      const saved = await api.setMcpServerEnabled(server.id, !server.enabled);
      setData((servers) => (servers || []).map((item) => (item.id === saved.id ? saved : item)));
    } catch (failure) {
      setToggleError(failure);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div style={{ padding: '30px 32px', maxWidth: 1180 }}>
      <div style={{ fontSize: 27, fontWeight: 600, letterSpacing: '-0.02em' }}>MCP servers</div>
      <div style={{ fontSize: 14, color: 'var(--text-2)', marginTop: 3 }}>
        Extra tools for scan agents. A server is added to every new job that uses one of its harnesses.
      </div>

      {toggleError && (
        <div role="alert" style={{ marginTop: 18 }}>
          <ErrorState error={toggleError} />
        </div>
      )}
      <div style={{ height: 22 }} />

      {loading && !data && <Spinner />}
      {error && <ErrorState error={error} onRetry={reload} />}
      {data && data.length === 0 && (
        <EmptyState
          title="No MCP servers yet"
          sub="Connect documentation, issue trackers, or your own tools to the agents that run your scans."
          action={<Button to="/mcp-servers/new">+ New server</Button>}
        />
      )}
      {data && data.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(290px, 1fr))', gap: 14 }}>
          {data.map((server) => (
            <McpServerCard key={server.id} server={server} busy={busyId === server.id} onToggle={toggle} />
          ))}
        </div>
      )}
    </div>
  );
}

export function McpServerCard({ server, busy = false, onToggle }) {
  return (
    <div
      style={{
        position: 'relative',
        border: '1px solid var(--border)',
        borderRadius: 12,
        padding: 18,
        background: 'var(--surface)',
        boxShadow: 'var(--shadow)',
        cursor: 'pointer',
        minWidth: 0,
      }}
    >
      <CardLinkOverlay to={`/mcp-servers/${server.id}`} label={`Open MCP server ${server.name}`} />
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 8 }}>
        <div className="mono" style={{ fontWeight: 600, fontSize: 14.5, overflowWrap: 'anywhere' }}>
          {server.name}
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={server.enabled}
          aria-label={`Use ${server.name} in new jobs`}
          disabled={busy}
          onClick={(event) => {
            event.stopPropagation();
            onToggle(server);
          }}
          className="mono"
          style={{
            position: 'relative',
            zIndex: 2,
            flex: 'none',
            height: 27,
            padding: '0 10px',
            border: `1px solid ${server.enabled ? 'var(--accent)' : 'var(--border)'}`,
            borderRadius: 8,
            background: server.enabled ? 'var(--accent-subtle)' : 'var(--surface-2)',
            color: server.enabled ? 'var(--accent)' : 'var(--text-2)',
            fontSize: 11.5,
            fontWeight: 600,
            cursor: busy ? 'default' : 'pointer',
          }}
        >
          {server.enabled ? 'On' : 'Off'}
        </button>
      </div>
      <div
        className="mono"
        title={mcpServerDestination(server)}
        style={{
          marginTop: 8,
          color: 'var(--text-2)',
          fontSize: 12,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        {mcpServerDestination(server)}
      </div>
      <div
        style={{
          marginTop: 12,
          paddingTop: 12,
          borderTop: '1px solid var(--border-2)',
          color: 'var(--text-2)',
          fontSize: 12,
          lineHeight: 1.5,
        }}
      >
        {MCP_TRANSPORT_LABELS[server.transport]} · {mcpHarnessSummary(server.harnesses)}
      </div>
    </div>
  );
}
