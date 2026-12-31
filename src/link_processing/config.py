"""Trusted, versioned configuration. Capture data cannot change these settings."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
import tomllib
from typing import Any

from .contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from .collect.reference_policy import DEFAULT_HOSTS, ReferencePolicy


@dataclass(frozen=True)
class SecuritySettings:
    runtime_manifest: Path | None = None
    bubblewrap: Path = Path("/usr/bin/bwrap")
    max_input_bytes: int = 32 * 1024 * 1024
    max_output_bytes: int = 64 * 1024 * 1024
    timeout_seconds: int = 90
    memory_bytes: int = 1024 * 1024 * 1024
    cpu_seconds: int = 60
    process_limit: int = 64
    production: bool = True


@dataclass(frozen=True)
class ModelRole:
    model: str
    reasoning_effort: str = "low"
    context_tokens: int = 128_000
    max_output_tokens: int = 12_000
    tokenizer_encoding: str = "utf8-upper-bound"


@dataclass(frozen=True)
class Limits:
    max_roots: int = 1000
    max_references_per_root: int = 64
    max_documents: int = 5000
    max_capture_bytes: int = 32 * 1024 * 1024
    max_media_bytes: int = 100 * 1024 * 1024
    max_media_per_document: int = 32  # Attachment acquisition attempts, after routing.
    max_redirects: int = 8
    max_parts: int = 256
    part_bytes: int = 250_000
    max_requests: int = 10_000
    max_inference_requests: int = 20_000
    max_inference_input_tokens: int = 20_000_000
    quarantine_ttl_seconds: int = 86_400


@dataclass(frozen=True)
class BrowserSettings:
    mode: str = "personal-bridge"
    endpoint: str | None = None
    session: str = "link-processing"
    normal_site_traffic_accepted: bool = True
    allow_authenticated: bool = True


@dataclass(frozen=True)
class ReviewOptions:
    mixed_page_route: str = "pending"
    large_document_mode: str = "whole"
    screen_chunk_bytes: int = 64_000
    fragment_input_tokens: int = 32_000
    max_fragments: int = 1024
    provider_timeout_seconds: int = 90


@dataclass(frozen=True)
class Settings:
    project_root: Path
    state_dir: Path
    security: SecuritySettings = field(default_factory=SecuritySettings)
    limits: Limits = field(default_factory=Limits)
    browser: BrowserSettings = field(default_factory=BrowserSettings)
    roles: dict[str, ModelRole] = field(default_factory=dict)
    provider: str = "codex-subscription"
    tags: tuple[str, ...] = ("ai", "ai-orchestrators", "marketing", "business", "software", "security", "education", "science", "technology", "design", "productivity", "finance", "health", "food", "culture")
    policy_version: str = "2"
    redirect_allowed_hosts: tuple[str, ...] = ()
    review: ReviewOptions = field(default_factory=ReviewOptions)

    reference_hosts: tuple[str, ...] = DEFAULT_HOSTS
    mastodon_hosts: tuple[str, ...] = ()

    @property
    def reference_policy(self):
        return ReferencePolicy(self.reference_hosts, self.mastodon_hosts)

    @property
    def bindings(self) -> dict[str, str]:
        value = asdict(self)
        value["project_root"] = str(self.project_root)
        value["state_dir"] = str(self.state_dir)
        value["security"]["runtime_manifest"] = str(self.security.runtime_manifest) if self.security.runtime_manifest else None
        value["security"]["bubblewrap"] = str(self.security.bubblewrap)
        return {"policy": self.policy_version, "configuration": sha256_bytes(canonical_json(value)), "schema": "2"}


def _table(value: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - allowed:
        raise PipelineError("invalid-config")
    return value


def _positive_ints(table: dict[str, Any], *, maximum: int = 10**12) -> None:
    if any(type(value) is not int or value <= 0 or value > maximum for value in table.values()):
        raise PipelineError("invalid-config-limit")


def discover_roles(cache_path: Path | None = None) -> dict[str, ModelRole]:
    """Resolve roles from the current Codex catalog, never family-name constants."""
    cache_path = cache_path or Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "models_cache.json"
    try:
        cache = strict_json(cache_path.read_bytes(), max_bytes=20 * 1024 * 1024)
        models = [item for item in cache["models"] if item.get("visibility") == "list" and isinstance(item.get("slug"), str)]
        models.sort(key=lambda item: item.get("priority", 1000))
    except (OSError, KeyError, TypeError, PipelineError):
        return {}
    if not models:
        return {}
    predicates = {
        "economical": lambda d: "affordable" in d or "efficient" in d,
        "capable": lambda d: "workhorse" in d or "everyday" in d,
        "frontier": lambda d: "frontier" in d or "most demanding" in d,
    }
    roles: dict[str, ModelRole] = {}
    for role, predicate in predicates.items():
        choices = [item for item in models if predicate(str(item.get("description", "")).lower())]
        if not choices:
            continue
        chosen = choices[0]
        context = chosen.get("context_window", 0)
        if type(context) is not int or context < 4096:
            continue
        levels = {x.get("effort") for x in chosen.get("supported_reasoning_levels", []) if isinstance(x, dict)}
        effort = "low" if role == "economical" else "high"
        if effort not in levels:
            effort = chosen.get("default_reasoning_level", "medium")
        roles[role] = ModelRole(chosen["slug"], effort, min(1_000_000, context - 16_384),
                               tokenizer_encoding="o200k_base")
    return roles


def load_settings(path: Path | None = None, *, project_root: Path | None = None) -> Settings:
    root = (project_root or Path.cwd()).resolve()
    state_base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    default_state = state_base / "link-processing" / sha256_bytes(str(root).encode())[:16]
    raw: dict[str, Any] = {}
    if path is not None:
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise PipelineError("invalid-config") from None
    _table(raw, {"project_root", "state_dir", "provider", "policy_version", "security", "limits", "browser", "roles", "tags", "redirect_allowed_hosts", "review", "reference_hosts", "mastodon_hosts"})
    if "project_root" in raw:
        root = Path(raw["project_root"]).expanduser().resolve()
    state = Path(raw.get("state_dir", default_state)).expanduser().resolve()
    if state == root or state in (root / "documents", root / "media") or any(parent.name in ("documents", "media", ".agents", ".git", ".codex") for parent in (state, *state.parents)):
        raise PipelineError("invalid-state-path")
    sec = _table(raw.get("security", {}), set(SecuritySettings.__dataclass_fields__))
    for name in ("runtime_manifest", "bubblewrap"):
        if name in sec and sec[name] is not None:
            sec[name] = Path(sec[name]).expanduser().resolve()
    if "production" in sec and type(sec["production"]) is not bool:
        raise PipelineError("invalid-config")
    _positive_ints({k: v for k, v in sec.items() if k not in ("runtime_manifest", "bubblewrap", "production")})
    lim = _table(raw.get("limits", {}), set(Limits.__dataclass_fields__))
    _positive_ints(lim)
    browser = _table(raw.get("browser", {}), set(BrowserSettings.__dataclass_fields__))
    if browser.get("mode", "personal-bridge") not in ("personal-bridge", "disabled"):
        raise PipelineError("invalid-browser-mode")
    for key in ("normal_site_traffic_accepted", "allow_authenticated"):
        if key in browser and type(browser[key]) is not bool:
            raise PipelineError("invalid-browser-config")
    import re
    if not isinstance(browser.get("session", "link-processing"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", browser.get("session", "link-processing")):
        raise PipelineError("invalid-browser-config")
    if browser.get("endpoint") is not None and (not isinstance(browser["endpoint"], str) or len(browser["endpoint"]) > 2048):
        raise PipelineError("invalid-browser-config")
    roles = discover_roles()
    for name, values in _table(raw.get("roles", {}), {"economical", "capable", "frontier"}).items():
        values = _table(values, set(ModelRole.__dataclass_fields__))
        if not isinstance(values.get("model"), str) or not values["model"] or len(values["model"]) > 128:
            raise PipelineError("invalid-model-binding")
        _positive_ints({k: v for k, v in values.items() if k in ("context_tokens", "max_output_tokens")})
        if values.get("reasoning_effort", "low") not in {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}:
            raise PipelineError("invalid-model-binding")
        if values.get("tokenizer_encoding", "utf8-upper-bound") not in {"utf8-upper-bound", "o200k_base"}:
            raise PipelineError("invalid-model-binding")
        roles[name] = ModelRole(**values)
    provider = raw.get("provider", "codex-subscription")
    if provider != "codex-subscription":
        raise PipelineError("unsupported-provider")
    tags = raw.get("tags", list(Settings.__dataclass_fields__["tags"].default))
    if not isinstance(tags, list) or not tags or len(tags) > 128 or any(not isinstance(tag, str) or len(tag) > 64 or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in tag) for tag in tags):
        raise PipelineError("invalid-tag-registry")
    policy = raw.get("policy_version", "2")
    if not isinstance(policy, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", policy):
        raise PipelineError("invalid-policy-version")
    redirect_hosts = raw.get("redirect_allowed_hosts", [])
    if not isinstance(redirect_hosts, list) or len(redirect_hosts) > 128:
        raise PipelineError("invalid-redirect-hosts")
    from .collect.url_policy import URLPolicyError, parse_url
    for host in redirect_hosts:
        try:
            if not isinstance(host, str) or parse_url("https://" + host + "/", derived=True).host != host:
                raise PipelineError("invalid-redirect-hosts")
        except URLPolicyError:
            raise PipelineError("invalid-redirect-hosts") from None
    if len(set(redirect_hosts)) != len(redirect_hosts):
        raise PipelineError("invalid-redirect-hosts")
    reference_hosts = raw.get("reference_hosts", list(DEFAULT_HOSTS))
    mastodon_hosts = raw.get("mastodon_hosts", [])
    for hosts in (reference_hosts, mastodon_hosts):
        if not isinstance(hosts, list) or len(hosts) > 256 or any(not isinstance(host, str) for host in hosts) or len(hosts) != len(set(hosts)):
            raise PipelineError("invalid-reference-hosts")
        for host in hosts:
            if not isinstance(host, str) or parse_url("https://" + host + "/", derived=True).host != host:
                raise PipelineError("invalid-reference-hosts")
    if set(reference_hosts) - set(DEFAULT_HOSTS):
        raise PipelineError("unsupported-reference-host")
    review = _table(raw.get("review", {}), set(ReviewOptions.__dataclass_fields__))
    if review.get("large_document_mode", "whole") not in ("whole", "fragments-v1"):
        raise PipelineError("invalid-review-mode")
    if review.get("mixed_page_route", "pending") not in {"pending", "content"}:
        raise PipelineError("invalid-config")
    _positive_ints({k: v for k, v in review.items() if k not in {"large_document_mode", "mixed_page_route"}}, maximum=1_000_000)
    if review.get("provider_timeout_seconds", 90) > 600:
        raise PipelineError("invalid-config-limit")
    return Settings(root, state, SecuritySettings(**sec), Limits(**lim), BrowserSettings(**browser), roles, provider, tuple(tags), policy, tuple(redirect_hosts), ReviewOptions(**review), tuple(reference_hosts), tuple(mastodon_hosts))
