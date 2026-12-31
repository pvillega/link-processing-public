"""Guest baseline entry point; capsules go only to the private broker pipe."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys

from ..config import load_settings
from ..contracts import canonical_json, strict_json
from ..evaluation import evaluate, save_baseline
from ..pipeline import bounded_code
from ..review.stdio_provider import StdioProvider
from ..security.preflight import run_preflight


def main():
    action = "evaluate"
    try:
        supplied = strict_json(sys.stdin.buffer.readline(65537), max_bytes=65536)
        action = supplied.get("action", "evaluate")
        config = Path("config/local.toml")
        text = config.read_text()
        # Preserve the installed configuration; a different binding needs an
        # explicit update rather than silently changing an existing baseline.
        settings = load_settings(config)
        if settings.roles and {key: asdict(value) for key, value in settings.roles.items()} != supplied["roles"]:
            raise ValueError("role-binding-changed")
        if not settings.roles:
            for name, role in supplied["roles"].items():
                if name not in {"economical", "capable", "frontier"}:
                    raise ValueError
                text += f"\n[roles.{name}]\n"
                for key, value in role.items():
                    text += key + " = " + json.dumps(value) + "\n"
            config.write_text(text)
        settings = load_settings(config)
        sys.stdout.buffer.write(canonical_json({"kind": "ready", "timeout_seconds": settings.review.provider_timeout_seconds}) + b"\n")
        sys.stdout.buffer.flush()
        if action == "evaluate":
            report = run_preflight(settings)
            if not report.ok:
                raise ValueError("isolation-failed")
            result = evaluate(settings, StdioProvider())
            save_baseline(settings.state_dir, result)
            result = {"status": "baseline-passed", "ok": True, **result}
        else:
            from ..cli import execute, parser
            if action not in {"current", "check-urls", "audit", "migrate-metadata", "ingest"}:
                raise ValueError("unsupported-archive-operation")
            if not (settings.state_dir / "state.sqlite3").is_file() or not (settings.state_dir / "approval.key").is_file():
                raise ValueError("archive-state-required")
            arguments = [action]
            if action == "ingest":
                arguments += ["--intent", "content"]
            if action in {"check-urls", "ingest"}:
                arguments += supplied["urls"]
            result = execute(parser().parse_args(arguments), provider_factory=lambda **_: StdioProvider())
    except Exception as error:
        from ..diagnostics import error_diagnostic
        result = {"status": "baseline-failed" if action == "evaluate" else "archive-operation-failed",
                  "ok": False, "code": bounded_code(error)}
        diagnostic = error_diagnostic(error)
        if diagnostic:
            result["diagnostic"] = diagnostic
    sys.stdout.buffer.write(canonical_json({"kind": "result", "result": result}) + b"\n")
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
