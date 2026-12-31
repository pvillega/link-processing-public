"""Preserve real legacy browser challenges when splitting generic site keys.

An old generic adapter stop had no hostname. Recover only from actual browser
challenge diagnostics and authenticated reviewed URL receipts. Unknown origins
fail closed. This operation never clears a stop or visits a challenged page.
"""
from ..archive.authorization import ApprovalAuthority
from ..archive.reference_receipts import CandidateReceipts
from ..collect.adapters import adapter_for_url
from ..collect.url_policy import parse_url
from ..contracts import PipelineError, canonical_json, strict_json


def preserve_legacy_browser_stops(state, pacing):
    account = 'configured-laptop'
    stopped = {key: pacing.stopped_reason(key, account)
               for key in ('article', 'documentation', 'repository', 'podcast', 'attachment')}
    stopped = {key: value for key, value in stopped.items() if value is not None}
    if not stopped:
        return
    if any(reason != 'bot-challenge' for reason in stopped.values()):
        raise PipelineError('legacy-pacing-origin-unavailable')
    challenged = set()
    for row in state.connection.execute("SELECT resource_id,detail FROM job_diagnostics WHERE code='bot-challenge'"):
        detail = strict_json(bytes(row['detail']))
        if detail.get('browser_status') == 'bot-challenge' and detail.get('browser_operation') == 'project-main':
            challenged.add(row['resource_id'])
    authority = ApprovalAuthority(state)
    known = {key: set() for key in stopped}
    table = state.connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='eligible_candidate_receipts'").fetchone()
    if table:
        for raw, signature in state.connection.execute('SELECT payload,signature FROM eligible_candidate_receipts'):
            data = bytes(raw)
            if not authority.authenticated(CandidateReceipts.DOMAIN, data, signature):
                raise PipelineError('inauthentic-candidate-receipt')
            item = strict_json(data)
            if not isinstance(item, dict) or canonical_json(item) != data:
                raise PipelineError('invalid-candidate-receipt')
            if item.get('target_resource') not in challenged:
                continue
            try:
                url = parse_url(item['url'], derived=True)
                platform = adapter_for_url(url.url)
            except (ValueError, TypeError, KeyError):
                continue
            if platform in known:
                known[platform].add(url.host)
    if any(not hosts for hosts in known.values()):
        raise PipelineError('legacy-pacing-origin-unavailable')
    for platform, hosts in known.items():
        for host in hosts:
            pacing.preserve_stop(platform, 'host:'+host, account)
