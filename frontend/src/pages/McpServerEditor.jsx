import { useEffect, useId, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { api, apiErrorMessages } from '../api/client.js';
import { Button, ErrorState, Spinner } from '../components/ui.jsx';
import { usePageChrome } from '../context/ui.jsx';
import { useUnsavedChangesPrompt } from '../lib/useUnsavedChangesPrompt.js';
import { HARNESS_LABELS } from '../lib/modelProviders.js';
import {
  MCP_HARNESSES,
  MCP_TRANSPORT_LABELS,
  mcpSecretsMustBeReentered,
  mcpServerForm,
  mcpServerFormErrors,
  mcpServerPayload,
  newMcpServerForm,
} from '../lib/mcpServers.js';

export default function McpServerEditor() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [server, setServer] = useState(null);
  const [form, setForm] = useState(newMcpServerForm);
  const [loaded, setLoaded] = useState(!id);
  const [loadError, setLoadError] = useState(null);
  const [saving, setSaving] = useState(false);
  const [serverErrors, setServerErrors] = useState([]);
  const initialRef = useRef(JSON.stringify(newMcpServerForm()));

  usePageChrome(
    [
      { label: 'MCP servers', to: '/mcp-servers' },
      { label: id ? server?.name || '…' : 'New server', active: true },
    ],
    null,
    [id, server?.name]
  );

  useEffect(() => {
    let active = true;
    const show = (saved) => {
      const next = saved ? mcpServerForm(saved) : newMcpServerForm();
      initialRef.current = JSON.stringify(next);
      setServer(saved);
      setForm(next);
      setLoaded(true);
    };
    setLoadError(null);
    setServerErrors([]);
    setSaving(false);
    if (id) {
      setLoaded(false);
      api.mcpServer(id).then(
        (saved) => active && show(saved),
        (error) => active && setLoadError(error)
      );
    } else show(null);
    return () => {
      active = false;
    };
  }, [id]);

  const dirty = loaded && JSON.stringify(form) !== initialRef.current;
  const { allow } = useUnsavedChangesPrompt(dirty || saving);

  if (loadError)
    return (
      <div style={{ padding: 26 }}>
        <ErrorState error={loadError} onRetry={() => window.location.reload()} />
      </div>
    );
  if (!loaded)
    return (
      <div style={{ padding: 26 }}>
        <Spinner />
      </div>
    );

  const errors = mcpServerFormErrors(form, server);
  const canSave = errors.length === 0 && !saving;
  const run = async (operation) => {
    setSaving(true);
    setServerErrors([]);
    try {
      await operation();
      allow();
      navigate('/mcp-servers');
    } catch (error) {
      setServerErrors(apiErrorMessages(error));
      setSaving(false);
    }
  };
  const save = () => {
    if (!canSave) return;
    const payload = mcpServerPayload(form);
    run(() => (id ? api.updateMcpServer(id, payload) : api.createMcpServer(payload)));
  };
  const remove = () => {
    if (window.confirm(`Delete the MCP server "${server.name}" and its saved values? This cannot be undone.`)) {
      run(() => api.deleteMcpServer(id));
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 }}>
      <div style={{ flex: 1, overflowY: 'auto', padding: '26px 32px' }}>
        <div style={{ maxWidth: 760, margin: '0 auto' }}>
          <div style={{ fontSize: 22, fontWeight: 600, letterSpacing: '-0.01em' }}>
            {id ? 'Edit MCP server' : 'New MCP server'}
          </div>
          <div style={{ fontSize: 13.5, color: 'var(--text-2)', margin: '6px 0 22px', lineHeight: 1.5 }}>
            Changes apply to jobs that start after you save. Workflow and post-script drafts never use MCP servers.
          </div>
          <McpServerFields
            form={form}
            onChange={(patch) => setForm((current) => ({ ...current, ...patch }))}
            reenterSecrets={mcpSecretsMustBeReentered(form, server)}
            disabled={saving}
          />
        </div>
      </div>

      <div
        style={{
          flex: 'none',
          borderTop: '1px solid var(--border)',
          background: 'var(--bg)',
          padding: '13px 32px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 16,
        }}
      >
        <span
          role="status"
          style={{ fontSize: 12.5, color: serverErrors.length ? 'var(--fail)' : 'var(--text-2)', minWidth: 0 }}
        >
          {serverErrors.join(' ') || errors[0] || 'MCP server is ready to save.'}
        </span>
        <div style={{ display: 'flex', gap: 10, flex: 'none' }}>
          {id && (
            <Button variant="danger" disabled={saving} onClick={remove}>
              Delete
            </Button>
          )}
          <Button disabled={!canSave} onClick={save}>
            {saving ? 'Saving…' : id ? 'Save changes' : 'Create server'}
          </Button>
        </div>
      </div>
    </div>
  );
}

