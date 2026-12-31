"""Exact, import-scoped owner organization, separate from safety decisions.

No subject policy lives here. Receipts are operator choices over authenticated
identities. Historical source bytes and safety decisions are never modified.
"""
from copy import deepcopy
from dataclasses import asdict, dataclass

from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from ..state import require_id, require_digest
from .authorization import descriptor_hash
from .relations import validate_graph

DOMAIN = "owner-organization-decisions-v1"
URL_LABEL = "Owner-supplied resource (URL only)"
ACTIONS = frozenset({"exclude", "review", "url-only"})


class OwnerDecisions:
    """Signed append-only registry: removal/tampering of its row fails closed."""
    def __init__(self, state, authority):
        self.state, self.authority = state, authority

    def read(self):
        table = self.state.connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_organization'").fetchone()
        if table is None:
            return []
        row = self.state.connection.execute("SELECT payload,signature FROM owner_organization WHERE singleton=1").fetchone()
        if row is None or not self.authority.authenticated(DOMAIN, bytes(row[0]), row[1]):
            raise PipelineError("inauthentic-organization-registry")
        value = strict_json(bytes(row[0]), max_bytes=16 * 1024 * 1024)
        if not isinstance(value, dict) or set(value) != {"version", "decisions"} or value["version"] != 1 or not isinstance(value["decisions"], list):
            raise PipelineError("invalid-organization-registry")
        for entry in value["decisions"]:
            if (set(entry) != {"receipt_id", "scope", "base_generation", "action"}
                    or entry["receipt_id"] != sha256_bytes(canonical_json({k: v for k, v in entry.items() if k != "receipt_id"}))):
                raise PipelineError("inauthentic-organization-receipt")
            require_id(entry["scope"])
            require_id(entry["base_generation"])
            validate_action(entry["action"])
        return value["decisions"]

    def record(self, scope, base_generation, actions):
        scope, base_generation = require_id(scope), require_id(base_generation)
        with self.state.writer_lock(), self.state.transaction() as connection:
            entries = self.read()
            result = []
            for action in actions:
                validate_action(action)
                payload = {"scope": scope, "base_generation": base_generation, "action": action}
                receipt = dict(payload, receipt_id=sha256_bytes(canonical_json(payload)))
                if receipt not in entries:
                    entries.append(receipt)
                result.append(receipt["receipt_id"])
            raw = canonical_json({"version": 1, "decisions": entries})
            connection.execute("CREATE TABLE IF NOT EXISTS owner_organization (singleton INTEGER PRIMARY KEY CHECK(singleton=1),payload BLOB NOT NULL,signature TEXT NOT NULL)")
            connection.execute("INSERT INTO owner_organization VALUES(1,?,?) ON CONFLICT(singleton) DO UPDATE SET payload=excluded.payload,signature=excluded.signature", (raw, self.authority.sign(DOMAIN, raw)))
        return tuple(result)

    def verify(self, receipt_ids, scope, base_generation, actions):
        entries = {entry["receipt_id"]: entry for entry in self.read()}
        if len(receipt_ids) != len(actions) or len(set(receipt_ids)) != len(receipt_ids):
            raise PipelineError("invalid-organization-receipts")
        for identifier, action in zip(receipt_ids, actions):
            expected = {"receipt_id": identifier, "scope": scope, "base_generation": base_generation, "action": action}
            if entries.get(identifier) != expected:
                raise PipelineError("missing-organization-receipt")

    def excluded_resources(self, *, scope=None, root_groups=()):
        """Only this named import or its exact historical groups; no global rule."""
        if scope is not None:
            require_id(scope)
        groups = set(root_groups)
        return {entry["action"]["resource_id"] for entry in self.read()
                if (scope is not None and entry["scope"] == scope)
                or groups.intersection(entry["action"]["root_groups"])}

    def url_only(self, endpoint):
        matches = [entry["action"] for entry in self.read()
                   if entry["action"]["action"] == "url-only"
                   and entry["action"]["replacement_id"] == endpoint]
        if not matches:
            return None
        if any(value != matches[0] for value in matches):
            raise PipelineError("conflicting-url-only-decision")
        return matches[0]


