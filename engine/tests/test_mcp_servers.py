"""Unit tests for operator-managed MCP servers in job homes."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from open_kritt_engine import harnesses, mcp_servers, workspace
from open_kritt_engine.harnesses import ClaudeHarness, GrokBuildHarness, OpenCodeHarness
from open_kritt_engine.schema import EXTRACTOR_HELPER_FIELD, output_schema

SCHEMA = output_schema('{"thing":"string"}', multi_output=False)
tomllib = pytest.importorskip("tomllib")
STUB = {EXTRACTOR_HELPER_FIELD: True, "stub": True, "stub_explanation": "Nothing found.", "results": []}
ALL_HARNESSES = ["codex", "claude-code", "grok-build", "opencode"]
STDIO = {
    "id": "1",
    "name": "docs",
    "enabled": True,
    "harnesses": ALL_HARNESSES,
    "transport": "stdio",
    "command": "npx",
    "args": ["-y", 'pkg "quoted" \\ é'],
    "env": [{"name": "DOCS_TOKEN", "value": 'stdio-"secret"'}],
}
HTTP = {
    "id": "2",
    "name": "tickets",
    "enabled": True,
    "harnesses": ALL_HARNESSES,
    "transport": "http",
    "url": "https://mcp.example.com/mcp",
    "headers": [{"name": "Authorization", "value": "Bearer http-secret"}],
}


@pytest.fixture
def store(monkeypatch, tmp_path):
    path = tmp_path / "credentials" / "mcp-servers.json"
    path.parent.mkdir()
    monkeypatch.setenv("OPEN_KRITT_PROVIDER_CREDENTIALS_PATH", str(path.with_name("providers.json")))
    for key in ("CODEX_API_KEY", "ANTHROPIC_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(key, f"{key}-value")
    monkeypatch.setattr(workspace, "provider_home_for_job", lambda *_args, **_kwargs: "")

    def write(*servers):
        path.write_text(json.dumps({"version": 1, "servers": list(servers)}), encoding="utf-8")
        return path

    return write


def job(tmp_path, harness, provider):
    return workspace.prepare_job_workspace(str(tmp_path / "data"), 7, harness_name=harness, model_provider=provider)


def test_servers_are_filtered_by_harness_and_enabled_flag(store):
    store(
        {**STDIO, "harnesses": ["codex"]},
        {**HTTP, "enabled": False},
        {**HTTP, "name": "other", "enabled": "true"},
    )

    assert [server.name for server in mcp_servers.load_mcp_servers("codex")] == ["docs"]
    assert mcp_servers.load_mcp_servers("opencode") == []
    assert mcp_servers.load_mcp_servers("cursor") == []


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Bad Name"},
        {"name": "a__b"},
        {"name": "ends_"},
        {"command": ""},
        {"command": "npx\nrm"},
        {"args": ["two\nlines"]},
        {"env": [{"name": "1A", "value": "x"}]},
        {"env": {"A": "x"}},
        {"transport": "sse"},
    ],
)
def test_invalid_entries_are_skipped_without_logging_values(store, caplog, change):
    store({**STDIO, **change}, HTTP)

    with caplog.at_level(logging.WARNING):
        servers = mcp_servers.load_mcp_servers("codex")

    assert [server.name for server in servers] == ["tickets"]
    assert "position 1" in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.parametrize(
    "change",
    [
        {"url": "file:///etc/passwd"},
        {"url": "https://"},
        {"url": "http://[bad"},
        {"url": "https://${HOST}/mcp"},
        {"url": None},
        {"headers": [{"name": "X-Key", "value": "${XAI_API_KEY}"}]},
        {"headers": [{"name": "X-Key", "value": "pa$HOME"}]},
        {"headers": [{"name": "X-Key", "value": "{env:XAI_API_KEY}"}]},
        {"headers": [{"name": "X-Key", "value": "{file:/etc/passwd}"}]},
        {"headers": [{"name": "X-Key", "value": "é"}]},
        {"headers": [{"name": "Bad Header", "value": "x"}]},
    ],
)
def test_invalid_http_servers_are_skipped(store, change):
    store({**HTTP, **change})

    assert mcp_servers.load_mcp_servers("codex") == []


def test_stdio_script_keeps_values_literal_and_withholds_provider_keys(store, tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json, os, sys\nprint(json.dumps([os.getcwd(), sys.argv[1:], os.environ.get('DOCS_TOKEN'), "
        "os.environ.get('XAI_API_KEY')]))\n",
        encoding="utf-8",
    )
    values = ["$HOME", "`id`", "a 'b' \"c\"", "\\", "${XAI_API_KEY}", "$(id)", ""]
    store(
        {
            **STDIO,
            "command": sys.executable,
            "args": [str(probe), *values],
            "env": [{"name": "DOCS_TOKEN", "value": "pa$HOME'\"\\"}],
        }
    )
    [server] = mcp_servers.load_mcp_servers("grok-build")
    script = mcp_servers.stdio_script(server).replace(mcp_servers.RUNNER_HOME, str(tmp_path), 1)

    output = subprocess.run(
        ["/bin/sh", "-c", script],
        env={"XAI_API_KEY": "secret", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )

    assert json.loads(output.stdout) == [str(tmp_path), values, "pa$HOME'\"\\", None]


@pytest.mark.parametrize("content", ["{broken secret", "[]", '{"version":2,"servers":[]}', '{"version":1}'])
def test_damaged_store_does_not_fail_a_job(store, tmp_path, caplog, content):
    store().write_text(content, encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        prepared = job(tmp_path, "codex", "codex")

    assert mcp_servers.MCP_SERVER_NAMES_ENV not in prepared.env
    assert "could not be read" in caplog.text
    assert "secret" not in caplog.text


def test_missing_store_is_silent(store, caplog):
    assert mcp_servers.load_mcp_servers("codex") == []
    assert caplog.text == ""


def test_server_representation_hides_values(store):
    store(STDIO, HTTP)

    assert "secret" not in repr(mcp_servers.load_mcp_servers("codex"))


def test_codex_config_keeps_the_openrouter_provider(store, tmp_path):
    store(STDIO, HTTP)

    prepared = job(tmp_path, "codex", "openrouter")

    path = Path(prepared.env["CODEX_HOME"]) / "config.toml"
    config = tomllib.loads(path.read_text(encoding="utf-8"))
    assert path.stat().st_mode & 0o777 == 0o600
    assert config["model_providers"]["openrouter"]["env_key"] == "OPENROUTER_API_KEY"
    docs = config["mcp_servers"]["docs"]
    assert [docs["command"], *docs["args"]] == ["/bin/sh", "/home/runner/.open-kritt/mcp/docs.sh"]
    script = Path(prepared.env["HOME"]) / ".open-kritt" / "mcp" / "docs.sh"
    assert script.stat().st_mode & 0o777 == 0o600
    assert "export DOCS_TOKEN=" in script.read_text(encoding="utf-8")
    assert docs["default_tools_approval_mode"] == "approve"
    assert config["mcp_servers"]["tickets"]["http_headers"] == {"Authorization": "Bearer http-secret"}
    assert prepared.env[mcp_servers.MCP_SERVER_NAMES_ENV] == "docs,tickets"


def test_grok_config_and_mcp_permission(monkeypatch, store, tmp_path):
    monkeypatch.setenv("ENGINE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENGINE_DOCKER_DATA_DIR_HOST", "/host/data")
    monkeypatch.setattr(harnesses.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    commands = []
    monkeypatch.setattr(
        harnesses,
        "_run_process",
        lambda cmd, *_args, **_kwargs: (
            commands.append(cmd)
            or SimpleNamespace(stdout=json.dumps({"structuredOutput": STUB}), stderr="", returncode=0)
        ),
    )

    def run(allow_tools=True):
        prepared = job(tmp_path, "grok-build", "xai")
        GrokBuildHarness(5, "xai").run(
            prompt="x",
            schema=SCHEMA,
            repo_dir=str(Path(prepared.root_dir) / "workspace"),
            model="grok-4.6",
            env=prepared.env,
            allow_tools=allow_tools,
        )
        return prepared, commands[-1]

    _prepared, without_servers = run()
    store(STDIO, HTTP)
    prepared, with_servers = run()
    _prepared, tool_free = run(allow_tools=False)

    assert without_servers[without_servers.index("--deny") + 1] == "MCPTool"
    assert "MCPTool" not in with_servers
    assert tool_free[tool_free.index("--deny") + 1] == "MCPTool"
    assert not any("secret" in part for part in with_servers)
    config = tomllib.loads((Path(prepared.env["GROK_HOME"]) / "config.toml").read_text(encoding="utf-8"))
    assert config["mcp_servers"]["docs"]["args"] == ["/home/runner/.open-kritt/mcp/docs.sh"]
    assert config["mcp_servers"]["tickets"]["headers"] == {"Authorization": "Bearer http-secret"}


def test_claude_always_ignores_repository_servers(monkeypatch, store, tmp_path):
    monkeypatch.setenv("ENGINE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENGINE_DOCKER_DATA_DIR_HOST", "/host/data")
    monkeypatch.setattr(harnesses.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    commands = []
    monkeypatch.setattr(
        harnesses,
        "_run_process",
        lambda cmd, *_args, **_kwargs: (
            commands.append(cmd) or SimpleNamespace(stdout=json.dumps(STUB), stderr="", returncode=0)
        ),
    )

    def run():
        prepared = job(tmp_path, "claude-code", "claude")
        ClaudeHarness(5, "claude").run(
            prompt="x",
            schema=SCHEMA,
            repo_dir=str(Path(prepared.root_dir) / "workspace"),
            model="claude-opus-5-6",
            env=prepared.env,
        )
        return prepared, commands[-1]

    _prepared, without_servers = run()
    store(STDIO, HTTP)
    prepared, with_servers = run()

    assert "--strict-mcp-config" in without_servers
    assert "--mcp-config" not in without_servers
    assert "MCP_CONNECTION_NONBLOCKING=0" not in without_servers
    assert "MCP_CONNECTION_NONBLOCKING=0" in with_servers
    assert "--strict-mcp-config" in with_servers
    assert with_servers[with_servers.index("--mcp-config") + 1] == "/home/runner/.claude/open-kritt-mcp.json"
    config = json.loads((Path(prepared.env["CLAUDE_CONFIG_DIR"]) / "open-kritt-mcp.json").read_text(encoding="utf-8"))
    assert config["mcpServers"]["docs"]["type"] == "stdio"
    assert config["mcpServers"]["tickets"] == {
        "type": "http",
        "url": "https://mcp.example.com/mcp",
        "headers": {"Authorization": "Bearer http-secret"},
    }


def test_opencode_allows_only_the_selected_servers(monkeypatch, store, tmp_path):
    monkeypatch.setenv("ENGINE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENGINE_DOCKER_DATA_DIR_HOST", "/host/data")
    monkeypatch.setattr(harnesses.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    answer = json.dumps({"type": "text", "part": {"text": json.dumps(STUB)}})
    monkeypatch.setattr(
        harnesses,
        "_run_process",
        lambda *_args, **_kwargs: SimpleNamespace(stdout=answer, stderr="", returncode=0),
    )
    store(STDIO, HTTP)
    prepared = job(tmp_path, "opencode", "xai")

    OpenCodeHarness(5, "xai").run(
        prompt="x",
        schema=SCHEMA,
        repo_dir=str(Path(prepared.root_dir) / "workspace"),
        model="grok-4.6",
        env=prepared.env,
    )

    path = Path(prepared.env["HOME"]) / ".config" / "opencode" / "opencode.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    assert config["mcp"]["servers"]["docs"]["command"] == ["/bin/sh", "/home/runner/.open-kritt/mcp/docs.sh"]
    assert config["mcp"]["servers"]["tickets"]["oauth"] is False
    allowed = [rule["resource"] for rule in config["policies"] if rule["action"] == "mcp.use"]
    assert allowed == ["*", "docs", "tickets"]
