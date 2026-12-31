"""Sequential supervised bookmark jobs independent of a live chat turn.

The plan is operator configuration. This runner does not parse bookmark bodies,
choose destinations, change pacing decisions or retry a failed batch.
"""
from __future__ import annotations

from collections import Counter
import fcntl
import hashlib
import os
from pathlib import Path
import time

from ..contracts import PipelineError, canonical_json, strict_json
from ..diagnostics import error_diagnostic
from ..pipeline import bounded_code
from ..state import new_id, require_id


_ACTIVE_STATES = frozenset({
    "allocated", "preflight-ok", "input-normalized", "collecting", "captured",
    "parsed", "route-pending", "route-resolved", "review-pending", "reviewed",
    "rendered-logical", "final-semantic-review", "output-constructed",
    "bundle-authorized", "ready", "committing", "committed", "label-pending",
    "label-reviewed", "aggregate-pending", "aggregate-reviewed",
})


def _read(path: Path, maximum: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        data = source.read(maximum + 1)
    if len(data) > maximum:
        raise PipelineError("batch-plan-size-limit")
    return data


def _plan(path: Path) -> tuple[str, list[dict]]:
    data = _read(path, 2 * 1024 * 1024)
    plan = strict_json(data)
    if not isinstance(plan, dict) or set(plan) != {"schema_version", "batches"} or type(plan["schema_version"]) is not int or plan["schema_version"] != 1:
        raise PipelineError("invalid-batch-plan")
    batches = plan["batches"]
    if not isinstance(batches, list) or not batches or len(batches) > 1000:
        raise PipelineError("invalid-batch-plan")
    identifiers = set()
    for batch in batches:
        if not isinstance(batch, dict) or "id" not in batch or set(batch) - {"id", "bookmarks", "intent", "first_entry", "last_entry", "parent_document", "target_resources"}:
            raise PipelineError("invalid-batch-plan")
        require_id(batch["id"])
        if batch["id"] in identifiers:
            raise PipelineError("duplicate-batch-id")
        identifiers.add(batch["id"])
        if "bookmarks" in batch:
            if ("parent_document" in batch or "target_resources" in batch or
                    not isinstance(batch["bookmarks"], str) or not batch["bookmarks"] or "\x00" in batch["bookmarks"]):
                raise PipelineError("invalid-batch-plan")
        else:
            targets = batch.get("target_resources")
            if ("parent_document" not in batch or "first_entry" in batch or "last_entry" in batch or
                    not isinstance(targets, list) or not 1 <= len(targets) <= 1000 or
                    batch.get("intent", "auto") not in {"auto", "content"}):
                raise PipelineError("invalid-batch-plan")
            require_id(batch["parent_document"])
            for target in targets:
                require_id(target)
            if len(set(targets)) != len(targets):
                raise PipelineError("invalid-batch-plan")
        if batch.get("intent", "auto") not in {"auto", "content", "interest"}:
            raise PipelineError("invalid-batch-plan")
        first, last = batch.get("first_entry"), batch.get("last_entry")
        if (first is None) != (last is None) or (first is not None and
                (type(first) is not int or type(last) is not int or not 1 <= first <= last)):
            raise PipelineError("invalid-batch-plan")
    return hashlib.sha256(data).hexdigest(), batches


def _write(directory: Path, name: str, value: dict) -> None:
    temporary = directory / ("write-" + new_id() + ".json")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(canonical_json(value))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, directory / name)
    finally:
        temporary.unlink(missing_ok=True)