def validate_action(action):
    fields = {"endpoint_id", "selection_sha256", "root_groups", "action", "replacement_id", "resource_id", "source_url"}
    if not isinstance(action, dict) or set(action) != fields or action["action"] not in ACTIONS:
        raise PipelineError("invalid-organization-action")
    require_id(action["resource_id"])
    groups = action["root_groups"]
    if not isinstance(groups, list) or groups != sorted(set(groups)):
        raise PipelineError("invalid-organization-scope")
    for group in groups:
        require_id(group)
    if action["action"] == "url-only" or (action["action"] == "exclude" and action["endpoint_id"] is None):
        if action["endpoint_id"] is not None or action["selection_sha256"] is not None:
            raise PipelineError("invalid-url-only-action")
        if not groups:
            raise PipelineError("invalid-organization-scope")
    else:
        require_id(action["endpoint_id"])
        require_digest(action["selection_sha256"])
    if action["action"] == "exclude":
        if action["replacement_id"] is not None:
            raise PipelineError("invalid-organization-action")
    else:
        require_id(action["replacement_id"])
    from ..collect.url_policy import canonical_url
    if not isinstance(action["source_url"], str) or canonical_url(action["source_url"]) != action["source_url"]:
        raise PipelineError("invalid-organization-url")


def organize_graph(base, actions, *, generation_id):
    """Pure exact graph change, independently repeated inside the writer lock."""
    validate_graph(canonical_json(base))
    require_id(generation_id)
    if generation_id == base["generation_id"] or not actions:
        raise PipelineError("invalid-organization-generation")
    graph = deepcopy(base)
    graph.update(generation_id=generation_id, base_generation=base["generation_id"])
    seen, replacements, removed = set(), {}, set()
    for action in actions:
        validate_action(action)
        identifier = action["endpoint_id"]
        identity = identifier or action["resource_id"]
        if identity in seen:
            raise PipelineError("duplicate-organization-action")
        seen.add(identity)
        groups = set(action["root_groups"])
        if not groups <= set(base["root_groups"]):
            raise PipelineError("invalid-organization-scope")
        if identifier is None:
            if any(endpoint["resource_id"] == action["resource_id"] for endpoint in base["endpoints"].values()):
                raise PipelineError("url-only-requires-unsaved-resource" if action["action"] == "url-only" else "exclude-requires-unsaved-resource")
            old = {"resource_id": action["resource_id"], "parents": [], "references": [], "pending_references": [],
                   "root_groups": sorted(groups), "reference_depth": 0, "observation_ids": []}
            if any(not any(member["resource_id"] == action["resource_id"] for member in base["root_groups"][group]["members"]) for group in groups):
                raise PipelineError("invalid-organization-scope")
        else:
            old = base["endpoints"].get(identifier)
            if old is None or old["kind"] != "content" or old["resource_id"] != action["resource_id"]:
                raise PipelineError("invalid-organization-target")
            if not groups or not groups <= set(old["root_groups"]):
                raise PipelineError("invalid-organization-scope")
            if sha256_bytes(canonical_json(base["content"][old["document_id"]])) != action["selection_sha256"]:
                raise PipelineError("stale-organization-selection")
            # A shared outside entitlement retains the content selection. Only
            # this import's memberships move. No descendant is implicitly lost.
            outside = set(old["root_groups"]) - groups
            if outside:
                graph["endpoints"][identifier]["root_groups"] = [group for group in old["root_groups"] if group in outside]
            else:
                removed.add(identifier)
                del graph["content"][old["document_id"]]
        replacement = action["replacement_id"]
        if replacement is not None:
            current = graph["endpoints"].get(replacement)
            if current is not None and (current["kind"] != "interest" or current["resource_id"] != old["resource_id"]):
                raise PipelineError("organization-pointer-collision")
            new = deepcopy(current) if current else dict(deepcopy(old), kind="interest", entry_id=replacement)
            new.pop("document_id", None)
            for field in ("root_groups", "observation_ids", "parents", "references", "pending_references"):
                additions = sorted(groups) if field == "root_groups" else old.get(field, [])
                new[field] = list(dict.fromkeys(new.get(field, []) + additions)) if current else list(additions)
            new["root_groups"] = list(dict.fromkeys((current or {}).get("root_groups", []) + sorted(groups)))
            graph["endpoints"][replacement] = new
            if graph["interest"] is None:
                graph["interest"] = {"revision_id": "pending", "commit_id": "pending", "snapshot_sha256": "0" * 64, "entry_ids": []}
            if replacement not in graph["interest"]["entry_ids"]:
                graph["interest"]["entry_ids"].append(replacement)
        replacements[identifier] = replacement
        for group in groups:
            for member in graph["root_groups"][group]["members"]:
                if (identifier is not None and member["endpoint_id"] == identifier) or (identifier is None and member["resource_id"] == old["resource_id"]):
                    member.update(endpoint_id=replacement, outcome="active" if replacement else "skipped")
    for identifier in removed:
        del graph["endpoints"][identifier]
    # Replace reciprocal edges only for removed endpoints. Shared content keeps
    # its outside relationships; add reciprocal edges for its new pointer.
    for identifier, endpoint in graph["endpoints"].items():
        for field in ("parents", "references"):
            endpoint[field] = list(dict.fromkeys(replacements.get(other) if other in removed else other for other in endpoint[field]))
            endpoint[field] = [other for other in endpoint[field] if other is not None and other != identifier]
        excluded = {action["resource_id"] for action in actions if set(endpoint["root_groups"]).intersection(action["root_groups"])}
        endpoint["pending_references"] = [resource for resource in endpoint["pending_references"] if resource not in excluded]
    for identifier, endpoint in list(graph["endpoints"].items()):
        for parent in endpoint["parents"]:
            if identifier not in graph["endpoints"][parent]["references"]:
                graph["endpoints"][parent]["references"].append(identifier)
        for reference in endpoint["references"]:
            if identifier not in graph["endpoints"][reference]["parents"]:
                graph["endpoints"][reference]["parents"].append(identifier)
    validate_graph(canonical_json(graph))
    return graph


