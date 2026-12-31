"""Ordinary-host job entry point, returning bounded operational results only."""
import argparse
import json

from ..config import load_settings
from .preflight import run_preflight


def main() -> int:
    parser = argparse.ArgumentParser(description="Host-side confinement verification")
    parser.add_argument("preflight", choices=["preflight"])
    parser.add_argument("--config", type=__import__("pathlib").Path)
    arguments = parser.parse_args()
    report = run_preflight(load_settings(arguments.config))
    print(json.dumps(report.operational(), sort_keys=True, separators=(",", ":")))
    return 0 if report.ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