export function McpServerFields({ form, onChange, reenterSecrets, disabled = false }) {
  const http = form.transport === 'http';
  const toggleHarness = (harness) =>
    onChange({
      harnesses: MCP_HARNESSES.filter((id) => (id === harness) !== form.harnesses.includes(id)),
    });

  return (
    <div style={{ display: 'grid', gap: 20 }}>
      <Field label="name" hint="Agents see this name in front of every tool, for example docs.">
        {(fieldId) => (
          <Input
            id={fieldId}
            value={form.name}
            maxLength={40}
            disabled={disabled}
            placeholder="docs"
            onChange={(event) => onChange({ name: event.target.value })}
          />
        )}
      </Field>

      <fieldset disabled={disabled} style={fieldsetStyle}>
        <legend className="mono" style={labelStyle}>
          harnesses
        </legend>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 18px' }}>
          {MCP_HARNESSES.map((harness) => (
            <label key={harness} style={{ display: 'inline-flex', alignItems: 'center', gap: 7, fontSize: 13 }}>
              <input
                type="checkbox"
                checked={form.harnesses.includes(harness)}
                onChange={() => toggleHarness(harness)}
              />
              {HARNESS_LABELS[harness]}
            </label>
          ))}
        </div>
      </fieldset>

      <fieldset disabled={disabled} style={fieldsetStyle}>
        <legend className="mono" style={labelStyle}>
          connection
        </legend>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 18px' }}>
          {Object.entries(MCP_TRANSPORT_LABELS).map(([transport, label]) => (
            <label key={transport} style={{ display: 'inline-flex', alignItems: 'center', gap: 7, fontSize: 13 }}>
              <input
                type="radio"
                name="mcp-transport"
                checked={form.transport === transport}
                onChange={() => onChange({ transport })}
              />
              {label}
            </label>
          ))}
        </div>
      </fieldset>

      {http ? (
        <Field
          label="url"
          hint="Must be reachable from the job container, where localhost is the container itself, not this computer. The URL stays visible here, so put secrets in a header."
        >
          {(fieldId) => (
            <Input
              id={fieldId}
              value={form.url}
              disabled={disabled}
              placeholder="https://mcp.example.com/mcp"
              onChange={(event) => onChange({ url: event.target.value })}
            />
          )}
        </Field>
      ) : (
        <>
          <Field
            label="command"
            hint="Runs inside the job container, in the job's home folder. npx and python3 are installed; uvx is not. The repository is at /workspace."
          >
            {(fieldId) => (
              <Input
                id={fieldId}
                value={form.command}
                disabled={disabled}
                placeholder="npx"
                onChange={(event) => onChange({ command: event.target.value })}
              />
            )}
          </Field>
          <Field label="arguments" hint="One argument per line. Arguments stay visible here, so put secrets below.">
            {(fieldId) => (
              <textarea
                id={fieldId}
                value={form.args}
                disabled={disabled}
                spellCheck={false}
                placeholder={'-y\n@example/docs-mcp@1.2.3'}
                onChange={(event) => onChange({ args: event.target.value })}
                className="mono"
                style={{ ...inputStyle, height: 92, padding: 12, lineHeight: 1.6, resize: 'vertical' }}
              />
            )}
          </Field>
        </>
      )}

      <SecretRows
        key={form.transport}
        label={http ? 'headers' : 'environment variables'}
        addLabel={http ? '+ add header' : '+ add variable'}
        namePlaceholder={http ? 'Authorization' : 'DOCS_API_KEY'}
        rows={http ? form.headers : form.env}
        reenter={reenterSecrets}
        disabled={disabled}
        onChange={(rows) => onChange(http ? { headers: rows } : { env: rows })}
      />

      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
        <input
          type="checkbox"
          checked={form.enabled}
          disabled={disabled}
          onChange={(event) => onChange({ enabled: event.target.checked })}
        />
        Use this server in new jobs
      </label>

      <div
        role="note"
        style={{
          padding: '12px 14px',
          border: '1px solid var(--border)',
          borderRadius: 9,
          background: 'var(--surface-2)',
          color: 'var(--text-2)',
          fontSize: 12.5,
          lineHeight: 1.6,
        }}
      >
        Agents read untrusted code while this server is connected. They can use its tools without asking, read the
        values saved here, and send repository contents to it. Use a server you trust and a key with minimal access.
      </div>
    </div>
  );
}

