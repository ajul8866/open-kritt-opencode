"""OpenCode settings, event parsing, and failure mapping for scan jobs."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from .magpie import magpie_base_url

OPENCODE_RUNTIME_ENV = {
    # A scanned repository is untrusted. Never load its OpenCode config, agents,
    # plugins, MCP servers, instructions, or Claude Code compatibility files.
    "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
    "OPENCODE_DISABLE_CLAUDE_CODE": "1",
    # Use only the provider and model selected for the scan, from the catalog in
    # the pinned CLI, and never replace that CLI at runtime.
    "OPENCODE_DISABLE_FREE_MODELS": "1",
    "OPENCODE_DISABLE_MODELS_FETCH": "1",
    "OPENCODE_DISABLE_AUTOUPDATE": "1",
    "OPENCODE_DISABLE_FILEWATCHER": "1",
}
OPENCODE_THINKING_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
# open-kritt provider -> OpenCode provider ID and the variables that may hold its key.
OPENCODE_PROVIDERS = {
    "codex": ("openai", ("CODEX_API_KEY", "OPENAI_API_KEY")),
    "claude": ("anthropic", ("ANTHROPIC_API_KEY",)),
    "openrouter": ("openrouter", ("OPENROUTER_API_KEY",)),
    "xai": ("xai", ("XAI_API_KEY",)),
    "deepseek": ("deepseek", ("DEEPSEEK_API_KEY",)),
    "magpie": ("magpie", ("MAGPIE_API_KEY",)),
}
# OpenCode waits for a provider's Retry-After, up to 15 minutes, ten times. The
# engine has its own account rotation and backoff, so a long wait is handed back.
OPENCODE_MAX_PROVIDER_WAIT_SECONDS = 30.0
_LIMIT_ERROR_TYPES = frozenset(
    {
        "provider.rate-limit",
        "provider.quota",
        "provider.budget-limit",
        "provider.model-budget-limit",
        "provider.chatgpt-limit",
        "provider.chatgpt-workspace-limit",
    }
)
OPENCODE_ERROR_CODES = {
    "provider.auth": "auth_failed",
    "provider.budget-limit": "account_quota_limited",
    "provider.chatgpt-limit": "account_quota_limited",
    "provider.chatgpt-workspace-limit": "account_quota_limited",
    "provider.connect": "network_error",
    "provider.content-filter": "provider_rejected",
    "provider.internal": "provider_unavailable",
    "provider.invalid-output": "invalid_output",
    "provider.invalid-request": "invalid_request",
    "provider.model-budget-limit": "account_quota_limited",
    "provider.no-route": "model_unavailable",
    "provider.quota": "account_quota_limited",
    "provider.rate-limit": "rate_limited",
    "provider.timeout": "network_error",
    "provider.transport": "network_error",
}
# Nobody can answer a question during a scan, and subagent runs would not be
# covered by the token usage that the CLI reports.
_DISABLED_TOOLS = ("question", "subagent")


def opencode_provider_id(model_provider: str | None) -> str:
    return OPENCODE_PROVIDERS[str(model_provider or "")][0]


def opencode_model_argument(model_provider: str | None, model: str, thinking_effort: str | None) -> str:
    argument = f"{opencode_provider_id(model_provider)}/{model}"
    return f"{argument}#{thinking_effort}" if thinking_effort in OPENCODE_THINKING_EFFORTS else argument


def _anthropic_base_url(env: Mapping[str, str]) -> str:
    base_url = env.get("ANTHROPIC_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        return ""
    # Anthropic clients append /v1/messages; OpenCode's package appends /messages.
    return base_url if base_url.endswith("/v1") else f"{base_url}/v1"


def build_opencode_config(
    *,
    model_provider: str | None,
    model: str,
    thinking_effort: str | None,
    env: Mapping[str, str],
    allow_tools: bool,
    skills: list[str] | None = None,
    mcp_servers: Mapping[str, Any] | None = None,
    model_limit: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Build the only OpenCode configuration a job loads.

    Policies are deny-by-default: just the selected provider, installed skills,
    and operator-selected MCP servers remain usable.
    """

    provider_id, key_names = OPENCODE_PROVIDERS[str(model_provider or "")]
    model_entry: dict[str, Any] = {}
    if thinking_effort in OPENCODE_THINKING_EFFORTS:
        # Declaring the effort lets models outside the bundled catalog use it.
        model_entry["capabilities"] = {"reasoning": {"supported": True, "effort": [thinking_effort]}}
    provider: dict[str, Any] = {"env": list(key_names), "models": {model: model_entry}}
    if provider_id == "anthropic" and (base_url := _anthropic_base_url(env)):
        provider["settings"] = {"baseURL": base_url}
    if provider_id == "magpie":
        # Not in the bundled catalog, so the protocol, address, and limits are given here.
        provider.update(
            {
                "name": "magpie",
                "package": "aisdk:@ai-sdk/openai-compatible",
                # Lets a routing group keep one session on one account.
                "compatibility": {"supportsPromptCacheKey": True},
                "settings": {"baseURL": f"{magpie_base_url(env)}/v1"},
            }
        )
    if model_limit:
        model_entry["limit"] = dict(model_limit)

    skills = skills if allow_tools and skills else []
    mcp_servers = dict(mcp_servers) if allow_tools and mcp_servers else {}

    def rule(action: str, resource: str, effect: str) -> dict[str, str]:
        return {"action": action, "resource": resource, "effect": effect}

    policies = [
        rule("provider.use", "*", "deny"),
        rule("provider.use", provider_id, "allow"),
        rule("plugin.use", "*", "deny"),
        rule("websearch.use", "*", "deny"),
        rule("skill.use", "*", "deny"),
        *(rule("skill.use", skill, "allow") for skill in skills),
        rule("mcp.use", "*", "deny"),
        *(rule("mcp.use", name, "allow") for name in mcp_servers),
    ]
    if allow_tools:
        permissions = [rule(tool, "*", "deny") for tool in _DISABLED_TOOLS]
        policies.extend(rule("tool.use", f"{tool}:*", "deny") for tool in _DISABLED_TOOLS)
    else:
        permissions = [rule("*", "*", "deny")]
        policies.append(rule("tool.use", "*", "deny"))

    config: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "update": "disable",
        "snapshots": False,
        "providers": {provider_id: provider},
        "permissions": permissions,
        "policies": policies,
    }
    if mcp_servers:
        config["mcp"] = {"servers": mcp_servers}
    return config