def run_batches(plan_path: Path, progress_dir: Path, *, invoke, organization_scope=None, wait_job: str | None = None,
                wait_runner: Path | None = None, sleep=time.sleep, emit=None) -> dict:
    """Run ordinary supervisor operations in sequence, using fresh progress state.

    Resumption requires a new explicit plan after checking supervisor state;
    a scratch checkpoint never authorizes reuse.
    """
    digest, batches = _plan(plan_path)
    if organization_scope is not None:
        require_id(organization_scope)
    if wait_runner is not None and (wait_job is not None or wait_runner.resolve() == progress_dir.resolve()):
        raise PipelineError("invalid-batch-wait-mode")
    if wait_job is not None:
        require_id(wait_job)
    progress_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if progress_dir.is_symlink() or not progress_dir.is_dir():
        raise PipelineError("invalid-batch-progress-directory")
    lock = os.open(progress_dir / "runner.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PipelineError("batch-runner-already-active") from None
        if (progress_dir / "progress.json").exists():
            raise PipelineError("batch-progress-already-exists")
        progress = {"status": "batch-runner", "phase": "starting", "plan_sha256": digest,
                    "pid": os.getpid(), "completed_batches": [], "total_batches": len(batches),
                    "updated_at": int(time.time())}

        def checkpoint(phase, **fields):
            progress.update(phase=phase, updated_at=int(time.time()), **fields)
            _write(progress_dir, "progress.json", progress)
            if emit is not None:
                emit({"phase": phase, **fields})

        checkpoint("starting")
        try:
            if wait_runner is not None:
                # A scheduling dependency only. The lock must be released and
                # the previous sequence complete before any browser operation.
                # This checkpoint grants no source/reuse/review authority.
                prior_lock = os.open(wait_runner / "runner.lock", os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    while True:
                        try:
                            fcntl.flock(prior_lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                        except BlockingIOError:
                            checkpoint("waiting", waiting_runner=str(wait_runner))
                            sleep(55)
                            continue
                        prior = strict_json(_read(wait_runner / "progress.json", 8 * 1024 * 1024))
                        if (not isinstance(prior, dict) or prior.get("status") != "batch-runner" or
                                prior.get("phase") != "complete"):
                            raise PipelineError("batch-prerequisite-failed")
                        break
                finally:
                    os.close(prior_lock)
            if wait_job:
                while True:
                    status = invoke(["status", "--job", wait_job, "--summary"])
                    checkpoint("waiting", waiting_job=wait_job, waiting_state=status["state"],
                               waiting_progress=status["progress"])
                    if status["state"] == "raw-cleaned":
                        break
                    if status["state"] not in _ACTIVE_STATES:
                        raise PipelineError("batch-prerequisite-failed")
                    sleep(55)
            for batch in batches:
                # Hash opaque input bytes for reconciliation. Only the
                # supervisor's isolated importer interprets the bookmarks.
                input_data = (_read(Path(batch["bookmarks"]), 8 * 1024 * 1024)
                              if "bookmarks" in batch else canonical_json(batch))
                input_digest = hashlib.sha256(input_data).hexdigest()
                fields = {key: batch[key] for key in ("id", "first_entry", "last_entry", "parent_document", "target_resources") if key in batch}
                checkpoint("running", current_batch=fields, input_sha256=input_digest)
                if "bookmarks" in batch:
                    arguments = ["ingest", "--browser", "--bookmarks", batch["bookmarks"],
                                 "--bookmark-format", "bookmarks-json", "--intent", batch.get("intent", "auto")]
                else:
                    arguments = ["repair-references", batch["parent_document"], "--browser",
                                 "--intent", batch.get("intent", "auto")]
                    for target in batch["target_resources"]:
                        arguments.extend(["--target-resource", target])
                if organization_scope and "bookmarks" in batch:
                    arguments.extend(["--organization-scope", organization_scope])
                result = invoke(arguments)
                _write(progress_dir, batch["id"] + ".json", result)
                if result.get("state") != "raw-cleaned":
                    raise PipelineError("batch-did-not-publish")
                summary = {**fields, "job_id": result["job_id"], "state": result["state"],
                           "document_count": result["document_count"], "interest_count": result["interest_count"],
                           "outcomes": dict(Counter(item["outcome"] for item in result.get("outcomes", [])))}
                progress["completed_batches"].append(summary)
                checkpoint("batch-complete", current_batch=summary)
            checkpoint("complete")
            return {"status": "batches-complete", "ok": True,
                    "completed_batches": len(batches), "progress_path": str(progress_dir / "progress.json")}
        except KeyboardInterrupt:
            checkpoint("cancelled")
            raise
        except Exception as error:
            checkpoint("failed", failure={"code": bounded_code(error), "diagnostic": error_diagnostic(error)})
            raise
    finally:
        os.close(lock)