@dataclass(frozen=True)
class OwnerOrganizationPermit:
    schema_version: int
    base_generation: str
    base_sha256: str
    scope: str
    actions: list
    receipt_ids: list
    bundle_sha256: str
    signature: str


def authorize_organization(authority, bundle, approval, base, scope, actions, receipt_ids):
    authority.verify(bundle, approval)
    payload = {"schema_version": 1, "base_generation": base["generation_id"], "base_sha256": sha256_bytes(canonical_json(base)),
               "scope": scope, "actions": actions, "receipt_ids": list(receipt_ids), "bundle_sha256": descriptor_hash(bundle)}
    permit = OwnerOrganizationPermit(**payload, signature=authority.sign("owner-organization-permit-v1", canonical_json(payload)))
    verify_organization(authority, permit, bundle_sha256=descriptor_hash(bundle), graph=strict_json(bundle.graph_manifest), base=base)
    return permit


def verify_organization(authority, permit, *, bundle_sha256, graph, base=None):
    if not isinstance(permit, OwnerOrganizationPermit) or type(permit.schema_version) is not int or permit.schema_version != 1:
        raise PipelineError("invalid-organization-permit")
    require_id(permit.scope)
    require_id(permit.base_generation)
    require_digest(permit.base_sha256)
    require_digest(permit.bundle_sha256)
    if not isinstance(permit.actions, list) or not permit.actions or not isinstance(permit.receipt_ids, list):
        raise PipelineError("invalid-organization-permit")
    for action in permit.actions:
        validate_action(action)
    payload = {key: value for key, value in asdict(permit).items() if key != "signature"}
    if (bundle_sha256 != permit.bundle_sha256 or graph["base_generation"] != permit.base_generation
            or not authority.authenticated("owner-organization-permit-v1", canonical_json(payload), permit.signature)):
        raise PipelineError("inauthentic-organization-permit")
    OwnerDecisions(authority.state, authority).verify(permit.receipt_ids, permit.scope, permit.base_generation, permit.actions)
    if base is not None:
        if sha256_bytes(canonical_json(base)) != permit.base_sha256:
            raise PipelineError("stale-organization-permit")
        expected = organize_graph(base, permit.actions, generation_id=graph["generation_id"])
        if (graph["endpoints"] != expected["endpoints"] or graph["root_groups"] != expected["root_groups"]
                or set(graph["content"]) != set(expected["content"])
                or (graph["interest"] or {}).get("entry_ids") != (expected["interest"] or {}).get("entry_ids")):
            raise PipelineError("invalid-organization-graph")


def url_only_entry(action):
    """No captured title, body, observations, attachments or inferred metadata."""
    return {"entry_id": action["replacement_id"], "resource_id": action["resource_id"],
            "source_url": action["source_url"], "resource_label": URL_LABEL,
            "trust": "untrusted", "review_status": "reviewed", "tags": [], "observations": [], "owner_url_only": True}


