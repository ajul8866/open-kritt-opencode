"""Unit tests for the OpenCode harness, its configuration, and its credentials."""

from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from open_kritt_engine import harnesses, opencode_auth, workspace
from open_kritt_engine.generation import (
    HARNESS_THINKING_EFFORTS,
    MODEL_PROVIDER_HARNESSES,
    GenerationRunner,
)
from open_kritt_engine.harnesses import HarnessError, OpenCodeHarness, harness_for, normalize_harness_name
from open_kritt_engine.opencode_auth import OpenCodeCredentialError, write_opencode_login
from open_kritt_engine.opencode_config import (
    build_opencode_config,
    opencode_answer_candidates,
    opencode_failure,
    opencode_usage,
    opencode_wait_monitor,
)
from open_kritt_engine.schema import EXTRACTOR_HELPER_FIELD, output_schema

SCHEMA = output_schema('{"thing":"string"}', multi_output=False)
STUB = {EXTRACTOR_HELPER_FIELD: True, "stub": True, "stub_explanation": "Nothing found.", "results": []}


def event(kind, **fields):
    return json.dumps({"type": kind, "timestamp": 1_000, "sessionID": "ses_1", **fields})


def text(value):
    return event("text", part={"type": "text", "text": value})


def step_finish(**tokens):
    return event("step_finish", part={"type": "step-finish", "reason": "stop", "cost": 0.25, "tokens": tokens})


def retry(error_type, wait_ms):
    return event("retry", attempt=2, nextRetryAt=1_000 + wait_ms, error={"type": error_type, "status": 429})


def jwt(expires_at):
    payload = base64.urlsafe_b64encode(json.dumps({"exp": expires_at}).encode()).rstrip(b"=").decode()
    return f"header.{payload}.signature"


def codex_login(home: Path, expires_at, token_name="access"):
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").write_text(
        json.dumps(
            {
                "auth_mode": "chatgpt",
                "OPENAI_API_KEY": None,
                "tokens": {
                    "access_token": jwt(expires_at),
                    "refresh_token": "persisted-refresh-secret",
                    "id_token": "id-secret",
                    "account_id": f"account-{token_name}",
                },
            }
        ),
        encoding="utf-8",
    )
    return home


@pytest.fixture
def docker_job(monkeypatch, tmp_path):
    monkeypatch.setenv("ENGINE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ENGINE_DOCKER_DATA_DIR_HOST", "/host/data")
    monkeypatch.setattr(harnesses.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    home = tmp_path / "jobs" / "metadata-1" / "home"
    repo = tmp_path / "jobs" / "metadata-1" / "workspace"
    home.mkdir(parents=True)
    repo.mkdir()
    return SimpleNamespace(home=home, repo=repo, env={"HOME": str(home), "XAI_API_KEY": "xai-secret"})


def run_with_output(monkeypatch, stdout, *, returncode=0, stderr=""):
    captured = {}

    def fake_run_process(cmd, prompt, cwd, timeout, env=None, *, stop_when=None, classify=None):
        captured.update(cmd=cmd, prompt=prompt, cwd=cwd, env=dict(env), stop_when=stop_when)
        home = Path(env["HOME"])
        config = home / ".config" / "opencode" / "opencode.json"
        captured["config"] = json.loads(config.read_text(encoding="utf-8"))
        captured["config_mode"] = config.stat().st_mode & 0o777
        login = home / ".local" / "share" / "opencode" / "auth.json"
        captured["login"] = json.loads(login.read_text(encoding="utf-8")) if login.is_file() else None
        proc = SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)
        if returncode:
            raise classify(proc)
        return proc

    monkeypatch.setattr(harnesses, "_run_process", fake_run_process)
    return captured


def test_opencode_is_registered_for_every_provider():
    assert normalize_harness_name("opencode-cli") == "opencode"
    assert isinstance(harness_for("opencode", timeout_seconds=5, model_provider="codex"), OpenCodeHarness)
    assert all("opencode" in supported for supported in MODEL_PROVIDER_HARNESSES.values())
    assert HARNESS_THINKING_EFFORTS["opencode"] == {"default", "low", "medium", "high", "xhigh", "max"}


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["opencode", "run", "--model", "openrouter/openai/codex"], "opencode"),
        (["/usr/bin/docker", "run", "open-kritt-engine:local", "opencode", "run"], "opencode"),
        (["grok", "--model", "vendor/claude"], "grok-build"),
        (["codex", "exec", "-m", "vendor/opencode"], "codex"),
    ],
)
def test_command_harness_uses_the_executable_not_a_model_name(command, expected):
    assert harnesses._command_harness(command) == expected


