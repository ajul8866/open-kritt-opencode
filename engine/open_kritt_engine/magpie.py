"""Talk to the operator's magpie gateway and describe its models to each harness.

magpie serves every model its owner has behind one address. Unlike the hosted
providers, that address is configurable, and the engine must read each model's
limits from the gateway because no harness knows them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

MAGPIE_API_KEY_ENV = "MAGPIE_API_KEY"
MAGPIE_BASE_URL_ENV = "MAGPIE_BASE_URL"
# Docker's name for the machine that runs the containers, where magpie listens.
DOCKER_HOST_ALIAS = "host.docker.internal"
DEFAULT_MAGPIE_BASE_URL = f"http://{DOCKER_HOST_ALIAS}:3425"
MAGPIE_REQUEST_TIMEOUT_SECONDS = 10.0
MAX_MODEL_LIST_BYTES = 5 * 1024 * 1024
MAX_MODEL_TEXT_LENGTH = 200
_CODEX_EFFORT_DESCRIPTIONS = {
    "low": "Faster responses with lighter reasoning",
    "medium": "Balanced speed and reasoning depth",
    "high": "Deeper reasoning for complex work",
    "xhigh": "Extra reasoning depth",
    "max": "Maximum reasoning depth",
}


class MagpieError(RuntimeError):
    """A gateway problem, with an engine failure code and a message safe to show."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class MagpieModel:
    id: str
    label: str
    reasoning_levels: tuple[str, ...] = ()
    context_window: int | None = None
    max_output_tokens: int | None = None


def magpie_base_url(env: Mapping[str, str]) -> str:
    """Return the gateway's root URL, without a trailing slash or ``/v1``."""

    value = (env.get(MAGPIE_BASE_URL_ENV) or "").strip() or DEFAULT_MAGPIE_BASE_URL
    try:
        parts = urlsplit(value)
        valid = (
            parts.scheme in {"http", "https"}
            and bool(parts.hostname)
            and parts.port != 0
            and parts.username is None
            and parts.password is None
            and not parts.query
            and not parts.fragment
            # The URL is also written into Codex's TOML arguments.
            and value.isascii()
            and value.isprintable()
            and not any(char in value for char in " \"'\\")
        )
    except ValueError:
        valid = False
    if not valid:
        # The value is not repeated: it could contain a credential.
        raise MagpieError(
            "configuration_error",
            f"{MAGPIE_BASE_URL_ENV} must be an http:// or https:// address without credentials, "
            f"such as {DEFAULT_MAGPIE_BASE_URL}.",
        )
    return value.rstrip("/").removesuffix("/v1").rstrip("/")


def magpie_api_key(env: Mapping[str, str]) -> str:
    api_key = (env.get(MAGPIE_API_KEY_ENV) or "").strip()
    if not api_key:
        raise MagpieError("auth_failed", "Add a magpie gateway key in Accounts.")
    if not api_key.isascii() or not api_key.isprintable():
        raise MagpieError("auth_failed", "The magpie gateway key is invalid. Replace it in Accounts.")
    return api_key


def uses_docker_host_alias(env: Mapping[str, str]) -> bool:
    return urlsplit(magpie_base_url(env)).hostname == DOCKER_HOST_ALIAS


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.isprintable():
        return ""
    value = value.strip()
    return value if len(value) <= MAX_MODEL_TEXT_LENGTH else ""


def _token_count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _is_text_model(entry: Mapping[str, Any]) -> bool:
    modalities = entry.get("modalities")
    output = modalities.get("output") if isinstance(modalities, Mapping) else None
    return "text" in output if isinstance(output, list) else True


def _model(entry: Any) -> MagpieModel | None:
    if not isinstance(entry, Mapping) or not _is_text_model(entry):
        return None
    model_id = _text(entry.get("id"))
    if not model_id:
        return None
    levels = entry.get("reasoning_levels")
    return MagpieModel(
        id=model_id,
        # magpie's own label also names the account or key that serves the model.
        label=_text(entry.get("magpie_label")) or _text(entry.get("display_name")) or model_id,
        reasoning_levels=tuple(level for level in levels if isinstance(level, str)) if isinstance(levels, list) else (),
        context_window=_token_count(entry.get("context_window")),
        max_output_tokens=_token_count(entry.get("max_output_tokens")),
    )


