"""Compact already-sanitized ledger diagnostics; never reads source objects."""
def summarize_status(report: dict) -> dict:
    result = {key: value for key, value in report.items() if key != 'diagnostics'}
    latest, phases, errors = {}, {}, []
    for item in report.get('diagnostics', []):
        detail = item.get('diagnostic', {})
        if item.get('code') == 'fragment-progress':
            latest[(item.get('resource_id'), detail.get('stage'), detail.get('review_object'))] = item
        elif item.get("code") in {"phase-start", "phase-complete"}:
            phases[(item.get("resource_id"), detail.get("stage"), detail.get("review_object"))] = item
        else:
            errors.append(item)
    result['latest_progress'] = list(latest.values())
    result['phase_progress'] = list(phases.values())
    terminal = report.get('state') in {'raw-cleaned', 'previewed', 'cancelled', 'incomplete', 'operational-failed', 'review-rejected', 'isolation-failed'}
    result['active_phases'] = [] if terminal else [item for item in phases.values() if item.get('code') == 'phase-start']
    result['errors'] = errors[-8:]
    return result
