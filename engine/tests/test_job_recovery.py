"""Interrupted work must close its records so a scan can always continue."""

from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest

from open_kritt_engine import post_processing as post_processing_module
from open_kritt_engine import worker as worker_module
from open_kritt_engine.account_activity import AccountInactiveError
from open_kritt_engine.db import QUOTA_RETRY_MAX_SECONDS, RATE_LIMIT_RETRY_MAX_SECONDS, Database
from open_kritt_engine.models import Job, State, Step
from open_kritt_engine.post_processing import PostProcessor, PostProcessRateLimited
from open_kritt_engine.worker import StepExecutionError, Worker


def scan(status="running"):
    return {
        "id": 7,
        "workflow_id": 3,
        "repo_full": "owner/repo",
        "repo_kind": "remote",
        "commit_sha": "abc123",
        "repo_scope": "all",
        "configuration": {},
        "model": "test-model",
        "model_provider": "codex",
        "harness": "codex",
        "thinking_effort": "medium",
        "status": status,
    }


class RecordingDatabase:
    def __init__(self, status):
        self.scan = scan(status)
        self.rows = {}

    @contextmanager
    def connect(self):
        yield SimpleNamespace(commit=lambda: None)

    def load_scan(self, _conn, _scan_id):
        return dict(self.scan)

    def claim_step_metadata(self, _conn, **kwargs):
        self.rows[1] = {"status": "running", **kwargs}
        return 1

    def claim_post_process_metadata(self, _conn, **kwargs):
        self.rows[1] = {"status": "running", **kwargs}
        return 1

    def update_metadata(self, _conn, metadata_id, **kwargs):
        self.rows[metadata_id].update(kwargs)

    update_post_process_metadata = update_metadata

    def count_running_post_process(self, _conn, _scan_id, _kind=None):
        return 0

    def load_vulnerabilities(self, _conn, _scan_id):
        return [{"id": 11, "json_answer": {"summary": "Unsafe call"}, "dedupe_is_canonical": None}]

    def next_post_process_batch_index(self, _conn, _scan_id, _kind):
        return 1


def prepared_workspace(tmp_path):
    return SimpleNamespace(
        workspace=SimpleNamespace(env={}),
        repo_dir=str(tmp_path),
        checked_out_commit="abc123",
        layout="",
        manifest_json="{}",
        manifest={},
    )


@pytest.mark.parametrize("error", [AccountInactiveError("The selected account is inactive."), OSError("no space left")])
def test_unexpected_error_before_the_model_call_closes_the_step_record(monkeypatch, tmp_path, error):
    database = RecordingDatabase("running")
    worker = Worker.__new__(Worker)
    worker.db = database
    worker.config = SimpleNamespace(data_dir=str(tmp_path), github_token=None)
    worker.workspace_setup_slots = nullcontext()
    worker.runtime_retry_count = lambda: 2
    worker.runtime_cyber_safety_retry_count = lambda: 0
    worker._new_scan_container_allowed = lambda _scan_id: True
    for name, replacement in {
        "prepare_dependency_workspace": lambda **_kwargs: prepared_workspace(tmp_path),
        "image_workspace_enabled": lambda **_kwargs: False,
        "cleanup_workspace": lambda _workspace: None,
    }.items():
        monkeypatch.setattr(worker_module, name, replacement)

    @contextmanager
    def lease(*_args, **_kwargs):
        raise error
        yield

    monkeypatch.setattr(worker_module, "provider_account_lease", lease)
    job = Job(
        step=Step(
            id=1,
            content="Analyze",
            output_format='{"value":"string"}',
            name="step",
            depth=0,
            multi_output=False,
            is_last_step=False,
            output_table=None,
            order=0,
        ),
        state=State(prev_id=0, prev_table=None, repeat_run=1, context={}),
    )

    with pytest.raises(StepExecutionError, match=str(error)):
        worker.execute_job(scan=scan(), workflow_id=3, job=job, harness=object())

    assert database.rows[1]["status"] == "failed"
    assert database.rows[1]["phase"] == "failed"
    assert str(error) in database.rows[1]["error"]


