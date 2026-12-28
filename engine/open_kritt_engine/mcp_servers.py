"""Operator-managed MCP servers rendered into each disposable job home.

The backend owns ``mcp-servers.json`` (see ``backend/src/lib/mcpServers.js``).
The engine only reads it, validates it again, and writes the selected servers in
the native format of the harness that runs the job. Values may be secrets, so
nothing in this module logs or raises with a command, URL, header, or variable
value.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .provider_credentials import JOB_HARNESS_ENV_KEYS, JOB_PROVIDER_ENV_KEYS

LOGGER = logging.getLogger("open_kritt_engine.mcp_servers")

MCP_SERVERS_FILENAME = "mcp-servers.json"
DEFAULT_PROVIDER_CREDENTIALS_PATH = "/credentials/providers.json"
MCP_HARNESSES = frozenset({"codex", "claude-code", "grok-build", "opencode"})
# Non-secret, engine-internal: tells a harness which servers its home contains.
MCP_SERVER_NAMES_ENV = "OPEN_KRITT_MCP_SERVERS"
CLAUDE_MCP_CONFIG_FILENAME = "open-kritt-mcp.json"
OPENCODE_MCP_CONFIG_FILENAME = "open-kritt-mcp.json"
MCP_STARTUP_TIMEOUT_SECONDS = 60
MAX_MCP_FILE_BYTES = 4 * 1024 * 1024
MAX_MCP_SERVERS = 50

# The strictest rule among the supported CLIs (Grok Build): it starts with a
# letter, and "__" and a trailing "_" are reserved for tool-name separators.
MCP_SERVER_NAME_RE = re.compile(r"^(?!.*__)[a-z](?:[a-z0-9_-]{0,38}[a-z0-9])?$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
HEADER_NAME_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}$")
CONTROL_CHARACTER_RE = re.compile(r"[\x00-\x1f\x7f]")
# The CLIs expand different references in URLs and headers, and none has an escape
# that survives (Grok Build expands twice). Rejecting them means a stored value
# always means itself and cannot pull a provider key or a file into a request.
# Commands and variables have no such limit: they are written to a script.
VARIABLE_REFERENCE_RE = re.compile(r"\$[A-Za-z_{]|\{env:|\{file:")

RUNNER_HOME = "/home/runner"
STDIO_SCRIPT_DIRECTORY = Path(".open-kritt") / "mcp"
# The harness needs its provider key; a third-party MCP server does not.
_WITHHELD_ENV_KEYS = sorted(frozenset().union(*JOB_PROVIDER_ENV_KEYS.values(), *JOB_HARNESS_ENV_KEYS.values()))


@dataclass(frozen=True)
class McpServer:
    name: str
    transport: str
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict, repr=False)
    url: str = field(default="", repr=False)
    headers: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def script_name(self) -> str:
        return f"{self.name}.sh"

    @property
    def runner_command(self) -> list[str]:
        """Command that every harness starts inside the job container."""

        return ["/bin/sh", f"{RUNNER_HOME}/{STDIO_SCRIPT_DIRECTORY.as_posix()}/{self.script_name}"]


def stdio_script(server: McpServer) -> str:
    """Render the private launcher for one stdio server.

    One quoted script gives all harnesses the same behavior: values are never
    expanded by a CLI's own configuration syntax, and the server starts in the
    job home. A hostile checkout therefore cannot replace the server through its
    own node_modules, .npmrc, or similar project files.
    """

    return "\n".join(
        [
            f"cd {RUNNER_HOME} || exit 1",
            f"unset {' '.join(_WITHHELD_ENV_KEYS)}",
            *(f"export {name}={shlex.quote(value)}" for name, value in server.env.items()),
            f"exec {shlex.join([server.command, *server.args])}",
            "",
        ]
    )


def mcp_servers_path(source: Mapping[str, str] | None = None) -> Path:
    env = os.environ if source is None else source
    credentials = env.get("OPEN_KRITT_PROVIDER_CREDENTIALS_PATH") or DEFAULT_PROVIDER_CREDENTIALS_PATH
    return Path(credentials).with_name(MCP_SERVERS_FILENAME)


def _safe_text(value: Any) -> bool:
    if not isinstance(value, str) or CONTROL_CHARACTER_RE.search(value):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _pairs(raw: Any, name_pattern: re.Pattern[str]) -> dict[str, str] | None:
    if raw is None:
        return {}
    if not isinstance(raw, list):
        return None
    pairs: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, dict):
            return None
        name, value = item.get("name"), item.get("value")
        if not isinstance(name, str) or not name_pattern.fullmatch(name) or not _safe_text(value):
            return None
        pairs[name] = value
    return pairs


def _parse_server(raw: Any) -> McpServer | None:
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not MCP_SERVER_NAME_RE.fullmatch(name):
        return None
    transport = raw.get("transport")
    if transport == "stdio":
        command, args = raw.get("command"), raw.get("args") or []
        env = _pairs(raw.get("env"), ENV_NAME_RE)
        if (
            not _safe_text(command)
            or not command.strip()
            or not isinstance(args, list)
            or not all(_safe_text(arg) for arg in args)
            or env is None
        ):
            return None
        return McpServer(name=name, transport="stdio", command=command, args=tuple(args), env=env)
    if transport == "http":
        url = raw.get("url")
        headers = _pairs(raw.get("headers"), HEADER_NAME_RE)
        if not _safe_text(url) or headers is None or not all(value.isascii() for value in headers.values()):
            return None
        if any(VARIABLE_REFERENCE_RE.search(value) for value in (url, *headers.values())):
            return None
        try:
            parsed = urlsplit(url)
        except ValueError:
            return None
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        return McpServer(name=name, transport="http", url=url, headers=headers)
    return None


def load_mcp_servers(harness: str | None, source: Mapping[str, str] | None = None) -> list[McpServer]:
    """Return the enabled servers for one harness.

    A missing, unreadable, or partly invalid file never fails a scan. Usable
    servers are kept and a warning without any configured value is logged.
    """

    if harness not in MCP_HARNESSES:
        return []
    path = mcp_servers_path(source)
    try:
        if path.stat().st_size > MAX_MCP_FILE_BYTES:
            raise ValueError
        payload = json.loads(path.read_text(encoding="utf-8"))
        entries = payload["servers"] if isinstance(payload, dict) and payload.get("version") == 1 else None
        if not isinstance(entries, list):
            raise ValueError
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError):
        LOGGER.warning("MCP server settings could not be read; continuing without MCP servers")
        return []

    servers: dict[str, McpServer] = {}
    for index, entry in enumerate(entries[:MAX_MCP_SERVERS]):
        if not isinstance(entry, dict) or entry.get("enabled") is not True:
            continue
        harnesses = entry.get("harnesses")
        if not isinstance(harnesses, list) or harness not in harnesses:
            continue
        server = _parse_server(entry)
        if server is None or server.name in servers:
            LOGGER.warning("Skipping invalid or duplicate MCP server at position %s", index + 1)
            continue
        servers[server.name] = server
    return list(servers.values())


def _toml_string(value: str) -> str:
    # Control characters are rejected during validation, so a JSON string with
    # literal non-ASCII characters is also a valid TOML basic string.
    return json.dumps(value, ensure_ascii=False)


def _toml_table(values: Mapping[str, str]) -> str:
    return "{ " + ", ".join(f"{_toml_string(key)} = {_toml_string(value)}" for key, value in values.items()) + " }"


def _toml_command_lines(server: McpServer) -> list[str]:
    command, *args = server.runner_command
    return [
        f"command = {_toml_string(command)}",
        f"args = [{', '.join(_toml_string(arg) for arg in args)}]",
    ]


def codex_mcp_config(servers: list[McpServer]) -> str:
    """Render ``config.toml`` tables for Codex."""

    lines: list[str] = []
    for server in servers:
        lines.append(f"[mcp_servers.{server.name}]")
        if server.transport == "stdio":
            lines.extend(_toml_command_lines(server))
        else:
            lines.append(f"url = {_toml_string(server.url)}")
            if server.headers:
                lines.append(f"http_headers = {_toml_table(server.headers)}")
        lines.extend(
            [
                f"startup_timeout_sec = {MCP_STARTUP_TIMEOUT_SECONDS}",
                'default_tools_approval_mode = "approve"',
                "",
            ]
        )
    return "\n".join(lines)


def grok_mcp_config(servers: list[McpServer]) -> str:
    """Render ``config.toml`` tables for Grok Build."""

    lines: list[str] = []
    for server in servers:
        lines.append(f"[mcp_servers.{server.name}]")
        if server.transport == "stdio":
            lines.extend(_toml_command_lines(server))
        else:
            lines.append(f"url = {_toml_string(server.url)}")
            if server.headers:
                lines.append(f"headers = {_toml_table(server.headers)}")
        lines.extend(["enabled = true", f"startup_timeout_sec = {MCP_STARTUP_TIMEOUT_SECONDS}", ""])
    return "\n".join(lines)


def claude_mcp_config(servers: list[McpServer]) -> dict[str, Any]:
    """Build the ``--mcp-config`` document for Claude Code."""

    rendered: dict[str, Any] = {}
    for server in servers:
        if server.transport == "stdio":
            command, *args = server.runner_command
            rendered[server.name] = {"type": "stdio", "command": command, "args": args}
        else:
            rendered[server.name] = {"type": "http", "url": server.url, "headers": dict(server.headers)}
    return {"mcpServers": rendered}


def opencode_mcp_config(servers: list[McpServer]) -> dict[str, Any]:
    """Build the ``mcp.servers`` object for OpenCode."""

    timeout = {"startup": MCP_STARTUP_TIMEOUT_SECONDS * 1000}
    rendered: dict[str, Any] = {}
    for server in servers:
        if server.transport == "stdio":
            entry: dict[str, Any] = {"type": "local", "command": server.runner_command}
        else:
            # Nobody can complete an interactive sign-in from a scan runner.
            entry = {"type": "remote", "url": server.url, "oauth": False}
            if server.headers:
                entry["headers"] = dict(server.headers)
        # Offer the tools directly instead of through OpenCode's Code Mode.
        entry.update({"codemode": False, "timeout": timeout})
        rendered[server.name] = entry
    return rendered


def mcp_server_names(env: Mapping[str, str] | None) -> list[str]:
    """Names of the servers that workspace preparation wrote into a job home."""

    return [name for name in (env or {}).get(MCP_SERVER_NAMES_ENV, "").split(",") if name]
