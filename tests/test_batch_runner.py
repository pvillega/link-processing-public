import fcntl
import json

import pytest

from link_processing.contracts import PipelineError
from link_processing.operations.batch_runner import run_batches


def plan(tmp_path, count=2):
    batches = []
    for number in range(1, count + 1):
        bookmarks = tmp_path / f"bookmarks-{number}.json"
        bookmarks.write_text('{"schema_version":1,"bookmarks":[]}')
        batches.append({"id": f"batch-{number}", "bookmarks": str(bookmarks)})
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"schema_version": 1, "batches": batches}))
    return path


def published(job):
    return {"job_id": job, "state": "raw-cleaned", "document_count": 1,
            "interest_count": 0, "paths": [], "outcomes": [{"outcome": "captured"}]}


def test_waits_for_existing_job_then_runs_serial_browser_batches(tmp_path):
    calls, sleeps = [], []

    def invoke(arguments):
        calls.append(arguments)
        if arguments[0] == "status":
            return {"state": "collecting" if len(calls) == 1 else "raw-cleaned", "progress": {"roots": 1}}
        return published(f"job-{len(calls)}")

    directory = tmp_path / "progress"
    result = run_batches(plan(tmp_path), directory, invoke=invoke, wait_job="existing", sleep=sleeps.append)
    assert sleeps == [55]
    assert [call[0] for call in calls] == ["status", "status", "ingest", "ingest"]
    assert all("--browser" in call and "--bookmark-format" in call for call in calls[2:])
    assert result["completed_batches"] == 2
    progress = json.loads((directory / "progress.json").read_text())
    assert progress["phase"] == "complete"
    assert [item["job_id"] for item in progress["completed_batches"]] == ["job-3", "job-4"]


@pytest.mark.parametrize("failure", ["incomplete", "review-rejected", "operational-failed", "rate-limited"])
def test_failed_prerequisite_never_navigates(tmp_path, failure):
    calls = []

    def invoke(arguments):
        calls.append(arguments)
        return {"state": failure, "progress": {"roots": 1}}

    directory = tmp_path / "progress"
    with pytest.raises(PipelineError, match="batch-prerequisite-failed"):
        run_batches(plan(tmp_path), directory, invoke=invoke, wait_job="existing")
    assert len(calls) == 1 and calls[0][0] == "status"
    assert json.loads((directory / "progress.json").read_text())["phase"] == "failed"


def test_batch_failure_stops_without_retry_and_preserves_prior_result(tmp_path):
    calls = []

    def invoke(arguments):
        calls.append(arguments)
        if len(calls) == 2:
            raise PipelineError("provider-failed")
        return published("first-job")

    directory = tmp_path / "progress"
    with pytest.raises(PipelineError, match="provider-failed"):
        run_batches(plan(tmp_path, 3), directory, invoke=invoke)
    assert len(calls) == 2
    assert json.loads((directory / "batch-1.json").read_text())["job_id"] == "first-job"
    progress = json.loads((directory / "progress.json").read_text())
    assert progress["phase"] == "failed"
    assert progress["failure"]["code"] == "provider-failed"
    assert len(progress["completed_batches"]) == 1


def test_existing_progress_is_not_a_reuse_authorization(tmp_path):
    directory = tmp_path / "progress"
    directory.mkdir()
    (directory / "progress.json").write_text('{"phase":"complete"}')
    with pytest.raises(PipelineError, match="batch-progress-already-exists"):
        run_batches(plan(tmp_path), directory, invoke=lambda _: pytest.fail("must not navigate"))


@pytest.mark.parametrize("prior_phase", ["running", "complete"])
def test_waits_for_entire_runner_lock_before_any_browser_work(tmp_path, prior_phase):
    prior = tmp_path / "prior"
    prior.mkdir()
    checkpoint = prior / "progress.json"
    checkpoint.write_text(json.dumps({"status": "batch-runner", "phase": prior_phase}))
    calls, sleeps = [], []
    with (prior / "runner.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def release(seconds):
            assert not calls
            sleeps.append(seconds)
            checkpoint.write_text('{"status":"batch-runner","phase":"complete"}')
            fcntl.flock(lock, fcntl.LOCK_UN)

        result = run_batches(plan(tmp_path), tmp_path / "next", wait_runner=prior,
            sleep=release, invoke=lambda arguments: calls.append(arguments) or published("next-job"))
    assert sleeps == [55]
    assert [arguments[0] for arguments in calls] == ["ingest", "ingest"]
    assert result["completed_batches"] == 2


@pytest.mark.parametrize("prior_progress", [
    {"status": "batch-runner", "phase": "running"},
    {"status": "batch-runner", "phase": "failed"},
    {"status": "batch-runner", "phase": "cancelled"},
    {"status": "other", "phase": "complete"},
    [],
])
def test_stopped_or_invalid_prior_runner_never_starts_browser_work(tmp_path, prior_progress):
    prior = tmp_path / "prior"
    prior.mkdir()
    (prior / "runner.lock").touch()
    (prior / "progress.json").write_text(json.dumps(prior_progress))
    with pytest.raises(PipelineError, match="batch-prerequisite-failed"):
        run_batches(plan(tmp_path), tmp_path / "next", wait_runner=prior,
            invoke=lambda _: pytest.fail("must not navigate"))
    assert json.loads((tmp_path / "next" / "progress.json").read_text())["phase"] == "failed"


def test_rejects_self_wait_and_conflicting_prerequisites(tmp_path):
    path = plan(tmp_path)
    directory = tmp_path / "progress"
    for arguments in ({"wait_runner": directory}, {"wait_runner": tmp_path / "prior", "wait_job": "job"}):
        with pytest.raises(PipelineError, match="invalid-batch-wait-mode"):
            run_batches(path, directory, invoke=lambda _: pytest.fail("must not navigate"), **arguments)


def test_reference_plan_calls_only_targeted_repair_without_promoting_urls(tmp_path):
    path = tmp_path / "reference-plan.json"
    path.write_text(json.dumps({"schema_version": 1, "batches": [
        {"id": "repair-1", "parent_document": "parent", "target_resources": ["child-1", "child-2"],
         "intent": "content"}]}))
    calls = []
    def invoke(arguments):
        calls.append(arguments)
        return published("repair-job")
    run_batches(path, tmp_path / "progress", invoke=invoke)
    assert calls == [["repair-references", "parent", "--browser", "--intent", "content",
                      "--target-resource", "child-1", "--target-resource", "child-2"]]


@pytest.mark.parametrize("batch", [
    {"id": "repair", "parent_document": "parent"},
    {"id": "repair", "parent_document": "parent", "target_resources": []},
    {"id": "repair", "parent_document": "parent", "target_resources": ["child", "child"]},
    {"id": "repair", "parent_document": "parent", "target_resources": ["child"], "intent": "interest"},
    {"id": "repair", "parent_document": "parent", "target_resources": ["child"], "bookmarks": "input.json"},
])
def test_ambiguous_reference_plans_never_navigate(tmp_path, batch):
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps({"schema_version": 1, "batches": [batch]}))
    with pytest.raises(PipelineError, match="invalid-batch-plan"):
        run_batches(path, tmp_path / "progress", invoke=lambda _: pytest.fail("must not navigate"))
