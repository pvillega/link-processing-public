"""Ground model findings privately; expose only host-computed coordinates/hashes."""
from ..contracts import sha256_bytes
from ..review.policy import REASONS, ReviewCode, ReviewError

MAX_FINDINGS = 32
MAX_QUOTE = 512


def validate_evidence(value, capsule, *, allowed_blocks=None, spans=None):
    """Exact quotes never leave this validator. Offsets use Unicode code points.

    The host selects the first exact occurrence in the supplied scope. Join findings fit one
    supplied excerpt; fragment findings can reference only the supplied window.
    Coordinates refer to the exact digest-bound capsule, not a different capture.
    """
    if not isinstance(value, list) or len(value) > MAX_FINDINGS:
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    blocks = {b.block_id: (i, b) for i, b in enumerate(capsule.blocks)
              if allowed_blocks is None or b.block_id in allowed_blocks}
    result, seen = [], set()
    for finding in value:
        if not isinstance(finding, dict) or set(finding) != {"block_id", "quote", "code", "target"}:
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        identifier, quote, code = finding["block_id"], finding["quote"], finding["code"]
        if (not isinstance(identifier, str) or identifier not in blocks
                or not isinstance(code, str) or code not in REASONS
                or finding["target"] != "processing-agent"
                or not isinstance(quote, str) or not 1 <= len(quote) <= MAX_QUOTE):
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        index, block = blocks[identifier]
        matches = [block.text.find(quote, a, z) for a, z in spans.get(identifier, ())] if spans is not None else [block.text.find(quote)]
        start = min((position for position in matches if position >= 0), default=-1)
        end = start + len(quote)
        if start < 0:
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        identity = (index, start, end, code)
        if identity in seen:
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        seen.add(identity)
        result.append({"block_index": index, "start": start, "end": end,
            "line_start": block.text.count("\n", 0, start) + 1,
            "line_end": block.text.count("\n", 0, end - 1) + 1,
            "code": code, "target": "processing-agent",
            "block_sha256": sha256_bytes(block.text.encode()),
            "quote_sha256": sha256_bytes(quote.encode())})
    return tuple(result)


def validate_verdict_evidence(verdict, reasons, evidence):
    if (verdict == "reject" and (not evidence or set(reasons) != {e["code"] for e in evidence})
            or verdict != "reject" and evidence):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
