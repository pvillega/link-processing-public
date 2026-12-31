"""Maintained benchmark CLIs account for installed algorithms without networking."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


BENCHMARKS = Path(__file__).resolve().parents[1] / "scripts" / "benchmarks"


def run_benchmark(name, *arguments):
    # Enforce offline execution in the test process; algorithm code is unmodified.
    wrapper = """
import runpy, socket, sys
from pathlib import Path
def denied(*args, **kwargs):
    raise AssertionError('benchmark attempted network access')
socket.socket.connect = denied
socket.socket.connect_ex = denied
socket.create_connection = denied
sys.path.insert(0, str(Path(sys.argv[1]).parent))
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
    result = subprocess.run([sys.executable, "-c", wrapper, str(BENCHMARKS / name), *arguments],
                            capture_output=True, text=True, timeout=30)
    assert not result.stderr, result.stderr
    return result.returncode, [json.loads(line) for line in result.stdout.splitlines()]


def test_screen_cli_measures_real_requests_and_bounded_tiny_block_coverage():
    code, rows = run_benchmark("screen-chunks.py", "--body-bytes", "128000", "--tiny-blocks", "129",
                               "--chunk-bytes", "64000")
    assert code == 0 and len(rows) == 2
    body, tiny = rows
    assert body["requests"]["requests_by_purpose"] == {"screen": 3, "final_review": 1}
    assert body["screen_requests"]["request_count"] == body["window_count"] == 3
    assert tiny["window_count"] == 2 and tiny["coverage"]["max_core_blocks"] == 128
    assert tiny["coverage"]["core_blocks"] == 129
    assert tiny["coverage"]["overlap_block_occurrences"] == 2
    for row in rows:
        assert row["test_only"] and row["model_requests"] == 0
        assert row["independent_final_exact_source"]
        assert row["coverage"]["exact_text_coverage"] and row["coverage"]["exact_overlap"]


def test_caption_cli_preserves_fields_and_plans_full_independent_passes_deterministically():
    arguments = ("--cues", "140", "--fragment-input-tokens", "32000")
    code, rows = run_benchmark("hls-fragments.py", *arguments)
    other_code, repeated = run_benchmark("hls-fragments.py", *arguments)
    assert code == other_code == 0 and len(rows) == len(repeated) == 1
    row = rows[0]
    assert row["cue_fields_exact"] and row["projection_text_exact"]
    assert row["block_kinds"]["caption"] == row["cue_count"] == 140
    assert row["caption_evidence_bytes"] > row["cue_payload_bytes"]
    assert row["model_requests"] == 0
    assert row["capacity_basis"] == "synthetic-binding-utf8-upper-bound"
    assert not row["supplementary_join_included"]
    for stage in ("screen_plan", "final_plan"):
        plan = row[stage]
        assert plan["window_count"] > 1
        assert plan["coverage"]["core_blocks"] == row["normalized_blocks"]
        assert plan["coverage"]["exact_text_coverage"] and plan["coverage"]["exact_overlap"]
        assert plan["data_bytes_total"] > 0 and plan["schema_bytes_max"] > 0
    assert row["planned_fragment_pass_requests"] == row["screen_plan"]["window_count"] + row["final_plan"]["window_count"]
    for result in (row, repeated[0]):
        assert result.pop("elapsed_seconds") > 0
    assert row == repeated[0]


@pytest.mark.parametrize("name,arguments", [
    ("screen-chunks.py", ("--body-bytes", "16000", "--tiny-blocks", "1", "--chunk-bytes", "100")),
    ("hls-fragments.py", ("--cues", "140", "--max-fragments", "1")),
])
def test_capacity_failures_are_machine_readable_and_exit_nonzero(name, arguments):
    code, rows = run_benchmark(name, *arguments)
    assert code == 1
    failure = next(row for row in rows if row["status"] == "capacity-error")
    assert failure["error_code"] == "needs-review-capacity" and failure["model_requests"] == 0


@pytest.mark.parametrize("name,arguments", [
    ("screen-chunks.py", ("--body-bytes", "4000001")),
    ("screen-chunks.py", ("--tiny-blocks", "10001")),
    ("screen-chunks.py", ("--chunk-bytes", "1000001")),
    ("screen-chunks.py", ("--body-bytes", *(["4000000"] * 5))),
    ("screen-chunks.py", ("--body-bytes", "1", "--chunk-bytes", *(["1"] * 17))),
    ("hls-fragments.py", ("--cues", "10001")),
    ("hls-fragments.py", ("--fragment-input-tokens", "1000001")),
    ("hls-fragments.py", ("--max-fragments", "1025")),
    ("hls-fragments.py", ("--cues", "10000", "10000", "1")),
    ("hls-fragments.py", ("--fragment-input-tokens", *(["1"] * 17))),
])
def test_cli_rejects_unbounded_allocations_before_fixture_generation(name, arguments):
    result = subprocess.run([sys.executable, str(BENCHMARKS / name), *arguments],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 2 and not result.stdout
    assert "error:" in result.stderr