def test_scan_runs_in_docker_with_enforced_settings_and_only_the_selected_provider(monkeypatch, docker_job):
    skill = docker_job.home / ".config" / "opencode" / "skills" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: review\n---\n", encoding="utf-8")
    captured = run_with_output(
        monkeypatch,
        "\n".join([event("step_start"), text(json.dumps(STUB)), step_finish(input=10, output=2)]),
    )

    result = OpenCodeHarness(60, "xai").run(
        prompt="scan this",
        schema=SCHEMA,
        repo_dir=str(docker_job.repo),
        model="grok-4.6",
        thinking_effort="xhigh",
        env={**docker_job.env, "OPENCODE_DISABLE_PROJECT_CONFIG": "0"},
    )

    assert result.payload == STUB
    assert result.usage["input_tokens"] == 10
    assert result.usage["thinking_effort"] == "xhigh"
    cmd = captured["cmd"]
    assert cmd[:2] == ["/usr/bin/docker", "run"]
    assert captured["prompt"] == "scan this"
    assert cmd[cmd.index("--model") + 1] == "xai/grok-4.6#xhigh"
    assert "OPENCODE_DISABLE_PROJECT_CONFIG=1" in cmd
    assert "OPENCODE_DISABLE_CLAUDE_CODE=1" in cmd
    assert "XAI_API_KEY" in cmd
    assert not any("xai-secret" in part for part in cmd)
    assert captured["config_mode"] == 0o600

    config = captured["config"]
    assert config["providers"]["xai"]["models"] == {
        "grok-4.6": {"capabilities": {"reasoning": {"supported": True, "effort": ["xhigh"]}}}
    }
    rules = [(rule["action"], rule["resource"], rule["effect"]) for rule in config["policies"]]
    for action, allowed in (("provider.use", "xai"), ("skill.use", "review")):
        assert rules.index((action, "*", "deny")) < rules.index((action, allowed, "allow"))
    for action in ("plugin.use", "mcp.use", "websearch.use"):
        assert (action, "*", "deny") in rules
        assert not any(rule[0] == action and rule[2] == "allow" for rule in rules)
    assert ("tool.use", "question:*", "deny") in rules
    assert ("tool.use", "subagent:*", "deny") in rules
    assert "mcp" not in config


def test_scan_never_writes_configuration_outside_a_job_home(monkeypatch, docker_job, tmp_path_factory):
    operator_home = tmp_path_factory.mktemp("operator")
    run_with_output(monkeypatch, "")

    with pytest.raises(HarnessError):
        OpenCodeHarness(60, "xai").run(
            prompt="x",
            schema=SCHEMA,
            repo_dir=str(docker_job.repo),
            model="grok-4.6",
            env={"HOME": str(operator_home), "XAI_API_KEY": "secret"},
        )

    assert list(operator_home.iterdir()) == []


