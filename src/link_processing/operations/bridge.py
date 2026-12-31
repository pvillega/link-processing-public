"""Bounded TCP tunnel activity, independent of Chrome readiness or page data."""
from __future__ import annotations
import socket
import threading
import time
from urllib.parse import urlsplit


class TunnelKeepalive:
    """Touch only a literal loopback transport; never perform Chrome operations.

    This cannot accept Chrome prompts, restore a tunnel or prove CDP health.
    The context owns and stops the thread even after cancellation.
    """
    def __init__(self, endpoint: str | None, *, interval=20.0, maximum=180, connect=None):
        parsed = urlsplit(endpoint or '')
        self.address = (parsed.hostname, parsed.port) if parsed.scheme in {'ws', 'wss', 'http', 'https'} and parsed.hostname in {'127.0.0.1', '::1'} and parsed.port else None
        self.interval, self.maximum = interval, maximum
        self.connect = connect or socket.create_connection
        self.stop = threading.Event()
        self.thread = None
        self.attempts = self.successes = 0
        self.last_success = None

    def _run(self):
        while self.attempts < self.maximum and not self.stop.is_set():
            self.attempts += 1
            try:
                with self.connect(self.address, timeout=1):
                    pass
                self.successes += 1
                self.last_success = time.monotonic()
            except OSError:
                pass
            if self.stop.wait(self.interval):
                break

    def __enter__(self):
        if self.address:
            self.thread = threading.Thread(target=self._run, name='links-tunnel-keepalive', daemon=True)
            self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)

    def operational(self):
        return {'kind': 'tcp-only', 'attempts': self.attempts, 'successes': self.successes,
                'last_success_age_seconds': round(time.monotonic() - self.last_success, 3) if self.last_success is not None else None,
                'chrome_readiness_checked': False}
