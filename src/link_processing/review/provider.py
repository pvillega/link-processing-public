"""Trusted transport contract; it provides no tools to the source-exposed model."""
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .policy import ModelBinding, ReviewCode, ReviewError


@dataclass(frozen=True)
class InferenceRequest:
    purpose: str
    binding: ModelBinding
    instructions: str
    data: bytes = field(repr=False)
    schema: dict = field(repr=False)
    max_output_tokens: int = 4096

    def responses_payload(self) -> dict:
        """Official Responses shape; adapters may require verified restrictions."""
        return {"model": self.binding.model, "instructions": self.instructions,
            "input": [{"role": "user", "content": [{"type": "input_text", "text": self.data.decode("utf-8")}]}],
            "tools": [], "tool_choice": "none", "store": False,
            "max_output_tokens": self.max_output_tokens,
            "text": {"format": {"type": "json_schema", "name": self.purpose, "strict": True, "schema": self.schema}}}


@dataclass(frozen=True)
class ProviderReply:
    data: bytes = field(repr=False)
    status: str = "completed"
    tool_call: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None


class Provider(Protocol):
    test_only: bool

    def complete(self, request: InferenceRequest) -> ProviderReply: ...


class UnavailableProvider:
    test_only = False

    def complete(self, request: InferenceRequest) -> ProviderReply:
        raise ReviewError(ReviewCode.PROVIDER_UNAVAILABLE)


class FakeProvider:
    """Fixture adapter. Its decisions can NEVER pass production authorization."""
    test_only = True

    def __init__(self, callback: Callable[[InferenceRequest], ProviderReply]):
        self.callback = callback
        self.requests: list[InferenceRequest] = []

    def complete(self, request: InferenceRequest) -> ProviderReply:
        self.requests.append(request)
        return self.callback(request)


class CodexSubscriptionProvider:
    """Placeholder selection, not a silent paid-API or ordinary-agent fallback.

    Root supplies a separately verified subscription transport. No credentials
    are discovered here and no `codex exec` agent is spawned as a reviewer.
    """
    test_only = False

    def __init__(self, transport: Callable[[InferenceRequest], ProviderReply] | None = None):
        self._transport = transport

    def complete(self, request: InferenceRequest) -> ProviderReply:
        if self._transport is None:
            raise ReviewError(ReviewCode.PROVIDER_UNAVAILABLE)
        return self._transport(request)
