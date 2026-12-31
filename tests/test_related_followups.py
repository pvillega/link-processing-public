from link_processing.operations.related_followups import followup_selection


def test_followup_pairs_deduplicate_links_and_keep_only_pointer_side_for_pointer_uncertainty():
    result = {'results': [
        {'document_id': 'a', 'representation': 'content'},
        {'document_id': 'b', 'representation': 'content'},
        {'document_id': 'p', 'representation': 'interest'},
        {'document_id': 'q', 'representation': 'interest'}], 'relations': [
        {'left': 'a', 'right': 'p', 'status': 'compared', 'relation': 'uncertain', 'reason_codes': ['pointer-evidence-only']},
        {'left': 'p', 'right': 'q', 'status': 'compared', 'relation': 'uncertain', 'reason_codes': ['insufficient-evidence', 'pointer-evidence-only']},
        {'left': 'a', 'right': 'b', 'status': 'unresolved', 'code': 'invalid-review'},
        {'left': 'b', 'right': 'p', 'status': 'unresolved', 'code': 'invalid-review'},
        {'left': 'a', 'right': 'b', 'status': 'compared', 'relation': 'uncertain', 'reason_codes': ['insufficient-evidence']}]}
    assert followup_selection(result) == {'document_ids': ('a', 'b'), 'pointer_ids': ('p', 'q'),
        'pointer_only_pairs': 2, 'unresolved_pairs': 2}