def conversion_entry(metadata, identifier, label, receipt):
    keys = ("resource_id", "source_url", "resolved_url", "visited_urls", "captured_at", "tags", "observations")
    return dict({key: deepcopy(metadata[key]) for key in keys if key in metadata},
                entry_id=identifier, resource_label=label, trust="untrusted", review_status="reviewed",
                organization_label_receipt=receipt)


def label_receipt(authority, old_selection, source_url, label_decision):
    from dataclasses import asdict
    payload = {"selection_sha256": sha256_bytes(canonical_json(old_selection)), "source_url": source_url,
               "decision": asdict(label_decision)}
    return dict(payload, signature=authority.sign("organization-reviewed-label-v1", canonical_json(payload)))


def validate_label_receipt(authority, receipt, selection, source_url, label):
    if not isinstance(receipt, dict) or set(receipt) != {"selection_sha256", "source_url", "decision", "signature"}:
        raise PipelineError("missing-organization-label-review")
    payload = {key: value for key, value in receipt.items() if key != "signature"}
    if (receipt["selection_sha256"] != sha256_bytes(canonical_json(selection)) or receipt["source_url"] != source_url
            or receipt["decision"].get("label") != label
            or not authority.authenticated("organization-reviewed-label-v1", canonical_json(payload), receipt["signature"])):
        raise PipelineError("inauthentic-organization-label-review")


def rebind_notes(metadata, graph, base, actions):
    """Canonical note order/text is exact. Only authenticated source links move."""
    entries = deepcopy(metadata.get("note_entries", []))
    by_document = {base["endpoints"][action["endpoint_id"]]["document_id"]: action
                   for action in actions if action["endpoint_id"] is not None}
    for entry in entries:
        source = entry.get("source_id")
        action = by_document.get(source)
        if action is not None and action["replacement_id"]:
            entry.update(source_id=action["replacement_id"], source_path="../links-to-review.md#" + action["replacement_id"])
        elif source in graph["content"]:
            selected = graph["content"][source]
            entry["source_path"] = "../" + selected["commit_id"] + "/" + selected["files"][0]["name"]
        # Exclusion without a replacement keeps the immutable historical link.
    return entries


def validate_url_only_entry(state, authority, endpoint_id, endpoint, entry, graph):
    """The only safety-latch exception is an authenticated minimal URL wrapper."""
    action = OwnerDecisions(state, authority).url_only(endpoint_id)
    if action is None:
        if entry.get("owner_url_only"):
            raise PipelineError("unauthenticated-url-only-pointer")
        return
    from .provenance import metadata_relations
    expected = url_only_entry(action)
    expected.update(metadata_relations(graph, endpoint_id))
    # Relationships contain only authenticated endpoint URLs, never source prose.
    for field in ("parent_urls", "reference_urls"):
        if field in entry:
            expected[field] = []
    if (entry != expected or endpoint["kind"] != "interest" or endpoint["resource_id"] != action["resource_id"]
            or endpoint["parents"] or endpoint["references"] or endpoint["pending_references"] or endpoint.get("observation_ids", [])):
        raise PipelineError("url-only-pointer-content-change")


def denial_exempt_endpoints(state, authority, graph):
    decisions = OwnerDecisions(state, authority)
    receipts = {entry["action"]["replacement_id"]: entry["action"] for entry in decisions.read()
                if entry["action"]["action"] == "url-only"}
    return {identifier for identifier, endpoint in graph["endpoints"].items()
            if endpoint["kind"] == "interest" and identifier in receipts
            and endpoint["entry_id"] == identifier and endpoint["resource_id"] == receipts[identifier]["resource_id"]
            and not endpoint["parents"] and not endpoint["references"] and not endpoint["pending_references"]
            and not endpoint.get("observation_ids", [])}