function SecretRows({ label, addLabel, namePlaceholder, rows, reenter, disabled, onChange }) {
  const update = (index, patch) => onChange(rows.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  return (
    <div>
      <div className="mono" style={labelStyle}>
        {label}
      </div>
      <div style={{ display: 'grid', gap: 8 }}>
        {rows.map((row, index) => (
          <div key={index} style={{ display: 'grid', gridTemplateColumns: '1fr 1.4fr auto', gap: 8 }}>
            <Input
              aria-label={`${label} ${index + 1} name`}
              value={row.name}
              disabled={disabled}
              placeholder={namePlaceholder}
              // A saved value belongs to its name, so a renamed row is a new one.
              onChange={(event) => update(index, { name: event.target.value, saved: false })}
            />
            <Input
              aria-label={`${label} ${index + 1} value`}
              type="password"
              autoComplete="new-password"
              value={row.value}
              disabled={disabled}
              placeholder={row.saved ? (reenter ? 'Enter the value again' : 'Saved. Leave blank to keep') : 'value'}
              onChange={(event) => update(index, { value: event.target.value })}
            />
            <Button
              variant="ghost"
              disabled={disabled}
              aria-label={`Remove ${row.name || `${label} ${index + 1}`}`}
              onClick={() => onChange(rows.filter((_, i) => i !== index))}
              style={{ height: 38, padding: '0 12px' }}
            >
              Remove
            </Button>
          </div>
        ))}
      </div>
      <Button
        variant="ghost"
        disabled={disabled}
        onClick={() => onChange([...rows, { name: '', value: '', saved: false }])}
        style={{ marginTop: rows.length ? 10 : 0, height: 32, padding: '0 13px', fontSize: 12.5 }}
      >
        {addLabel}
      </Button>
    </div>
  );
}

const labelStyle = { display: 'block', padding: 0, fontSize: 11.5, color: 'var(--text-2)', marginBottom: 6 };
const fieldsetStyle = { margin: 0, padding: 0, border: 0, minWidth: 0 };
const inputStyle = {
  width: '100%',
  minWidth: 0,
  height: 38,
  padding: '0 12px',
  border: '1px solid var(--border)',
  borderRadius: 8,
  background: 'var(--surface)',
  color: 'var(--text)',
  fontSize: 13,
};

function Field({ label, hint, children }) {
  const id = useId();
  return (
    <div style={{ minWidth: 0 }}>
      <label htmlFor={id} className="mono" style={labelStyle}>
        {label}
      </label>
      {children(id)}
      {hint && <div style={{ marginTop: 5, color: 'var(--text-3)', fontSize: 12, lineHeight: 1.5 }}>{hint}</div>}
    </div>
  );
}

function Input(props) {
  return <input spellCheck={false} className="mono" {...props} style={inputStyle} />;
}
