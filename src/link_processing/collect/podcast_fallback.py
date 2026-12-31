"""Bounded supervisor orchestration for publisher-provided existing transcripts.

Source parsing runs in scope workers. No audio/enclosure, guessed feed URL,
third-party search, browser credential forwarding or transcription is performed.
"""
from dataclasses import replace
from uuid import uuid4

from ..contracts import canonical_json, strict_json
from ..security.launcher import WorkerResult
from ..security.promotion import seal_bytes
from .adapters import ExtractionHandle
from .egress import FetchError, ReadGrant
from .podcast_transcripts import FORMATS, MAX_BYTES
from .url_policy import parse_url


class PodcastTranscriptFallback:
    def __init__(self, public):
        self.broker, self.dispatcher = public.broker, public.dispatcher

    @staticmethod
    def _read(result):
        if not result.ok or result.output is None:
            return None
        try:
            return strict_json(result.output.read(), max_bytes=64 * 1024 * 1024)
        finally:
            result.output.close()

    def _fetch(self, url, original, types):
        parsed = parse_url(url, derived=True)
        grant = ReadGrant(parsed.url, purpose="transcript", allowed_hosts=(parsed.host,),
            platform="podcast", account="public", expected_content_types=tuple(sorted(types)),
            approved_redirects=original.approved_redirects,
            redirect_allowed_hosts=original.redirect_allowed_hosts, denied_urls=original.denied_urls)
        destination = self.dispatcher.quarantine / (str(uuid4()) + ".response")
        response = self.broker.fetch(grant, destination)
        if not response.response_complete or response.size > MAX_BYTES:
            raise ValueError("podcast-resource-incomplete")
        return response, destination.read_bytes().decode("utf-8-sig", errors="strict")

    def complete(self, handle, grant):
        # Article adapters can identify PodcastEpisode structured data, too.
        if handle.adapter not in {"article", "podcast"}:
            return handle
        page = self._read(handle.worker_result)
        if page is None:
            return handle
        def reseal(output):
            return replace(handle, worker_result=WorkerResult(handle.worker_result.code,
                seal_bytes(canonical_json(output), 64 * 1024 * 1024), handle.worker_result.runtime_sha256))
        if page.get("kind") != "podcast-transcript" or "transcript-unavailable" not in page.get("capture_limitations", []):
            return reseal(page)
        feeds = page.get("metadata", {}).get("podcast_feed_urls", [])[:2]
        episode = handle.fetch_result.resolved_url if handle.fetch_result else handle.resolved_url or grant.url
        visits = list(handle.fetch_result.visited_urls if handle.fetch_result else handle.visited_urls or (grant.url,))
        redirects = set(handle.fetch_result.redirect_edges if handle.fetch_result else ())
        roles = list(handle.visit_roles) if handle.visit_roles else [
            "original" if index == 0 else "redirect" if (visits[index - 1], url) in redirects else "same-document-page"
            for index, url in enumerate(visits)]
        def observe(response):
            for index, url in enumerate(response.visited_urls):
                visits.append(url)
                roles.append("transcript" if index == 0 else "redirect")
        for feed_url in feeds:
            try:
                feed_response, text = self._fetch(feed_url, grant,
                    {"application/rss+xml", "application/xml", "text/xml"})
                observe(feed_response)
                feed = self._read(self.dispatcher.scope({"platform": "podcast-feed", "url": episode,
                    "feed_url": feed_response.resolved_url, "text": text}))
                if not feed or feed.get("status") != "matched":
                    continue
                for candidate in feed["transcripts"][:2]:
                    try:
                        response, text = self._fetch(candidate["url"], grant, FORMATS)
                        observe(response)
                        # Accept a different advertised supported MIME only when
                        # the isolated parser validates that actual format.
                        if response.content_type not in FORMATS:
                            continue
                        result = self._read(self.dispatcher.scope({"platform": "podcast-file", "url": episode,
                            "title": page["title"], "transcript_url": response.resolved_url,
                            "content_type": response.content_type, "language": candidate["language"],
                            "text": text, "response_complete": response.response_complete}))
                        if not result or not result.get("complete"):
                            continue
                        # Keep original page and matching RSS item provenance in
                        # source review, including non-visible instruction text.
                        result["blocks"] = [dict(block, emit=False) for block in page["blocks"]] + result["blocks"]
                        from .scope import _block
                        result["blocks"].append(_block("metadata", feed["evidence"]))
                        result["metadata"] = dict(page["metadata"], **result["metadata"],
                            podcast_feed_url=feed_response.resolved_url, transcript_lookup="publisher-rss")
                        result["candidates"] = page["candidates"] + result.get("candidates", [])
                        result["completeness_evidence"]["ordered_block_ids"] = [block["block_id"] for block in result["blocks"]]
                        worker = WorkerResult(handle.worker_result.code,
                            seal_bytes(canonical_json(result), 64 * 1024 * 1024), handle.worker_result.runtime_sha256)
                        return ExtractionHandle(worker, None, "podcast", "scope_project", episode, tuple(visits), tuple(roles))
                    except FetchError as error:
                        if error.pending_redirect or error.code == "content-rejection-latched":
                            raise
                    except (ValueError, UnicodeError):
                        continue
            except FetchError as error:
                if error.pending_redirect or error.code == "content-rejection-latched":
                    raise
            except (ValueError, UnicodeError):
                continue
        page["metadata"]["transcript_lookup"] = "publisher-rss-unavailable" if feeds else "publisher-feed-not-advertised"
        # Preserve every completed visit even when no usable transcript exists.
        restored = reseal(page)
        return replace(restored, fetch_result=None, resolved_url=episode,
                       visited_urls=tuple(visits), visit_roles=tuple(roles))
