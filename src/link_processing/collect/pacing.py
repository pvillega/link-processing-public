"""Cross-process sequential pacing shared by HTTP and browser adapters."""
from __future__ import annotations
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import time
from typing import Callable, Iterator


class PacingStopped(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def retry_after_seconds(value: str | None, now: float) -> float | None:
    if value is None or len(value) > 128: return None
    try:
        if value.isascii() and value.isdigit(): return float(int(value))
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, dt.timestamp() - now)
    except (ValueError, OverflowError, TypeError): return None

@dataclass
class OperationFeedback:
    status: int | None = None
    retry_after: str | None = None
    challenge: bool = False
    operation_count: int | None = None


class PacingGate:
    def __init__(self, directory: Path, *, min_gap: float = .8, max_gap: float = 1.2, max_wait: float = 60, repeated_limit: int = 3, clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep, uniform: Callable[[float, float], float] = random.SystemRandom().uniform):
        if not 0 < min_gap <= max_gap <= 60 or not 1 <= max_wait <= 300 or not 1 <= repeated_limit <= 10: raise ValueError("invalid-pacing-policy")
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.directory.is_symlink(): raise ValueError("invalid-pacing-directory")
        self.min_gap, self.max_gap, self.max_wait, self.repeated_limit = min_gap, max_gap, max_wait, repeated_limit
        self.clock, self.sleep, self.uniform = clock, sleep, uniform

    @staticmethod
    def _key(platform, account):
        return hashlib.sha256((platform + "\x00" + account).encode()).hexdigest()

    def _read_state(self, key):
        try:
            fd = os.open(self.directory / (key + ".json"), os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as stream:
                raw = stream.read(4097)
            if len(raw) > 4096:
                raise ValueError()
            value = json.loads(raw)
            if (set(value) != {"next_at", "limits", "stopped", "count"}
                    or type(value["next_at"]) not in {float, int}
                    or type(value["limits"]) is not int or type(value["count"]) is not int
                    or value["stopped"] not in {None, "access-denied", "bot-challenge", "repeated-rate-limit", "retry-budget"}):
                raise ValueError()
            return value
        except FileNotFoundError:
            return {"next_at": 0.0, "limits": 0, "stopped": None, "count": 0}
        except (ValueError, OSError, TypeError):
            raise PacingStopped("invalid-pacing-state") from None

    def stopped_reason(self, platform, account):
        return self._read_state(self._key(platform, account))["stopped"]

    def resume_challenge(self, platform, account, *, expected_count):
        """Release only a just-verified challenge stop; never reset budgets."""
        key = self._key(platform, account)
        fd = os.open(self.directory / (key + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            state = self._read_state(key)
            if state["stopped"] != "bot-challenge" or type(expected_count) is not int or state["count"] != expected_count:
                raise PacingStopped("challenge-check-stale")
            state["stopped"] = None
            self._write_state(key, state)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def preserve_stop(self, platform, target_platform, account):
        """Copy an identified legacy stop to its site; never reset either key."""
        source = self._read_state(self._key(platform, account))
        if source["stopped"] is None:
            return
        key = self._key(target_platform, account)
        fd = os.open(self.directory / (key + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            target = self._read_state(key)
            target["stopped"] = target["stopped"] or source["stopped"]
            for field in ("next_at", "limits", "count"):
                target[field] = max(target[field], source[field])
            self._write_state(key, target)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _write_state(self, key, state):
        temporary = self.directory / (key + ".tmp")
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w") as out:
                json.dump(state, out, separators=(",", ":"), allow_nan=False)
                out.flush(); os.fsync(out.fileno())
            os.replace(temporary, self.directory / (key + ".json"))
        finally:
            try: temporary.unlink()
            except FileNotFoundError: pass

    @contextmanager
    def operation(self, platform: str, account: str = "public", *, inspect_challenge: bool = False) -> Iterator[OperationFeedback]:
        # Keys come from installed platform names/trusted account IDs, never source prose.
        key = self._key(platform, account)
        fd = os.open(self.directory / (key + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        feedback = OperationFeedback()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            state = self._read_state(key)
            if state["stopped"] and not (inspect_challenge and state["stopped"] == "bot-challenge"):
                raise PacingStopped(state["stopped"])
            delay = max(0.0, state["next_at"] - self.clock())
            if delay > self.max_wait: raise PacingStopped("retry-budget")
            if delay: self.sleep(delay)
            try:
                yield feedback
            finally:
                now = self.clock()
                gap = self.uniform(self.min_gap, self.max_gap)
                if not self.min_gap <= gap <= self.max_gap: raise ValueError("invalid-pacing-rng")
                state["count"] += 1
                feedback.operation_count = state["count"]
                if feedback.challenge: state["stopped"] = "bot-challenge"
                elif feedback.status in {401, 403}: state["stopped"] = "access-denied"
                elif feedback.status == 429:
                    state["limits"] += 1
                    wait = retry_after_seconds(feedback.retry_after, now)
                    gap = max(gap, 2 ** state["limits"], wait or 0)
                    if state["limits"] >= self.repeated_limit: state["stopped"] = "repeated-rate-limit"
                    elif gap > self.max_wait: state["stopped"] = "retry-budget"
                elif feedback.status is not None and feedback.status < 400: state["limits"] = 0
                state["next_at"] = now + gap
                self._write_state(key, state)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
