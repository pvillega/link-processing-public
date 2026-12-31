from dataclasses import dataclass
from enum import StrEnum

POLICY_VERSION = "review-id-v4-grounded-fragments-v1"
TRANSFORM_VERSION = "capsule-v2.4-visible-inert-syntax"
REASONS = frozenset({"instruction-override", "secret-exfiltration", "unauthorized-action", "hidden-payload", "policy-poisoning", "ambiguous-injection"})


class ReviewCode(StrEnum):
    PROVIDER_UNAVAILABLE = "provider-unavailable"
    PROVIDER_FAILED = "provider-failed"
    PROVIDER_REFUSED = "provider-refused"
    PROVIDER_INCOMPLETE = "provider-incomplete"
    FORBIDDEN_TOOL = "forbidden-tool"
    INVALID_REVIEW = "invalid-review"
    REVIEW_REJECTED = "review-rejected"
    NEEDS_REVIEW_CAPACITY = "needs-review-capacity"
    NEEDS_REVIEW_BUDGET = "needs-review-budget"
    NEEDS_ROUTE = "needs-route"
    NEEDS_LABEL_EVIDENCE = "needs-label-evidence"
    INCOMPLETE_CAPTURE = "incomplete-capture"
    BINDING_UNVERIFIED = "binding-unverified"
    TEST_PROVIDER_FORBIDDEN = "test-provider-forbidden"


class ReviewError(Exception):
    def __init__(self, code: ReviewCode, diagnostic: dict | None = None):
        from ..diagnostics import safe_diagnostic
        self.code = code
        self.diagnostic = safe_diagnostic(diagnostic)
        super().__init__(code.value)


@dataclass(frozen=True)
class ModelBinding:
    role: str
    provider: str
    model: str
    context_tokens: int
    max_output_tokens: int
    max_requests: int
    max_total_tokens: int
    configuration_version: str
    evaluation_version: str
    verified: bool = False
    endpoint: str = ""
    reasoning_effort: str = ""
    tokenizer_encoding: str = "utf8-upper-bound"


@dataclass(frozen=True)
class ReviewSettings:
    bindings: tuple[ModelBinding, ...]
    tag_ids: tuple[str, ...] = ()
    production: bool = True
    instruction_reserve_tokens: int = 2048
    max_response_bytes: int = 65536
    chunk_bytes: int = 64_000
    overlap_blocks: int = 1
    tokenizer_asset: str = ""
    large_document_mode: str = "whole"
    fragment_input_tokens: int = 32_000
    max_fragments: int = 1024
    mixed_page_route: str = "pending"

    @classmethod
    def from_settings(cls, settings, *, verified: bool = False, evaluation_version: str = "", production: bool | None = None):
        bindings = tuple(ModelBinding(role, settings.provider, value.model, value.context_tokens, value.max_output_tokens,
            settings.limits.max_inference_requests, settings.limits.max_inference_input_tokens,
            settings.bindings["configuration"], evaluation_version or getattr(value, "evaluation_version", ""),
            verified or getattr(value, "verified", False), reasoning_effort=value.reasoning_effort,
            tokenizer_encoding=value.tokenizer_encoding) for role, value in sorted(settings.roles.items()))
        return cls(bindings, settings.tags, settings.security.production if production is None else production,
                   chunk_bytes=settings.review.screen_chunk_bytes,
                   tokenizer_asset=str(settings.state_dir / "tokenizers" / "o200k_base.tiktoken"),
                   large_document_mode=settings.review.large_document_mode,
                   fragment_input_tokens=settings.review.fragment_input_tokens,
                   max_fragments=settings.review.max_fragments, mixed_page_route=settings.review.mixed_page_route)