def post_processor(monkeypatch, tmp_path, database, status_after_wait):
    monkeypatch.setattr(
        post_processing_module, "prepare_dependency_workspace", lambda **_kwargs: prepared_workspace(tmp_path)
    )
    monkeypatch.setattr(post_processing_module, "image_workspace_enabled", lambda **_kwargs: False)
    monkeypatch.setattr(post_processing_module, "cleanup_workspace", lambda _workspace: None)

    @contextmanager
    def lease(*_args, **_kwargs):
        database.scan["status"] = status_after_wait
        yield

    monkeypatch.setattr(post_processing_module, "provider_account_lease", lease)
    return PostProcessor(SimpleNamespace(data_dir=str(tmp_path), github_token=None), database)


@pytest.mark.parametrize("status", ["paused", "stopped"])
def test_stopped_scan_does_not_start_a_paid_post_processing_call(monkeypatch, tmp_path, status):
    database = RecordingDatabase("post_processing")
    processor = post_processor(monkeypatch, tmp_path, database, status)
    calls = []
    harness = SimpleNamespace(run=lambda **kwargs: calls.append(kwargs))

    assert processor._run_next_dedupe_batch(database.scan, harness) is True

    assert calls == []
    assert database.rows[1]["status"] == "interrupted"
    assert database.rows[1]["phase"] == "interrupted"


def test_supplemental_post_script_still_runs_on_a_finished_scan(monkeypatch, tmp_path):
    database = RecordingDatabase("completed")
    database.rows[1] = {}
    processor = post_processor(monkeypatch, tmp_path, database, "completed")
    result = SimpleNamespace(payload={"ok": True}, usage=None, codex_session_id=None)

    payload, *_rest = processor._run_harness_with_retries(
        metadata_id=1,
        scan=scan("completed"),
        harness=SimpleNamespace(run=lambda **_kwargs: result),
        prompt="Explain the finding.",
        schema={},
        validator=lambda _payload: None,
        kind="supplemental_post_script",
    )

    assert payload == {"ok": True}


@pytest.mark.parametrize(
    ("limit_kind", "maximum"),
    [("account_quota_limited", QUOTA_RETRY_MAX_SECONDS), ("rate_limited", RATE_LIMIT_RETRY_MAX_SECONDS)],
)
def test_supplemental_retry_never_waits_for_a_distant_quota_reset(monkeypatch, tmp_path, limit_kind, maximum):
    deferred = []
    database = SimpleNamespace(
        connect=lambda: nullcontext(SimpleNamespace(commit=lambda: None)),
        claim_supplemental_post_script_target=lambda _conn: {
            "target": {"id": 91},
            "scan": scan("completed"),
            "run": {"id": 41, "post_script_name": "Report", "post_script_content": "Explain"},
        },
        create_supplemental_post_process_metadata=lambda _conn, **_kwargs: 77,
        defer_supplemental_post_script_target=lambda _conn, **kwargs: deferred.append(kwargs),
    )

    def rate_limited(*_args, **_kwargs):
        raise PostProcessRateLimited("limited", retry_after_seconds=3 * 24 * 60 * 60, limit_kind=limit_kind)

    worker = Worker.__new__(Worker)
    worker.db = database
    worker.config = SimpleNamespace(poll_seconds=1, data_dir=str(tmp_path))
    worker._worker_can_pick_job = lambda _worker_id: True
    worker._memory_allows_new_runner = lambda: True
    worker._new_scan_container_allowed = lambda _scan_id: True
    worker._harness_for_model_selection = lambda _selection: object()
    worker._schedule_post_task_cleanup = lambda: None
    worker.post_processor = SimpleNamespace(process_supplemental_post_script_target=rate_limited)

    assert worker.run_supplemental_post_script_once() is True

    assert deferred[0]["retry_after_seconds"] == maximum


def test_failed_batch_keeps_its_index_so_a_retry_uses_no_new_job_slot():
    queries = []

    def execute(query, params):
        queries.append((query, params))
        return SimpleNamespace(fetchone=lambda: {"batch_index": 3})

    index = Database("").next_post_process_batch_index(SimpleNamespace(execute=execute), 7, "dedupe")

    assert index == 3
    assert "status = 'completed'" in queries[0][0]
    assert queries[0][1] == (7, "dedupe")
