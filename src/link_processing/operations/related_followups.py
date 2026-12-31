"""Select the owner's requested manual follow-ups from authenticated audit results."""
from ..contracts import PipelineError
from .related_cached import cached_related_archive


def followup_selection(result):
    representations = {row['document_id']: row['representation'] for row in result['results']}
    pointers, documents = set(), set()
    pointer_pairs = unresolved_pairs = 0
    for row in result['relations']:
        if row['status'] == 'unresolved':
            unresolved_pairs += 1
            for side in ('left', 'right'):
                identifier = row[side]
                (pointers if representations[identifier] == 'interest' else documents).add(identifier)
        elif row.get('relation') == 'uncertain' and 'pointer-evidence-only' in row.get('reason_codes', []):
            pointer_pairs += 1
            for side in ('left', 'right'):
                identifier = row[side]
                if representations[identifier] == 'interest':
                    pointers.add(identifier)
    return {'document_ids': tuple(sorted(documents)), 'pointer_ids': tuple(sorted(pointers)),
            'pointer_only_pairs': pointer_pairs, 'unresolved_pairs': unresolved_pairs}


def queue_related_followups(pipeline, *, expected_generation, apply=False):
    result = cached_related_archive(pipeline, expected_generation=expected_generation)
    if not result['topics_complete']:
        raise PipelineError('related-followups-require-complete-topics')
    selected = followup_selection(result)
    from .review_followups import apply_review_followups, preview_review_followups
    target = apply_review_followups if apply else preview_review_followups
    owner = pipeline if apply else pipeline.writer
    response = target(owner, expected_generation=expected_generation,
                      document_ids=selected['document_ids'], pointer_ids=selected['pointer_ids'])
    return {**response, 'pointer_only_pairs': selected['pointer_only_pairs'],
            'unresolved_pairs': selected['unresolved_pairs']}
