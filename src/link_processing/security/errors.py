from enum import StrEnum


class SecurityCode(StrEnum):
    OK = "ok"
    RUNTIME_UNCONFIGURED = "runtime-unconfigured"
    RUNTIME_INVALID = "runtime-invalid"
    ISOLATION_UNAVAILABLE = "isolation-unavailable"
    ISOLATION_FAILED = "isolation-failed"
    WORKER_FAILED = "worker-failed"
    INVALID_INPUT = "invalid-input"
    INVALID_OUTPUT = "invalid-output"
    OUTPUT_LIMIT = "output-limit"
    TIMEOUT = "timeout"
    PRODUCER_ACTIVE = "producer-active"
    IMMUTABILITY_FAILED = "immutability-failed"


class SecurityError(Exception):
    """A payload-free operational error. Never propagate a worker exception."""

    def __init__(self, code: SecurityCode):
        self.code = code
        super().__init__(code.value)