def write_opencode_config(home: str | Path, config: dict[str, Any]) -> Path:
    path = Path(home) / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # The file can contain MCP credentials, so it is private from creation on.
    path.unlink(missing_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(config, handle, ensure_ascii=False)
    return path


def installed_opencode_skills(home: str | Path) -> list[str]:
    root = Path(home) / ".config" / "opencode" / "skills"
    try:
        return sorted(path.parent.name for path in root.glob("*/SKILL.md"))
    except OSError:
        return []


def _event(line: str) -> dict[str, Any] | None:
    if not line.lstrip().startswith("{"):
        return None
    try:
        event = json.loads(line)
    except ValueError:
        return None
    return event if isinstance(event, dict) and isinstance(event.get("type"), str) else None


def opencode_events(stdout: str) -> Iterator[dict[str, Any]]:
    for line in stdout.splitlines():
        if (event := _event(line)) is not None:
            yield event


def _event_error(event: Mapping[str, Any]) -> dict[str, Any]:
    error = event.get("error")
    return error if isinstance(error, dict) else {}


def opencode_wait_monitor(max_wait_seconds: float = OPENCODE_MAX_PROVIDER_WAIT_SECONDS) -> Callable[[str], bool]:
    """Return a line check that is true once a provider limit needs a long wait."""

    def should_stop(line: str) -> bool:
        if '"retry"' not in line:
            return False
        event = _event(line)
        if event is None or event["type"] != "retry" or _event_error(event).get("type") not in _LIMIT_ERROR_TYPES:
            return False
        try:
            wait_ms = float(event["nextRetryAt"]) - float(event["timestamp"])
        except (KeyError, TypeError, ValueError):
            return False
        return wait_ms > max_wait_seconds * 1000

    return should_stop


def opencode_failure(stdout: str) -> dict[str, Any] | None:
    """Return the provider error that ended a run, ignoring model and tool text."""

    failure: dict[str, Any] | None = None
    for event in opencode_events(stdout):
        if event["type"] in {"error", "retry"}:
            failure = _event_error(event) or failure
        elif event["type"] == "step_finish":
            # A completed step proves that an earlier retry recovered.
            failure = None
    return failure


def _count(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0


def opencode_usage(stdout: str) -> dict[str, Any] | None:
    """Sum every step into the token names that the database layer stores.

    OpenCode reports uncached input and visible output separately; open-kritt
    counts cached tokens as input and reasoning tokens as output, like Codex.
    """

    totals = {"input": 0, "cached": 0, "output": 0, "reasoning": 0}
    steps = 0
    cost = 0.0
    session_id = None
    for event in opencode_events(stdout):
        session_id = session_id or event.get("sessionID")
        part = event.get("part")
        if event["type"] != "step_finish" or not isinstance(part, dict):
            continue
        tokens = part.get("tokens")
        if not isinstance(tokens, dict):
            continue
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        steps += 1
        totals["cached"] += _count(cache.get("read"))
        totals["input"] += _count(tokens.get("input")) + _count(cache.get("read")) + _count(cache.get("write"))
        totals["reasoning"] += _count(tokens.get("reasoning"))
        totals["output"] += _count(tokens.get("output")) + _count(tokens.get("reasoning"))
        if isinstance(part.get("cost"), (int, float)):
            cost += float(part["cost"])
    if not steps:
        return None
    usage: dict[str, Any] = {
        "input_tokens": totals["input"],
        "cached_input_tokens": totals["cached"],
        "output_tokens": totals["output"],
        "reasoning_output_tokens": totals["reasoning"],
        "total_tokens": totals["input"] + totals["output"],
        "num_turns": steps,
    }
    if cost > 0:
        usage["total_cost_usd"] = cost
    if isinstance(session_id, str):
        usage["session_id"] = session_id
    return usage


def opencode_answer_candidates(stdout: str) -> list[str]:
    """Return possible final answers, most likely first."""

    steps: list[list[str]] = [[]]
    for event in opencode_events(stdout):
        part = event.get("part")
        if event["type"] == "step_start":
            steps.append([])
        elif event["type"] == "text" and isinstance(part, dict) and isinstance(part.get("text"), str):
            steps[-1].append(part["text"])
    candidates: list[str] = []
    for texts in reversed(steps):
        for candidate in (*reversed(texts), "".join(texts)):
            if candidate.strip() and candidate not in candidates:
                candidates.append(candidate)
    return candidates