def test_tool_free_run_uses_a_private_home_and_denies_every_tool(monkeypatch, tmp_path):
    operator_home = tmp_path / "operator"
    data_home = tmp_path / "login"
    (data_home / "opencode").mkdir(parents=True)
    operator_home.mkdir()
    (data_home / "opencode" / "auth.json").write_text('{"openai":{"type":"oauth"}}', encoding="utf-8")
    captured = run_with_output(monkeypatch, "\n".join([event("step_start"), text(json.dumps(STUB))]))

    result = OpenCodeHarness(60, "codex").run(
        prompt="draft",
        schema=SCHEMA,
        repo_dir=str(tmp_path),
        model="gpt-5.6-luna",
        thinking_effort="default",
        env={
            "HOME": str(operator_home),
            harnesses.OPENCODE_LOGIN_DATA_HOME_ENV: str(data_home),
            "OPEN_KRITT_MCP_SERVERS": "ignored",
        },
        allow_tools=False,
    )

    assert result.payload == STUB
    assert captured["cmd"][0] == "opencode"
    assert captured["cmd"][-1] == "openai/gpt-5.6-luna"
    assert captured["login"] == {"openai": {"type": "oauth"}}
    assert captured["env"]["HOME"] != str(operator_home)
    assert harnesses.OPENCODE_LOGIN_DATA_HOME_ENV not in captured["env"]
    assert not Path(captured["env"]["HOME"]).exists()
    assert list(operator_home.iterdir()) == []
    assert captured["config"]["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}]
    assert captured["config"]["policies"][-1] == {"action": "tool.use", "resource": "*", "effect": "deny"}
    assert "mcp" not in captured["config"]


def test_anthropic_gateway_url_gets_the_version_path_opencode_expects():
    def base_url(value):
        config = build_opencode_config(
            model_provider="claude",
            model="claude-opus-5-6",
            thinking_effort="default",
            env={"ANTHROPIC_BASE_URL": value},
            allow_tools=True,
        )
        return config["providers"]["anthropic"].get("settings")

    assert base_url("https://gateway.example/anthropic/") == {"baseURL": "https://gateway.example/anthropic/v1"}
    assert base_url("https://gateway.example/v1") == {"baseURL": "https://gateway.example/v1"}
    assert base_url("") is None


def test_usage_counts_cached_input_and_reasoning_output_like_codex():
    stdout = "\n".join(
        [
            step_finish(input=60, output=15, reasoning=5, cache={"read": 40, "write": 10}),
            "not json",
            step_finish(input=1, output=2, reasoning=3, cache={"read": 4, "write": 0}),
        ]
    )

    assert opencode_usage(stdout) == {
        "input_tokens": 115,
        "cached_input_tokens": 44,
        "output_tokens": 25,
        "reasoning_output_tokens": 8,
        "total_tokens": 140,
        "num_turns": 2,
        "total_cost_usd": 0.5,
        "session_id": "ses_1",
    }
    assert opencode_usage(text("hi")) is None


def test_the_last_answer_wins_and_can_span_several_text_parts():
    stdout = "\n".join(
        [event("step_start"), text("draft"), event("step_start"), text('{"a":'), text("1}"), step_finish(input=1)]
    )

    candidates = opencode_answer_candidates(stdout)

    assert candidates.index('{"a":1}') < candidates.index("draft")


@pytest.mark.parametrize(
    ("error", "code", "retry_after"),
    [
        ({"type": "provider.auth", "message": "Incorrect API key provided", "status": 401}, "auth_failed", None),
        (
            {"type": "provider.rate-limit", "message": "Rate limit reached", "status": 429, "retryAfterMs": 60000},
            "rate_limited",
            60.0,
        ),
        (
            {
                "type": "provider.quota",
                "message": "The usage limit has been reached",
                "status": 429,
                "response": {"body": '{"error":{"type":"usage_limit_reached"}}'},
            },
            "account_quota_limited",
            None,
        ),
        ({"type": "provider.no-route", "message": "Model unavailable: openai/x"}, "model_unavailable", None),
        ({"type": "provider.transport", "message": "ECONNRESET"}, "network_error", None),
        ({"type": "provider.invalid-request", "message": "bad", "status": 400}, "invalid_request", None),
    ],
)
def test_provider_errors_are_classified(monkeypatch, docker_job, error, code, retry_after):
    run_with_output(monkeypatch, "\n".join([event("step_start"), event("error", error=error)]), returncode=1)

    with pytest.raises(HarnessError) as exc_info:
        OpenCodeHarness(60, "xai").run(
            prompt="x", schema=SCHEMA, repo_dir=str(docker_job.repo), model="grok-4.6", env=docker_job.env
        )

    assert exc_info.value.code == code
    assert exc_info.value.retry_after_seconds == retry_after
    assert exc_info.value.harness == "opencode"
    assert exc_info.value.output.stdout


def test_repository_text_is_never_classified_as_a_provider_error(monkeypatch, docker_job):
    tool_output = event("tool_use", part={"state": {"output": "401 unauthorized: usage limit, rate limit"}})
    run_with_output(monkeypatch, "\n".join([tool_output, text("401 unauthorized")]))

    with pytest.raises(HarnessError) as exc_info:
        OpenCodeHarness(60, "xai").run(
            prompt="x", schema=SCHEMA, repo_dir=str(docker_job.repo), model="grok-4.6", env=docker_job.env
        )

    assert exc_info.value.code == "invalid_output"


def test_recovered_retry_is_not_reported_as_the_failure():
    recovered = "\n".join([retry("provider.rate-limit", 1_000), step_finish(input=1)])

    assert opencode_failure(recovered) is None
    assert opencode_failure(retry("provider.rate-limit", 1_000))["type"] == "provider.rate-limit"


def test_only_long_provider_limit_waits_stop_the_process():
    should_stop = opencode_wait_monitor(30)

    assert should_stop(retry("provider.rate-limit", 60_000))
    assert not should_stop(retry("provider.rate-limit", 2_000))
    assert not should_stop(retry("provider.transport", 60_000))
    assert not should_stop(text('{"type":"retry"}'))
    assert not should_stop("{broken")


def test_monitored_process_stops_early_and_keeps_its_output(tmp_path):
    script = "import sys,time; sys.stdin.read(); print(sys.argv[1], flush=True); time.sleep(30)"
    started = time.monotonic()

    with pytest.raises(HarnessError) as exc_info:
        harnesses._run_process(
            [sys.executable, "-c", script, retry("provider.rate-limit", 60_000)],
            "prompt",
            str(tmp_path),
            20,
            env={"PATH": "/usr/bin:/bin"},
            stop_when=opencode_wait_monitor(),
            classify=lambda proc: harnesses._opencode_error(proc.stdout, proc.stderr, harnesses._process_output(proc)),
        )

    assert exc_info.value.code == "rate_limited"
    assert time.monotonic() - started < 10


def test_monitored_process_passes_a_large_prompt_and_honours_the_timeout(tmp_path):
    prompt = "é" * 200_000
    echoed = harnesses._run_process(
        [sys.executable, "-c", "import sys; print(len(sys.stdin.buffer.read()))"],
        prompt,
        str(tmp_path),
        20,
        env={"PATH": "/usr/bin:/bin"},
        stop_when=lambda _line: False,
    )
    assert echoed.stdout.strip() == str(len(prompt.encode("utf-8")))

    with pytest.raises(HarnessError) as exc_info:
        harnesses._run_process(
            [sys.executable, "-c", "import time; print('partial', flush=True); time.sleep(30)"],
            "",
            str(tmp_path),
            1,
            env={"PATH": "/usr/bin:/bin"},
            stop_when=lambda _line: False,
        )
    assert exc_info.value.code == "timeout"
    assert "partial" in exc_info.value.output.stdout


def test_login_copy_contains_no_refresh_or_identity_token(tmp_path):
    source = codex_login(tmp_path / "codex", int(time.time()) + 86_400)

    write_opencode_login(source, tmp_path / "data", job_seconds=60, refresh=lambda _home: pytest.fail("no refresh"))

    target = tmp_path / "data" / "opencode" / "auth.json"
    written = target.read_text(encoding="utf-8")
    assert target.stat().st_mode & 0o777 == 0o600
    assert "persisted-refresh-secret" not in written
    assert "id-secret" not in written
    login = json.loads(written)["openai"]
    assert login["type"] == "oauth"
    assert login["refresh"] == ""
    assert login["accountId"] == "account-access"


def test_login_is_refreshed_only_when_it_would_expire_during_the_job(tmp_path):
    source = codex_login(tmp_path / "codex", 10_000)
    refreshed = []

    def refresh(home):
        refreshed.append(home)
        codex_login(home, 100_000, "refreshed")

    write_opencode_login(source, tmp_path / "data", job_seconds=7_200, refresh=refresh, now=lambda: 9_000)
    write_opencode_login(source, tmp_path / "data", job_seconds=7_200, refresh=refresh, now=lambda: 9_000)

    assert refreshed == [source]
    login = json.loads((tmp_path / "data" / "opencode" / "auth.json").read_text(encoding="utf-8"))["openai"]
    assert login["expires"] == 100_000_000
    assert login["accountId"] == "account-refreshed"


def test_login_that_stays_expired_never_reaches_a_job(tmp_path):
    source = codex_login(tmp_path / "codex", 10_000)

    with pytest.raises(OpenCodeCredentialError, match="expires before"):
        write_opencode_login(source, tmp_path / "data", job_seconds=60, refresh=lambda _home: None, now=lambda: 9_999)

    assert not (tmp_path / "data").exists()


@pytest.fixture
def isolated_accounts(monkeypatch, tmp_path):
    for key in ("CODEX_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "XAI_API_KEY", "ENGINE_CLAUDE_AUTH_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPEN_KRITT_PROVIDER_CREDENTIALS_PATH", str(tmp_path / "credentials" / "providers.json"))
    return tmp_path


def test_job_home_uses_the_leased_login_instead_of_an_api_key(monkeypatch, isolated_accounts):
    source = codex_login(isolated_accounts / "codex", int(time.time()) + 10 * 86_400)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setattr(workspace, "provider_home_for_job", lambda provider, *_args, **_kwargs: str(source))

    job = workspace.prepare_job_workspace(
        str(isolated_accounts / "data"),
        1,
        agent_skills=[{"slug": "review", "name": "Review", "description": "d", "content": "c"}],
        harness_name="opencode",
        model_provider="codex",
    )

    home = Path(job.env["HOME"])
    assert "CODEX_API_KEY" not in job.env
    assert "OPENAI_API_KEY" not in job.env
    assert job.provider_account_home == str(source)
    assert job.codex_source_home == str(source)
    assert (home / ".local" / "share" / "opencode" / "auth.json").is_file()
    assert (home / ".config" / "opencode" / "skills" / "review" / "SKILL.md").is_file()
    assert not (home / ".codex" / "auth.json").exists()


def test_job_home_accepts_a_codex_api_key_login(monkeypatch, isolated_accounts):
    source = isolated_accounts / "codex"
    source.mkdir()
    (source / "auth.json").write_text('{"auth_mode":"apikey","OPENAI_API_KEY":"sk-from-login"}', encoding="utf-8")
    monkeypatch.setattr(workspace, "provider_home_for_job", lambda provider, *_args, **_kwargs: str(source))

    job = workspace.prepare_job_workspace(
        str(isolated_accounts / "data"), 1, harness_name="opencode", model_provider="codex"
    )

    assert job.env["CODEX_API_KEY"] == "sk-from-login"


def test_codex_without_a_credential_mentions_both_ways_to_connect(isolated_accounts):
    with pytest.raises(OpenCodeCredentialError, match="a ChatGPT login or an API key for the codex provider"):
        workspace.prepare_job_workspace(
            str(isolated_accounts / "data"), 1, harness_name="opencode", model_provider="codex"
        )


@pytest.mark.parametrize("provider", ["claude", "xai"])
def test_login_only_providers_ask_for_an_api_key(isolated_accounts, provider):
    with pytest.raises(OpenCodeCredentialError, match="needs an API key"):
        workspace.prepare_job_workspace(
            str(isolated_accounts / "data"), 1, harness_name="opencode", model_provider=provider
        )


def test_generation_hands_opencode_a_converted_login(monkeypatch, isolated_accounts):
    source = codex_login(isolated_accounts / "codex", int(time.time()) + 10 * 86_400)
    monkeypatch.setattr("open_kritt_engine.generation.codex_home_for_job", lambda *_args, **_kwargs: str(source))
    captured = {}

    class FakeHarness:
        def run(self, **kwargs):
            env = kwargs["env"]
            captured["env"] = dict(env)
            data_home = Path(env[harnesses.OPENCODE_LOGIN_DATA_HOME_ENV])
            captured["login"] = json.loads((data_home / "opencode" / "auth.json").read_text(encoding="utf-8"))
            raise HarnessError("stop", code="auth_failed")

    monkeypatch.setattr("open_kritt_engine.generation.harness_for", lambda *_args, **_kwargs: FakeHarness())
    runner = GenerationRunner(SimpleNamespace(data_dir=str(isolated_accounts / "data")))

    with pytest.raises(HarnessError, match="stop"):
        runner.generate(
            {
                "kind": "workflow",
                "request": "draft",
                "model": "gpt-5.6-luna",
                "model_provider": "codex",
                "harness": "opencode",
                "thinking_effort": "default",
            }
        )

    assert "CODEX_HOME" not in captured["env"]
    assert captured["login"]["openai"]["refresh"] == ""


def test_unreadable_login_error_does_not_contain_file_contents(tmp_path):
    home = tmp_path / "codex"
    home.mkdir()
    (home / "auth.json").write_text("{super-secret", encoding="utf-8")

    with pytest.raises(OpenCodeCredentialError) as exc_info:
        opencode_auth.write_opencode_login(home, tmp_path / "data", job_seconds=1)

    assert "super-secret" not in str(exc_info.value)
