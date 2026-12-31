"""Read authenticated prior related-review results without running inference.

Runtime maintenance can change the current model configuration binding. A saved
judgment remains historical evidence, not a new judgment under that binding.
"""
from itertools import combinations
from pathlib import Path

from ..archive.metadata import metadata_context
from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from . import related
from .related_candidates import candidate_policy, select_candidates, DEFAULT_NEIGHBORS, DEFAULT_SMALL_GROUP_SIZE


@metadata_context
def cached_related_archive(pipeline, *, expected_generation, scope='closest'):
    pipeline.preflight()
    if scope not in {'closest', 'all'}:
        raise PipelineError('invalid-related-audit-options')
    base, parts, snapshot = pipeline.writer.read_archive_for_review()
    if base.generation_id != expected_generation:
        raise PipelineError('stale-related-generation')
    documents = related._load_inputs(pipeline, base, parts, snapshot)
    policy = sha256_bytes(Path(related.__file__).read_bytes())
    saved, bindings = {}, set()
    for identifier, payload, signature in pipeline.state.connection.execute('SELECT id,payload,signature FROM related_receipts'):
        raw = bytes(payload)
        if not pipeline.authority.authenticated(related.DOMAIN, raw, signature):
            raise PipelineError('inauthentic-related-receipt')
        receipt = strict_json(raw)
        identity = receipt['identity']
        if identity.get('generation_id') != expected_generation or identity.get('policy') != policy:
            continue
        inputs, stage = identity.get('inputs'), identity.get('stage')
        if stage not in {'topics', 'compare', 'triage'}:
            continue
        if (not isinstance(inputs, dict) or not inputs or not set(inputs) <= set(documents)
                or inputs != {key: documents[key]['capsule'].capture_sha256 for key in inputs}
                or identifier != sha256_bytes(canonical_json(identity))):
            raise PipelineError('related-cached-input-mismatch')
        key = (stage, tuple(sorted(inputs)))
        if key in saved:
            raise PipelineError('ambiguous-related-cached-binding')
        saved[key] = receipt['outcome']
        bindings.add((stage, identity['model_binding']))
    results, groups = [], {}
    for key, item in documents.items():
        outcome = saved.get(('topics', (key,)), {'status': 'pending'})
        results.append({'document_id': key, 'representation': item['representation'], **outcome})
        item['topics'] = outcome.get('topics', [])
        if outcome['status'] == 'classified':
            for topic in outcome['topics']:
                if topic not in {'other', 'unknown'}:
                    groups.setdefault(topic, []).append(key)
    groups = {topic: sorted(members) for topic, members in sorted(groups.items()) if len(members) >= 2}
    broad = {sha256_bytes(canonical_json([a, b]))[:32]: (a, b)
             for members in groups.values() for a, b in combinations(members, 2)}
    focused = select_candidates(documents, broad)
    pairs = focused if scope == 'closest' else {**broad, **focused}
    relations = []
    for key, pair in sorted(pairs.items()):
        outcome = saved.get(('compare', tuple(sorted(pair))))
        if outcome is not None:
            relations.append({'pair_id': key, 'left': pair[0], 'right': pair[1], **outcome})
    pending = sum(row['status'] == 'pending' for row in results)
    unresolved = sum(row['status'] == 'unresolved' for row in results)
    return {'status': 'archive-related-audit', 'generation_id': expected_generation,
        'results': results, 'groups': groups, 'relations': relations, 'cached_only': True,
        'historical_model_bindings': [{'stage': stage, 'sha256': value} for stage, value in sorted(bindings)],
        'new_requests': False, 'publication_changes': False, 'newly_audited': 0,
        'topic_total': len(documents), 'topic_pending': pending, 'topic_unresolved': unresolved,
        'topics_complete': not (pending or unresolved), 'pair_total': len(pairs),
        'pair_pending': len(pairs) - len(relations), 'pair_unresolved': sum(row['status'] == 'unresolved' for row in relations),
        'comparison_scope': scope, 'candidate_scope': 'closest-content-and-version-candidates' if scope == 'closest' else 'all-pairs-sharing-specific-topic',
        'candidate_policy_sha256': candidate_policy(), 'candidate_neighbors': DEFAULT_NEIGHBORS,
        'candidate_small_group_size': DEFAULT_SMALL_GROUP_SIZE,
        'candidate_pairs': {key: list(pair) for key, pair in sorted(pairs.items())},
        'broad_pair_total': len(broad), 'pair_unchecked': len(set(broad) - set(pairs)),
        'outside_topic_pair_total': len(set(pairs) - set(broad))}
