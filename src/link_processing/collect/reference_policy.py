"""Deterministic source and link scope. Never infer authority from page prose."""
from dataclasses import dataclass
import re
from urllib.parse import urlsplit, parse_qs

from .url_policy import parse_url
from ..contracts import canonical_json, sha256_bytes

VERSION = "social-roots-v1"
HOSTS = {
    "x": ("x.com", "www.x.com", "twitter.com", "www.twitter.com"),
    "linkedin": ("linkedin.com", "www.linkedin.com"),
    "reddit": ("reddit.com", "www.reddit.com", "old.reddit.com", "new.reddit.com", "redd.it"),
    "bluesky": ("bsky.app",),
    "facebook": ("facebook.com", "www.facebook.com", "m.facebook.com"),
    "threads": ("threads.net", "www.threads.net", "threads.com", "www.threads.com"),
    "instagram": ("instagram.com", "www.instagram.com"),
    "tiktok": ("tiktok.com", "www.tiktok.com"),
    "hacker-news": ("news.ycombinator.com",),
    "lobsters": ("lobste.rs",),
}
DEFAULT_HOSTS = tuple(host for hosts in HOSTS.values() for host in hosts)
ROUTES = {
    "x": r"/(?:[^/]+/status/[0-9]+|i/(?:trending|articles?)/[0-9]+)/?",
    "linkedin": r"/(?:posts/[^/]+|feed/update/urn:li:(?:activity|share):[0-9]+|pulse/[^/]+)/?",
    "reddit": r"/(?:r/[^/]+/comments/[A-Za-z0-9]+(?:/[^/]+)?(?:/[A-Za-z0-9]+)?|comments/[A-Za-z0-9]+(?:/[^/]+)?)/?",
    "bluesky": r"/profile/[^/]+/post/[A-Za-z0-9]+/?",
    "facebook": r"/(?:[^/]+/posts/[^/]+|permalink\.php|story\.php|reel/[0-9]+)/?",
    "threads": r"/@[^/]+/post/[^/]+/?",
    "instagram": r"/(?:p|reel)/[A-Za-z0-9_-]+/?",
    "tiktok": r"/@[^/]+/video/[0-9]+/?",
    "hacker-news": r"/item",
    "lobsters": r"/s/[A-Za-z0-9]+(?:/[^/]+)?/?",
}


@dataclass(frozen=True)
class ReferencePolicy:
    hosts: tuple[str, ...] = DEFAULT_HOSTS
    mastodon_hosts: tuple[str, ...] = ()

    @property
    def digest(self):
        return sha256_bytes(canonical_json({"version": VERSION, "hosts": self.hosts,
                                           "mastodon_hosts": self.mastodon_hosts}))

    def platform(self, url):
        parsed = urlsplit(parse_url(url).url)
        host, path = parsed.hostname, parsed.path
        if host in self.mastodon_hosts and re.fullmatch(r"/(?:@[^/]+/[0-9]+|users/[^/]+/statuses/[0-9]+)/?", path):
            return "mastodon"
        if host not in self.hosts:
            return None
        for platform, hosts in HOSTS.items():
            if host not in hosts:
                continue
            if platform == "reddit" and host == "redd.it":
                return "reddit" if re.fullmatch(r"/[A-Za-z0-9]+/?", path) else None
            if re.fullmatch(ROUTES[platform], path):
                if platform == "hacker-news" and not re.fullmatch(r"[0-9]+", parse_qs(parsed.query).get("id", [""])[0]):
                    return None
                return platform
        return None

    def candidates(self, capture, removed=()):
        if not self.platform(capture.resolved_url) or capture.kind not in {"social-post", "social-story"}:
            return ()
        kept = []
        for candidate in capture.link_candidates:
            if not candidate.eligible or candidate.purpose != "document" or candidate.block_id in removed:
                continue
            try:
                url = parse_url(candidate.url, derived=True).url
            except ValueError:
                continue
            target = urlsplit(url)
            platform = self.platform(url)
            host = target.hostname
            # A known social host's profiles, feeds and account routes are not sources.
            if host in (*DEFAULT_HOSTS, *self.mastodon_hosts) and platform is None:
                continue
            if url not in {capture.source_url, capture.resolved_url}:
                kept.append(candidate)
        return tuple(kept)
