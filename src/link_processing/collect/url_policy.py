"""One URL convention and public-address policy for all collector operations.

This module handles operational URL values privately. Error messages are enums;
never include rejected input, DNS diagnostics or signed URL values in logs.
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import re
import socket
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

import idna


class URLPolicyError(ValueError):
    def __init__(self, code: str = "invalid-url"):
        self.code = code
        super().__init__(code)


_TRACKING = frozenset({"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid"})
_SECRET_KEYS = frozenset({"access_token", "token", "auth", "authorization", "api_key", "apikey", "key", "secret", "signature", "sig", "password", "passwd", "credential", "code", "jwt", "session", "sessionid", "x-amz-signature", "x-amz-credential", "x-goog-signature", "x-goog-credential"})
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_SPECIAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home", ".lan", ".test", ".invalid")
_ACTION = re.compile(r"(?:^|/)(?:logout|log-out|signout|sign-out|unsubscribe|delete|remove|purchase|checkout|share|intent|install|download-installer)(?:/|$)", re.I)
_ACTION_CONTROL_KEYS = frozenset({"action", "do", "operation", "command", "intent"})
_ACTION_CONTROL_VALUES = frozenset({"logout", "signout", "unsubscribe", "delete", "remove", "purchase", "checkout", "share", "install", "downloadinstaller"})


@dataclass(frozen=True)
class ParsedURL:
    url: str
    scheme: str
    host: str
    port: int
    path: str
    has_secret_query: bool = False


def _percent_normalize(value: str) -> str:
    if re.search(r"%(?![0-9a-fA-F]{2})", value):
        raise URLPolicyError()
    def replace(match: re.Match[str]) -> str:
        char = chr(int(match.group(1), 16))
        if ord(char) < 32 or ord(char) == 127 or char == "\\":
            raise URLPolicyError()
        return char if char in _UNRESERVED else "%" + match.group(1).upper()
    return re.sub(r"%([0-9a-fA-F]{2})", replace, value)


def parse_url(url: str, *, allow_secret_query: bool = False, derived: bool = False) -> ParsedURL:
    if type(url) is not str or not url or len(url) > 8192:
        raise URLPolicyError()
    if any(ord(c) < 33 or ord(c) == 127 for c in url) or "\\" in url:
        raise URLPolicyError()
    try:
        p = urlsplit(url)
        if p.scheme.lower() not in {"http", "https"} or not p.netloc or p.username is not None or p.password is not None:
            raise URLPolicyError()
        if "%" in p.netloc or p.netloc.endswith(":"):
            raise URLPolicyError()
        host = p.hostname
        port = p.port or (443 if p.scheme.lower() == "https" else 80)
        if not host or port != (443 if p.scheme.lower() == "https" else 80):
            raise URLPolicyError("invalid-port")
        host = host.rstrip(".").lower()
        if not host or ".." in host:
            raise URLPolicyError()
        try:
            addr = ipaddress.ip_address(host)
            host = str(addr)
            validate_address(host)
        except ValueError:
            if re.fullmatch(r"[0-9.]+", host) or re.fullmatch(r"0[xX][0-9a-fA-F]+", host):
                raise URLPolicyError("ambiguous-address")
            host = idna.encode(host, uts46=False, std3_rules=True).decode("ascii")
            if len(host) > 253 or "." not in host or host in {"localhost", "metadata.google.internal"} or host.endswith(_SPECIAL_HOST_SUFFIXES):
                raise URLPolicyError("prohibited-host")
        path = _percent_normalize(p.path or "/")
        if any(part in {".", ".."} for part in path.split("/")):
            raise URLPolicyError("ambiguous-path")
        # Encoded non-ASCII is retained, literal Unicode is percent-encoded once.
        path = quote(path, safe="/%:@!$&'()*+,;=-._~")
        if derived and _ACTION.search(unquote(path)):
            raise URLPolicyError("action-route")
        query = _percent_normalize(p.query)
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=False, max_num_fields=256, errors="strict")
        if derived and any(k.strip().lower() in _ACTION_CONTROL_KEYS and v.strip().lower().replace("-", "").replace("_", "") in _ACTION_CONTROL_VALUES for k, v in pairs):
            raise URLPolicyError("action-route")
        secret = any(k.lower() in _SECRET_KEYS or k.lower().startswith(("x-amz-", "x-goog-")) for k, _ in pairs)
        if secret and not allow_secret_query:
            raise URLPolicyError("needs-safe-provenance")
        pairs = [(k, v) for k, v in pairs if k.lower() not in _TRACKING and not k.lower().startswith("utm_")]
        # Preserve ordering and duplicates because query parameters may define identity.
        query = urlencode(pairs, doseq=True, quote_via=quote, safe="/~")
        netloc = f"[{host}]" if ":" in host else host
        normalized = urlunsplit((p.scheme.lower(), netloc, path, query, ""))
        return ParsedURL(normalized, p.scheme.lower(), host, port, path, secret)
    except (UnicodeError, idna.IDNAError, ValueError) as exc:
        if isinstance(exc, URLPolicyError):
            raise
        raise URLPolicyError() from None


def canonical_url(url: str) -> str:
    return parse_url(url).url


def validate_address(address: str) -> str:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        raise URLPolicyError("invalid-address") from None
    if not ip.is_global or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise URLPolicyError("prohibited-address")
    if isinstance(ip, ipaddress.IPv6Address) and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48")):
        raise URLPolicyError("prohibited-address")
    return str(ip)


def resolve_public(parsed: ParsedURL) -> tuple[str, ...]:
    try:
        literal = ipaddress.ip_address(parsed.host)
    except ValueError:
        try:
            answers = socket.getaddrinfo(parsed.host, parsed.port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        except OSError:
            raise URLPolicyError("dns-unavailable") from None
        addresses = tuple(dict.fromkeys(a[4][0] for a in answers))
    else:
        addresses = (str(literal),)
    if not addresses or len(addresses) > 32:
        raise URLPolicyError("dns-unavailable")
    # Reject mixed public/private answers; never select just the convenient one.
    return tuple(validate_address(a) for a in addresses)
