"""Tool-free subscription replies over a trusted parent's private stdio pipe.

This is not a tool agent. Only the parent owns the fixed inference endpoint and
credentials. Never attach this protocol's streams to a coordinating agent's log.
"""
import base64
from dataclasses import asdict
import sys

from ..contracts import canonical_json, strict_json
from .policy import ReviewCode, ReviewError
from .provider import ProviderReply

MAX_MESSAGE = 48 * 1024 * 1024


class StdioProvider:
    test_only = False

    def __init__(self, reader=None, writer=None):
        self.reader = reader or sys.stdin.buffer
        self.writer = writer or sys.stdout.buffer
        self.sequence = 0

    def complete(self, request):
        self.sequence += 1
        message = {"kind": "inference", "sequence": self.sequence,
                   "purpose": request.purpose, "binding": asdict(request.binding),
                   "instructions": request.instructions, "schema": request.schema,
                   "data": base64.b64encode(request.data).decode("ascii"),
                   "max_output_tokens": request.max_output_tokens}
        encoded = canonical_json(message) + b"\n"
        if len(encoded) > MAX_MESSAGE:
            raise ReviewError(ReviewCode.NEEDS_REVIEW_CAPACITY)
        self.writer.write(encoded)
        self.writer.flush()
        try:
            line = self.reader.readline(MAX_MESSAGE + 1)
            if not line.endswith(b"\n"):
                raise ValueError
            response = strict_json(line, max_bytes=MAX_MESSAGE)
            if type(response.get("sequence")) is not int or response["sequence"] != self.sequence:
                raise ValueError
            if "error" in response:
                raise ReviewError(ReviewCode(response["error"]), response.get("diagnostic"))
            value = response["reply"]
            if set(value) != {"data", "status", "tool_call", "input_tokens", "output_tokens"}:
                raise ValueError
            if (type(value["tool_call"]) is not bool
                    or any(type(value[name]) is not int or value[name] < 0
                           for name in ("input_tokens", "output_tokens"))):
                raise ValueError
            return ProviderReply(base64.b64decode(value["data"], validate=True), value["status"],
                                 value["tool_call"], value["input_tokens"], value["output_tokens"])
        except ReviewError:
            raise
        except Exception:
            raise ReviewError(ReviewCode.PROVIDER_INCOMPLETE) from None
