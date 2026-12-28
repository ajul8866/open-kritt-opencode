"""Hand OpenCode a short-lived copy of an open-kritt Codex login.

OpenCode signs in to ChatGPT with the same OAuth client as Codex, so an access
token from a Codex ``auth.json`` works in both. A scan job only receives that
access token. The refresh token stays in the persisted Codex home: an agent that
reads untrusted code must not be able to take it, and a refresh inside a
disposable job would rotate the token and break the saved login.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .codex_auth import isolated_codex_home

# Same margin as Claude: a job never starts with a token that expires mid-run.
TOKEN_EXPIRY_MARGIN_SECONDS = 15 * 60
TOKEN_REFRESH_TIMEOUT_SECONDS = 60.0
MAX_AUTH_BYTES = 1024 * 1024
OPENCODE_AUTH_PATH = Path("opencode") / "auth.json"
_REFRESH_LOCK = threading.Lock()


class OpenCodeCredentialError(RuntimeError):
    """A Codex login could not be converted for an OpenCode job."""


def _read_auth(home: Path) -> dict[str, Any]:
    path = home / "auth.json"
    try:
        if path.is_symlink() or path.stat().st_size > MAX_AUTH_BYTES:
            raise ValueError
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError
    except (OSError, ValueError) as exc:
        raise OpenCodeCredentialError(
            "The selected Codex login could not be read. Sign in again from Accounts."
        ) from exc
    return payload


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _token_expiry(token: str) -> float:
    try:
        part = token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return float(payload["exp"])
    except (IndexError, KeyError, TypeError, ValueError, binascii.Error) as exc:
        raise OpenCodeCredentialError(
            "The selected Codex login has no readable expiry. Sign in again from Accounts."
        ) from exc


def _login_tokens(home: Path) -> tuple[str, str, float]:
    tokens = _read_auth(home).get("tokens")
    tokens = tokens if isinstance(tokens, dict) else {}
    access = _text(tokens.get("access_token"))
    if not access:
        raise OpenCodeCredentialError("The selected Codex login has no access token. Sign in again from Accounts.")
    return access, _text(tokens.get("account_id")), _token_expiry(access)


def refresh_codex_login(home: Path) -> None:
    """Ask Codex itself to refresh and persist one login."""

    # Imported here because the catalog module is only needed for this rare path.
    from .model_catalog import ModelCatalogError, _JsonlReader, _read_response, _stop_process, _write_jsonl

    env = {
        key: value
        for key in ("PATH", "HOME", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE")
        if (value := os.environ.get(key))
    }
    env["CODEX_HOME"] = str(home)
    deadline = time.monotonic() + TOKEN_REFRESH_TIMEOUT_SECONDS
    with isolated_codex_home(env) as isolated_env:
        reader = None
        try:
            proc = subprocess.Popen(
                ["codex", "app-server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=dict(isolated_env),
                bufsize=0,
            )
        except OSError as exc:
            raise OpenCodeCredentialError("Codex could not be started to refresh the selected login.") from exc
        try:
            reader = _JsonlReader(proc.stdout)
            _write_jsonl(
                proc,
                {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "open-kritt", "version": "1"}}},
            )
            _read_response(reader, 1, deadline)
            _write_jsonl(proc, {"method": "initialized"})
            _write_jsonl(proc, {"id": 2, "method": "account/read", "params": {"refreshToken": True}})
            _read_response(reader, 2, deadline)
        except (ModelCatalogError, OSError) as exc:
            raise OpenCodeCredentialError(
                "The selected Codex login could not be refreshed. Sign in again from Accounts."
            ) from exc
        finally:
            if reader is not None:
                reader.close()
            _stop_process(proc)


def codex_login_available(home: str | Path | None) -> bool:
    """Whether a Codex home holds a ChatGPT login rather than an API key."""

    if not home:
        return False
    try:
        tokens = _read_auth(Path(home)).get("tokens")
    except OpenCodeCredentialError:
        return False
    return isinstance(tokens, dict) and bool(_text(tokens.get("access_token")))


def write_opencode_login(
    source_home: str | Path,
    data_home: str | Path,
    *,
    job_seconds: float,
    refresh: Callable[[Path], None] | None = None,
    now: Callable[[], float] = time.time,
) -> None:
    """Write OpenCode's credential import file from one Codex login."""

    source = Path(source_home)
    needed = max(0.0, float(job_seconds)) + TOKEN_EXPIRY_MARGIN_SECONDS
    access, account_id, expires_at = _login_tokens(source)
    if expires_at - now() < needed:
        with _REFRESH_LOCK:
            # Another worker may have refreshed this login while this one waited.
            access, account_id, expires_at = _login_tokens(source)
            if expires_at - now() < needed:
                (refresh or refresh_codex_login)(source)
                access, account_id, expires_at = _login_tokens(source)
        if expires_at - now() < needed:
            raise OpenCodeCredentialError(
                "The selected Codex login expires before this job could finish. Sign in again from Accounts."
            )

    credential: dict[str, Any] = {
        "type": "oauth",
        "access": access,
        # Deliberately unusable; see the module docstring.
        "refresh": "",
        "expires": int(expires_at * 1000),
    }
    if account_id:
        credential["accountId"] = account_id
    target = Path(data_home) / OPENCODE_AUTH_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"openai": credential}, handle)


def codex_api_key(home: str | Path | None, env: Mapping[str, str]) -> str:
    """API key for the ``codex`` provider: the environment, then an API-key login."""

    configured = _text(env.get("CODEX_API_KEY")) or _text(env.get("OPENAI_API_KEY"))
    if configured or not home:
        return configured
    try:
        return _text(_read_auth(Path(home)).get("OPENAI_API_KEY"))
    except OpenCodeCredentialError:
        return ""