def _http_error(status: int) -> MagpieError:
    if status == 401:
        return MagpieError("auth_failed", "magpie rejected the gateway key. Check or replace it in Accounts.")
    if status == 403:
        return MagpieError("model_access_denied", "magpie does not allow this gateway key or address.")
    if status == 429:
        return MagpieError("rate_limited", "magpie is rate limiting this gateway key. Wait and try again.")
    return MagpieError("provider_unavailable", "magpie could not list its models. Check that it is running.")


def fetch_magpie_models(env: Mapping[str, str], timeout_seconds: float) -> list[MagpieModel]:
    """List the text models that the configured gateway key may use."""

    request = Request(
        f"{magpie_base_url(env)}/v1/models",
        headers={"Authorization": f"Bearer {magpie_api_key(env)}"},
    )
    try:
        with urlopen(request, timeout=max(1.0, timeout_seconds)) as response:  # noqa: S310 - validated scheme
            raw_payload = response.read(MAX_MODEL_LIST_BYTES + 1)
    except HTTPError as exc:
        raise _http_error(exc.code) from exc
    except (OSError, HTTPException) as exc:
        raise MagpieError(
            "network_error",
            f"magpie could not be reached. Check that it is running, shared on the network, and that "
            f"{MAGPIE_BASE_URL_ENV} is its address as seen from a container.",
        ) from exc
    try:
        if len(raw_payload) > MAX_MODEL_LIST_BYTES:
            raise ValueError
        payload = json.loads(raw_payload)
        entries = payload["data"]
        if not isinstance(entries, list):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise MagpieError("provider_unavailable", "magpie returned an invalid model list.") from exc

    models: dict[str, MagpieModel] = {}
    for entry in entries:
        if (model := _model(entry)) is not None:
            models.setdefault(model.id, model)
    return list(models.values())


def find_magpie_model(
    env: Mapping[str, str],
    model_id: str,
    timeout_seconds: float = MAGPIE_REQUEST_TIMEOUT_SECONDS,
) -> MagpieModel:
    """Look up one model right before a job uses it."""

    for model in fetch_magpie_models(env, timeout_seconds):
        if model.id == model_id:
            return model
    raise MagpieError(
        "model_unavailable",
        "magpie does not offer the selected model to this gateway key. Choose another model.",
    )


def codex_model_catalog(model: MagpieModel) -> dict[str, Any]:
    """Describe one model to Codex, which otherwise guesses its context window and tools."""

    levels = [level for level in _CODEX_EFFORT_DESCRIPTIONS if level in model.reasoning_levels]
    entry: dict[str, Any] = {
        "slug": model.id,
        "display_name": model.label,
        "description": f"{model.label} through magpie.",
        "base_instructions": (
            "You are Codex, a coding agent. Follow the user's instructions precisely and use the available tools "
            "to inspect the workspace."
        ),
        "supported_reasoning_levels": [
            {"effort": level, "description": _CODEX_EFFORT_DESCRIPTIONS[level]} for level in levels
        ],
        "effective_context_window_percent": 95,
        "support_verbosity": False,
        "apply_patch_tool_type": "freeform",
        "web_search_tool_type": "text",
        "shell_type": "shell_command",
        "supports_parallel_tool_calls": True,
        "input_modalities": ["text"],
        "truncation_policy": {"mode": "tokens", "limit": 10000},
        "multi_agent_version": "v2",
        "default_reasoning_summary": "none",
        "priority": 1,
        "visibility": "list",
        "supported_in_api": True,
        "experimental_supported_tools": [],
        "supports_reasoning_summaries": bool(levels),
    }
    if levels:
        entry["default_reasoning_level"] = "medium" if "medium" in levels else levels[0]
    if model.context_window:
        entry["context_window"] = model.context_window
        entry["max_context_window"] = model.context_window
    return {"models": [entry]}


def opencode_model_limit(model: MagpieModel) -> dict[str, int]:
    """Return the token limits OpenCode needs to size replies and compact a session."""

    limit = {"context": model.context_window, "output": model.max_output_tokens}
    return {name: value for name, value in limit.items() if value}
