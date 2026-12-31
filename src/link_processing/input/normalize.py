"""Identity normalization preserving each supplied root observation."""
from __future__ import annotations
from dataclasses import dataclass, field
import uuid
from link_processing.collect.url_policy import canonical_url

@dataclass(frozen=True)
class RootObservation:
    index: int
    url: str
    title: str = ""
    folders: tuple[str, ...] = ()
    note: str | None = None
    intent: str = "auto"

@dataclass
class NormalizedRoot:
    resource_id: str
    canonical_url: str
    observations: list[RootObservation] = field(default_factory=list)
    reference_depth: int = 0
    root_entitlement: bool = True
    conflicting_intent: bool = False


def normalize_observations(observations: list[RootObservation]) -> list[NormalizedRoot]:
    roots: dict[str, NormalizedRoot] = {}
    for observation in observations:
        identity = canonical_url(observation.url)
        if observation.intent not in {"auto", "content", "interest"}:
            raise ValueError("invalid-intent")
        root = roots.setdefault(identity, NormalizedRoot(str(uuid.uuid4()), identity))
        root.observations.append(observation)
        explicit = {o.intent for o in root.observations if o.intent != "auto"}
        root.conflicting_intent = len(explicit) > 1
    return list(roots.values())
