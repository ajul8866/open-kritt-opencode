"""Unit tests for the magpie gateway provider."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

from open_kritt_engine import harnesses, magpie, model_catalog, workspace
from open_kritt_engine.harnesses import ClaudeHarness, CodexHarness, HarnessError, OpenCodeHarness
from open_kritt_engine.magpie import (
    DEFAULT_MAGPIE_BASE_URL,
    MagpieError,
    MagpieModel,
    codex_model_catalog,
    fetch_magpie_models,
    find_magpie_model,
    magpie_base_url,
    opencode_model_limit,
)
from open_kritt_engine.schema import EXTRACTOR_HELPER_FIELD, output_schema

REAL_SCAN_DOCKER_COMMAND = harnesses._scan_docker_command
KEY = "magpie-secret"
MODEL = "group/example-max"
ENV = {"MAGPIE_API_KEY": KEY, "MAGPIE_BASE_URL": "http://host.docker.internal:3425"}
SCHEMA = output_schema('{"thing":"string"}', multi_output=False)
STUB = {EXTRACTOR_HELPER_FIELD: True, "stub": True, "stub_explanation": "Nothing found.", "results": []}
GATEWAY_MODELS = [
    {
        "id": MODEL,
        "display_name": "Example Max",
        "magpie_label": "Example Max · routing group",
        "context_window": 1_048_576,
        "max_output_tokens": 393_216,
        "reasoning_levels": ["none", "low", "high", "max"],
        "modalities": {"input": ["text"], "output": ["text"]},
    },
    {"id": "vendor/plain", "display_name": "Plain"},
    {"id": "vendor/picture", "modalities": {"output": ["image"]}},
    {"id": MODEL, "display_name": "Duplicate"},
    {"id": "bad\nid"},
    {"id": ""},
    "not a model",
]


@pytest.fixture
def gateway(monkeypatch):
    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return io.BytesIO(json.dumps({"object": "list", "data": GATEWAY_MODELS}).encode())

    monkeypatch.setattr(magpie, "urlopen", fake_urlopen)
    return requests


@pytest.fixture
def docker_job(monkeypatch, tmp_path):
    """A job laid out as the engine does, with the real scan-container command."""

    home = tmp_path / "engine" / "jobs" / "metadata-1" / "home"
    repo = home.parent / "workspace"
    home.mkdir(parents=True)
    repo.mkdir()
    monkeypatch.setenv("ENGINE_DATA_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("ENGINE_DOCKER_DATA_DIR_HOST", "/host/engine")
    monkeypatch.setattr(harnesses, "_scan_docker_command", REAL_SCAN_DOCKER_COMMAND)
    monkeypatch.setattr(harnesses.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    return SimpleNamespace(repo=repo, home=home, env={**ENV, "HOME": str(home), "PATH": "/usr/bin"})


def options(command, name):
    return [command[index + 1] for index, value in enumerate(command) if value == name]


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, DEFAULT_MAGPIE_BASE_URL),
        ("  ", DEFAULT_MAGPIE_BASE_URL),
        ("http://192.0.2.5:3425", "http://192.0.2.5:3425"),
        ("http://192.0.2.5:3425/", "http://192.0.2.5:3425"),
        ("http://192.0.2.5:3425/v1/", "http://192.0.2.5:3425"),
        ("https://magpie.example/gateway/v1", "https://magpie.example/gateway"),
        ("http://[2001:db8::5]:3425", "http://[2001:db8::5]:3425"),
    ],
)
def test_base_url_is_the_gateway_root(value, expected):
    assert magpie_base_url({} if value is None else {"MAGPIE_BASE_URL": value}) == expected


@pytest.mark.parametrize(
    "value",
    [
        "host.docker.internal:3425",
        "file:///etc/passwd",
        "http://",
        "http://user:hidden-value@gateway:3425",
        "http://gateway:3425/?key=hidden-value",
        "http://gateway:3425/#hidden-value",
        "http://gateway:not-a-port",
        "http://[broken",
        'http://gateway:3425/"',
        "http://gateway:3425/a b",
        "http://gateway:3425\nHost: other",
    ],
)
def test_an_unusable_base_url_is_refused_without_repeating_it(value):
    with pytest.raises(MagpieError) as error:
        magpie_base_url({"MAGPIE_BASE_URL": value})

    assert error.value.code == "configuration_error"
    assert "hidden-value" not in str(error.value)


def test_models_are_listed_with_the_gateway_key(gateway):
    models = fetch_magpie_models(ENV, 3)

    assert models == [
        MagpieModel(MODEL, "Example Max · routing group", ("none", "low", "high", "max"), 1_048_576, 393_216),
        MagpieModel("vendor/plain", "Plain"),
    ]
    request, timeout = gateway[0]
    assert request.full_url == "http://host.docker.internal:3425/v1/models"
    assert request.get_header("Authorization") == f"Bearer {KEY}"
    assert timeout == 3


@pytest.mark.parametrize(
    "failure,code",
    [
        (HTTPError("http://gateway", 401, "no", {}, None), "auth_failed"),
        (HTTPError("http://gateway", 403, "no", {}, None), "model_access_denied"),
        (HTTPError("http://gateway", 429, "no", {}, None), "rate_limited"),
        (HTTPError("http://gateway", 502, "no", {}, None), "provider_unavailable"),
        (URLError("refused"), "network_error"),
        (TimeoutError("slow"), "network_error"),
    ],
)
def test_gateway_failures_keep_their_cause_and_hide_the_key(monkeypatch, failure, code):
    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(magpie, "urlopen", fail)
    with pytest.raises(MagpieError) as error:
        fetch_magpie_models(ENV, 1)

    assert error.value.code == code
    assert KEY not in str(error.value)


@pytest.mark.parametrize("body", [b"<html>", b"[]", b"{}", b'{"data": {}}', b"\xff"])
def test_an_unreadable_model_list_is_a_provider_failure(monkeypatch, body):
    monkeypatch.setattr(magpie, "urlopen", lambda *_args, **_kwargs: io.BytesIO(body))
    with pytest.raises(MagpieError) as error:
        fetch_magpie_models(ENV, 1)

    assert error.value.code == "provider_unavailable"


@pytest.mark.parametrize("key", ["", "  ", "key\nX-Other: 1", "clé"])
def test_a_missing_or_malformed_key_never_reaches_the_network(monkeypatch, key):
    monkeypatch.setattr(magpie, "urlopen", lambda *_args, **_kwargs: pytest.fail("contacted the gateway"))
    with pytest.raises(MagpieError) as error:
        fetch_magpie_models({**ENV, "MAGPIE_API_KEY": key}, 1)

    assert error.value.code == "auth_failed"


def test_a_model_the_key_may_not_use_is_unavailable(gateway):
    assert find_magpie_model(ENV, "vendor/plain").label == "Plain"
    with pytest.raises(MagpieError) as error:
        find_magpie_model(ENV, "vendor/picture")

    assert error.value.code == "model_unavailable"


def test_scan_catalog_offers_only_supported_efforts(gateway):
    models, default_model = model_catalog.fetch_magpie_models(ENV, 3)

    assert default_model == MODEL
    assert models == [
        {
            "id": MODEL,
            "label": "Example Max · routing group",
            "thinkingEfforts": ["low", "high", "max"],
            "isDefault": True,
        },
        {"id": "vendor/plain", "label": "Plain", "thinkingEfforts": ["default"], "isDefault": False},
    ]


def test_scan_catalog_failure_logs_the_cause_without_the_key(monkeypatch, caplog):
    monkeypatch.setattr(magpie, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(URLError("refused")))

    with pytest.raises(model_catalog.ModelCatalogError):
        model_catalog.fetch_magpie_models(ENV, 1)

    assert "MAGPIE_BASE_URL" in caplog.text
    assert KEY not in caplog.text


def test_codex_catalog_describes_exactly_the_selected_model():
    entry = codex_model_catalog(MagpieModel(MODEL, "Example", ("none", "low", "high", "max"), 1_048_576))["models"][0]

    assert entry["slug"] == MODEL
    assert [level["effort"] for level in entry["supported_reasoning_levels"]] == ["low", "high", "max"]
    assert entry["default_reasoning_level"] == "low"
    assert entry["context_window"] == entry["max_context_window"] == 1_048_576
    assert entry["supports_reasoning_summaries"] is True

    plain = codex_model_catalog(MagpieModel("vendor/plain", "Plain"))["models"][0]
    assert plain["supported_reasoning_levels"] == []
    assert plain["supports_reasoning_summaries"] is False
    assert "default_reasoning_level" not in plain
    assert "context_window" not in plain


def test_opencode_limit_contains_only_known_values():
    assert opencode_model_limit(MagpieModel("a", "A", (), 200_000, 32_000)) == {"context": 200_000, "output": 32_000}
    assert opencode_model_limit(MagpieModel("a", "A")) == {}


@pytest.mark.parametrize(
    "env,expected",
    [
        (ENV, ["host.docker.internal:host-gateway"]),
        ({"MAGPIE_API_KEY": KEY}, ["host.docker.internal:host-gateway"]),
        ({**ENV, "MAGPIE_BASE_URL": "http://192.0.2.5:3425"}, []),
        ({"DEEPSEEK_API_KEY": "other"}, []),
    ],
)
def test_only_a_magpie_job_can_name_the_docker_host(docker_job, env, expected):
    command = REAL_SCAN_DOCKER_COMMAND(["codex"], str(docker_job.repo), {"HOME": str(docker_job.home), **env})

    assert options(command, "--add-host") == expected
    assert ("MAGPIE_API_KEY" in options(command, "--env")) is ("MAGPIE_API_KEY" in env)
    assert not any(KEY in part for part in command)


@pytest.mark.parametrize("harness,folder", [("codex", ".codex"), ("claude-code", ".claude"), ("opencode", ".config")])
def test_job_home_is_complete_without_a_login_skills_or_mcp_servers(monkeypatch, tmp_path, harness, folder):
    monkeypatch.setenv("OPEN_KRITT_PROVIDER_CREDENTIALS_PATH", str(tmp_path / "providers.json"))
    monkeypatch.setenv("MAGPIE_API_KEY", KEY)
    monkeypatch.setattr(workspace, "_secure_job_tree", lambda *_args: None)

    job = workspace.prepare_job_workspace(str(tmp_path), 7, harness_name=harness, model_provider="magpie")

    assert (Path(job.env["HOME"]) / folder).is_dir()
    assert Path(job.env["CODEX_HOME"]).is_dir() is (harness == "codex")
    assert job.env["MAGPIE_API_KEY"] == KEY


def test_codex_scan_uses_a_catalog_the_container_can_read(monkeypatch, gateway, docker_job):
    captured = {}

    def fake_run_process(cmd, *_args, env, **_kwargs):
        catalog = next(docker_job.home.glob("*/magpie-models.json"))
        captured.update(cmd=cmd, env=env, catalog=json.loads(catalog.read_text()), directory=catalog.parent.name)
        (catalog.parent / "output.json").write_text(json.dumps(STUB))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(harnesses, "_run_process", fake_run_process)
    CodexHarness(timeout_seconds=5, model_provider="magpie").run(
        prompt="Scan.",
        schema=SCHEMA,
        repo_dir=str(docker_job.repo),
        model=MODEL,
        thinking_effort="max",
        env=docker_job.env,
    )

    configs = options(captured["cmd"], "-c")
    assert 'model_provider="magpie"' in configs
    assert 'model_providers.magpie.base_url="http://host.docker.internal:3425/v1"' in configs
    assert 'model_providers.magpie.env_key="MAGPIE_API_KEY"' in configs
    assert 'model_providers.magpie.wire_api="responses"' in configs
    assert f'model_catalog_json="/home/runner/{captured["directory"]}/magpie-models.json"' in configs
    assert 'model_reasoning_effort="max"' in configs
    assert 'web_search="disabled"' in configs
    assert "--search" not in captured["cmd"]
    assert captured["cmd"][captured["cmd"].index("-m") + 1] == MODEL
    assert captured["catalog"]["models"][0]["slug"] == MODEL
    assert not any(KEY in part for part in captured["cmd"])


def test_tool_free_codex_reads_the_catalog_from_its_real_path(monkeypatch, gateway, tmp_path):
    captured = {}

    def fake_run_process(cmd, *_args, **_kwargs):
        catalog = next(tmp_path.glob("*/magpie-models.json"))
        captured.update(configs=options(cmd, "-c"), catalog=str(catalog))
        (catalog.parent / "output.json").write_text(json.dumps(STUB))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(harnesses, "_run_process", fake_run_process)
    CodexHarness(timeout_seconds=5, model_provider="magpie").run(
        prompt="Draft.",
        schema=SCHEMA,
        repo_dir=str(tmp_path),
        model=MODEL,
        thinking_effort="high",
        env={**ENV, "HOME": str(tmp_path)},
        allow_tools=False,
    )

    assert f"model_catalog_json={json.dumps(captured['catalog'])}" in captured["configs"]


def test_codex_resume_keeps_the_gateway_and_catalog(monkeypatch, gateway, docker_job):
    commands = []

    def fake_run_process(cmd, *_args, **_kwargs):
        commands.append(cmd)
        directory = next(docker_job.home.glob("*/magpie-models.json")).parent
        if len(commands) == 1:
            (directory / "output.json").write_text("not json")
        else:
            for output in options(cmd, "-o"):
                (directory / Path(output).name).write_text(json.dumps(STUB))
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"type": "thread.started", "thread_id": "thread-1"}), stderr=""
        )

    monkeypatch.setattr(harnesses, "_run_process", fake_run_process)
    result = CodexHarness(timeout_seconds=5, model_provider="magpie").run(
        prompt="Scan.",
        schema=SCHEMA,
        repo_dir=str(docker_job.repo),
        model=MODEL,
        thinking_effort="max",
        env=docker_job.env,
    )

    assert result.payload == STUB
    assert len(commands) == 2
    assert "resume" in commands[1]
    gateway_options = [
        [value for value in options(command, "-c") if "magpie" in value or value.startswith("web_search")]
        for command in commands
    ]
    assert gateway_options[0] == gateway_options[1]
    assert len(gateway_options[0]) == 7
    assert len(gateway) == 1


def test_claude_code_is_pointed_at_the_gateway_root(monkeypatch, gateway, docker_job):
    captured = {}

    def fake_run_process(cmd, *_args, env, **_kwargs):
        captured.update(cmd=cmd, env=env)
        event = {"type": "result", "subtype": "success", "structured_output": STUB}
        return SimpleNamespace(returncode=0, stdout=json.dumps(event), stderr="")

    monkeypatch.setattr(harnesses, "_run_process", fake_run_process)
    result = ClaudeHarness(timeout_seconds=5, model_provider="magpie").run(
        prompt="Scan.",
        schema=SCHEMA,
        repo_dir=str(docker_job.repo),
        model=MODEL,
        thinking_effort="max",
        env={**docker_job.env, "MAGPIE_BASE_URL": "http://host.docker.internal:3425/v1"},
    )

    env = captured["env"]
    assert result.payload == STUB
    assert env["ANTHROPIC_BASE_URL"] == "http://host.docker.internal:3425"
    assert env["ANTHROPIC_AUTH_TOKEN"] == KEY
    assert env["ANTHROPIC_API_KEY"] == ""
    assert {env[key] for key in harnesses.CLAUDE_OPENROUTER_MODEL_ENV_KEYS} == {MODEL}
    command = captured["cmd"]
    assert options(command, "--model") == [MODEL]
    assert options(command, "--effort") == ["max"]
    assert options(command, "--output-format") == ["stream-json"]
    assert json.loads(options(command, "--settings")[0])["availableModels"] == [MODEL]
    assert options(command, "--add-host") == ["host.docker.internal:host-gateway"]
    assert not any(KEY in part for part in command)


@pytest.mark.parametrize(
    "change,code",
    [({"MAGPIE_API_KEY": ""}, "auth_failed"), ({"MAGPIE_BASE_URL": "gateway:3425"}, "configuration_error")],
)
def test_claude_code_never_falls_back_to_anthropic(monkeypatch, docker_job, change, code):
    monkeypatch.setattr(harnesses, "_run_process", lambda *_args, **_kwargs: pytest.fail("started the CLI"))

    with pytest.raises(HarnessError) as error:
        ClaudeHarness(timeout_seconds=5, model_provider="magpie").run(
            prompt="Scan.",
            schema=SCHEMA,
            repo_dir=str(docker_job.repo),
            model=MODEL,
            thinking_effort="max",
            env={**docker_job.env, "ANTHROPIC_API_KEY": "other-provider", **change},
        )

    assert error.value.code == code


def test_opencode_gets_a_custom_provider_with_the_model_limits(monkeypatch, gateway, docker_job):
    captured = {}

    def fake_run_process(cmd, *_args, env, **_kwargs):
        config = docker_job.home / ".config" / "opencode" / "opencode.json"
        captured.update(cmd=cmd, config=json.loads(config.read_text()))
        part = {"type": "text", "text": json.dumps(STUB)}
        event = {"type": "text", "timestamp": 1, "sessionID": "ses_1", "part": part}
        return SimpleNamespace(returncode=0, stdout=json.dumps(event), stderr="")

    monkeypatch.setattr(harnesses, "_run_process", fake_run_process)
    result = OpenCodeHarness(timeout_seconds=5, model_provider="magpie").run(
        prompt="Scan.",
        schema=SCHEMA,
        repo_dir=str(docker_job.repo),
        model=MODEL,
        thinking_effort="max",
        env=docker_job.env,
    )

    assert result.payload == STUB
    assert options(captured["cmd"], "--model") == [f"magpie/{MODEL}#max"]
    provider = captured["config"]["providers"]["magpie"]
    assert provider["env"] == ["MAGPIE_API_KEY"]
    assert provider["package"] == "aisdk:@ai-sdk/openai-compatible"
    assert provider["settings"] == {"baseURL": "http://host.docker.internal:3425/v1"}
    assert provider["models"][MODEL]["limit"] == {"context": 1_048_576, "output": 393_216}
    assert provider["models"][MODEL]["capabilities"]["reasoning"] == {"supported": True, "effort": ["max"]}
    assert KEY not in json.dumps(captured["config"])
    assert not any(KEY in part for part in captured["cmd"])


@pytest.mark.parametrize(
    "harness_class,output",
    [
        (
            ClaudeHarness,
            {"type": "result", "is_error": True, "api_error_status": 402, "result": "API Error: 402 Vendor: No money"},
        ),
        (
            CodexHarness,
            {"type": "error", "message": "unexpected status 402 Payment Required: Vendor: Insufficient Balance"},
        ),
    ],
)
def test_an_empty_vendor_balance_is_reported_as_a_quota_problem(
    monkeypatch, gateway, docker_job, harness_class, output
):
    def fake_run(cmd, **_kwargs):
        # The job network is created and removed with the same function.
        failed = cmd[1] == "run"
        return SimpleNamespace(returncode=int(failed), stdout=json.dumps(output) if failed else "", stderr="")

    monkeypatch.setattr(harnesses.subprocess, "run", fake_run)

    with pytest.raises(HarnessError) as error:
        harness_class(timeout_seconds=5, model_provider="magpie").run(
            prompt="Scan.",
            schema=SCHEMA,
            repo_dir=str(docker_job.repo),
            model=MODEL,
            thinking_effort="max",
            env=docker_job.env,
        )

    assert error.value.code == "quota_exceeded"
    assert error.value.retryable is False


@pytest.mark.parametrize("harness_class", [ClaudeHarness, CodexHarness, OpenCodeHarness])
def test_a_gateway_failure_stops_the_job_before_the_cli_starts(monkeypatch, docker_job, harness_class):
    monkeypatch.setattr(magpie, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(URLError("refused")))
    monkeypatch.setattr(harnesses, "_run_process", lambda *_args, **_kwargs: pytest.fail("started the CLI"))

    with pytest.raises(HarnessError) as error:
        harness_class(timeout_seconds=5, model_provider="magpie").run(
            prompt="Scan.",
            schema=SCHEMA,
            repo_dir=str(docker_job.repo),
            model=MODEL,
            thinking_effort="max",
            env=docker_job.env,
        )

    assert error.value.code == "network_error"
    assert KEY not in str(error.value)