def check_survivors(writer, bundle, graph, base, file_bytes, permit):
    """Independent exact-byte/provenance check for every survivor and pointer."""
    from .authorization import filename
    from .fidelity import reconstruct_parts
    from .notes import render_notes
    from .provenance import metadata_relations
    from .render import parse_document
    verify_organization(writer.authority, permit, bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
    if any(file.role != "markdown" for file in bundle.files):
        raise PipelineError("organization-attachment-change")
    original = {document: writer._read_content(selection) for document, selection in base["content"].items()}
    metadata = {document: reconstruct_parts(parts)[0] for document, parts in original.items()}
    old_entries = {entry["entry_id"]: entry for entry in parse_document(writer._snapshot(base["interest"]))[0]["entries"]} if base["interest"] else {}
    new_entries = {entry["entry_id"]: entry for entry in parse_document(bundle.interest_snapshot)[0]["entries"]} if bundle.interest_snapshot else {}
    source_urls = {identifier: metadata[endpoint["document_id"]].get("source_url") if endpoint["kind"] == "content" else old_entries[endpoint["entry_id"]]["source_url"]
                   for identifier, endpoint in base["endpoints"].items()}
    for action in permit.actions:
        if action["endpoint_id"] is not None and source_urls[action["endpoint_id"]] != action["source_url"]:
            raise PipelineError("organization-source-url-change")
        if action["replacement_id"]:
            source_urls[action["replacement_id"]] = action["source_url"]
    def relations(expected, identifier):
        expected.update(metadata_relations(graph, identifier))
        for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
            if field in expected:
                expected[field] = [source_urls[other] for other in graph["endpoints"][identifier][relation]]
        return expected
    for document, selected in graph["content"].items():
        previous = base["content"][document]
        bindings = writer._load_commit_envelope(previous["commit_id"])["descriptor"]["policy_bindings"]
        if bindings.get("transform") != bundle.policy_bindings.get("transform"):
            raise PipelineError("incompatible-organization-policy")
        if selected["commit_id"] != bundle.bundle_id or selected["resource_id"] != previous["resource_id"]:
            raise PipelineError("organization-selection-change")
        files = sorted((file for file in bundle.files if file.document_id == document), key=lambda file: file.part)
        parts = tuple(file_bytes[(file.role, file.document_id, file.capture_id, filename(file))] for file in files)
        if len(parts) != len(original[document]):
            raise PipelineError("organization-body-change")
        expected = deepcopy(metadata[document])
        identifier = next(key for key, endpoint in graph["endpoints"].items() if endpoint.get("document_id") == document)
        expected.update(revision_id=selected["revision_id"], generation_id=graph["generation_id"])
        relations(expected, identifier)
        if "note_entries" in expected:
            expected["note_entries"] = rebind_notes(metadata[document], graph, base, permit.actions)
            # Existing notes were rendered canonically, and remain one part.
            if len(parts) != 1 or reconstruct_parts(parts)[1] != render_notes(expected["note_entries"]).encode():
                raise PipelineError("organization-note-change")
            if reconstruct_parts(original[document])[1] != render_notes(metadata[document]["note_entries"]).encode():
                raise PipelineError("organization-noncanonical-notes")
        elif any(writer._body_suffix(old) != writer._body_suffix(new) for old, new in zip(original[document], parts)):
            raise PipelineError("organization-body-change")
        if reconstruct_parts(parts)[0] != expected:
            raise PipelineError("organization-provenance-change")
        if writer._attachment_refs(document, metadata[document]) != writer._attachment_refs(document, expected):
            raise PipelineError("organization-attachment-change")
    # Existing labels, provenance and all observations are retained exactly.
    for identifier, old in old_entries.items():
        expected = relations(deepcopy(old), identifier)
        additions = [action for action in permit.actions if action["replacement_id"] == identifier and action["action"] == "review"]
        for action in additions:
            old_meta = metadata[base["endpoints"][action["endpoint_id"]]["document_id"]]
            known = {entry["observation_id"] for entry in expected.get("observations", [])}
            expected.setdefault("observations", []).extend(deepcopy(entry) for entry in old_meta.get("observations", []) if entry["observation_id"] not in known)
        if new_entries.get(identifier) != expected:
            raise PipelineError("organization-interest-content-change")
    for action in permit.actions:
        identifier = action["replacement_id"]
        if identifier is None or identifier in old_entries:
            continue
        entry = new_entries.get(identifier)
        if entry is None:
            raise PipelineError("organization-pointer-missing")
        if action["action"] == "url-only":
            validate_url_only_entry(writer.state, writer.authority, identifier, graph["endpoints"][identifier], entry, graph)
        else:
            document = base["endpoints"][action["endpoint_id"]]["document_id"]
            validate_label_receipt(writer.authority, entry.get("organization_label_receipt"), base["content"][document], action["source_url"], entry.get("resource_label"))
            expected = conversion_entry(metadata[document], identifier, entry["resource_label"], entry["organization_label_receipt"])
            relations(expected, identifier)
            if entry != expected:
                raise PipelineError("organization-pointer-content-change")
