import os
from pathlib import Path

from open_kritt_engine.provider_credentials import provider_environment, read_managed_provider_credentials


def test_a_fake_key_is_saved_only_in_the_store_of_its_own_test(monkeypatch, tmp_path_factory):
    store = Path(os.environ["OPEN_KRITT_PROVIDER_CREDENTIALS_PATH"])
    assert store.is_relative_to(tmp_path_factory.getbasetemp())
    assert read_managed_provider_credentials() == {}

    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-key")
    provider_environment()

    assert read_managed_provider_credentials() == {"openrouter": "fake-key"}
    assert store.is_file()


def test_the_running_stack_is_out_of_reach():
    assert "DATABASE_URL" not in os.environ
    assert "ENGINE_RUNTIME_CONFIG_PATH" not in os.environ
    assert os.environ["DOCKER_HOST"].startswith("unix:///nonexistent/")
