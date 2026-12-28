"""Keep tests away from the stack they run beside.

In the engine container, the inherited environment names the real credential store,
data directory, and logins. The engine copies API keys from the environment into
that store, so a test that sets a fake key would save it there.
"""

import os

import pytest

_INHERITED_PREFIXES = ("ENGINE_", "OPEN_KRITT_", "EXECUTOR_", "CLAUDE_", "CODEX_", "GROK_", "CURSOR_", "MAGPIE_")
_INHERITED_SUFFIXES = ("_API_KEY", "_TOKEN")
_INHERITED_NAMES = {"DATABASE_URL", "LOCAL_REPOS_PATH"}

# Runs before the test modules import the engine, which reads some values on import.
for _name in list(os.environ):
    if _name.startswith(_INHERITED_PREFIXES) or _name.endswith(_INHERITED_SUFFIXES) or _name in _INHERITED_NAMES:
        del os.environ[_name]
# A test that forgets to replace a Docker call must not reach the host's daemon.
os.environ["DOCKER_HOST"] = "unix:///nonexistent/open-kritt-tests.sock"


@pytest.fixture(autouse=True)
def isolated_engine_paths(monkeypatch, tmp_path_factory):
    root = tmp_path_factory.mktemp("engine")
    home = root / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # Without these, the engine falls back to the logins in /root.
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setenv("CLAUDE_HOME", str(home / ".claude"))
    monkeypatch.setenv("GROK_HOME", str(home / ".grok"))
    monkeypatch.setenv("ENGINE_DATA_DIR", str(root / "data"))
    monkeypatch.setenv("OPEN_KRITT_PROVIDER_CREDENTIALS_PATH", str(root / "credentials" / "providers.json"))
