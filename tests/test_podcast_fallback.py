"""Synthetic RSS/transcript regressions; no external content or network."""
import hashlib
import json
import subprocess

import pytest

from link_processing.cli import SelectedCollector
from link_processing.collect.adapters import HTTPCollector, IsolatedDispatcher
from link_processing.collect.egress import FetchError, FetchResult, ReadGrant
from link_processing.collect.podcast_transcripts import parse_feed, parse_transcript
from link_processing.collect.scope import project_scope
from link_processing.contracts import canonical_json
from link_processing.security.errors import SecurityCode
from link_processing.security.launcher import WorkerResult
from link_processing.security.promotion import seal_bytes


EPISODE = "https://www.knuckleup.co/episodes/fixture"
FEED = "https://feeds.example.com/show.xml"
TRANSCRIPT = "https://text.example.com/fixture.txt"
PAGE = ('<html><head><title>Fixture episode</title><link rel="alternate" type="application/rss+xml" href="'
        + FEED + '"></head><body><main><p>Episode notes, not speech.</p></main></body></html>')


def rss(*, link=EPISODE, extra="", transcript=TRANSCRIPT, mime="text/plain"):
    return ('<rss version="2.0" xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel>'
        '<item><title>Other episode</title><link>https://example.com/other</link><description>OTHER PRIVATE EPISODE</description></item>'
        '<item><title>Fixture episode</title><link>' + link + '</link><description>Exact episode provenance.</description>'
        '<enclosure url="https://audio.example.com/never.mp3" type="audio/mpeg"/>'
        '<podcast:transcript url="' + transcript + '" type="' + mime + '"/>' + extra + '</item></channel></rss>')


def feed_request(text):
    return {"platform": "podcast-feed", "url": EPISODE, "feed_url": FEED, "text": text}


def transcript_request(text, mime="text/plain"):
    return {"platform": "podcast-file", "url": EPISODE, "transcript_url": TRANSCRIPT,
        "text": text, "content_type": mime, "title": "Fixture episode", "response_complete": True}


def read(handle):
    try:
        return json.loads(handle.worker_result.output.read())
    finally:
        handle.worker_result.output.close()


class Runner:
    def run(self, kind, input_path, output_dir):
        if kind == "html_extract":
            output = output_dir / "result.json"
            process = subprocess.run(["node", "workers/html_extract.mjs", str(input_path), str(output)], capture_output=True, timeout=10)
            assert process.returncode == 0
            payload = output.read_bytes()
        else:
            assert kind == "scope_project"
            payload = canonical_json(project_scope(json.loads(input_path.read_bytes())))
        return WorkerResult(SecurityCode.OK, seal_bytes(payload, 64 * 1024 * 1024), "a" * 64)


class Broker:
    def __init__(self, *, feed=None, text="[00:01] Speaker: Exact spoken words.", mime="text/plain"):
        self.responses = {EPISODE: (PAGE, "text/html"), FEED: (feed or rss(), "application/rss+xml"), TRANSCRIPT: (text, mime)}
        self.grants = []

    def fetch(self, grant, destination):
        self.grants.append(grant)
        grant.validate_target(grant.url, redirect=False)
        text, mime = self.responses[grant.url]
        payload = text.encode()
        destination.write_bytes(payload)
        return FetchResult(destination, hashlib.sha256(payload).hexdigest(), len(payload), mime, 200,
                           grant.url, grant.url, (grant.url,), ())


def collector(tmp_path, broker=None):
    return HTTPCollector(broker or Broker(), IsolatedDispatcher(Runner(), tmp_path / "quarantine"))


@pytest.mark.parametrize("browser", [False, True])
def test_automatic_fallback_for_http_and_browser_preserves_identity_provenance_and_words(tmp_path, browser):
    public = collector(tmp_path)
    selected = SelectedCollector(public, public, browser)
    handle = selected.capture(ReadGrant(EPISODE, denied_urls=("https://example.com/denied",)))
    output = read(handle)
    assert output["complete"] and output["kind"] == "podcast-transcript"
    assert output["body_markdown"] == "Speaker: Exact spoken words."
    assert "Episode notes" not in output["body_markdown"]
    assert output["metadata"]["transcript_source_url"] == TRANSCRIPT
    assert output["metadata"]["podcast_feed_url"] == FEED
    assert handle.resolved_url == EPISODE
    assert handle.visited_urls == (EPISODE, FEED, TRANSCRIPT)
    assert handle.visit_roles == ("original", "transcript", "transcript")
    evidence = "\n".join(block["text"] for block in output["blocks"])
    assert "Exact episode provenance" in evidence and "OTHER PRIVATE EPISODE" not in evidence
    assert "[00:01]" in evidence
    assert [grant.url for grant in public.broker.grants] == [EPISODE, FEED, TRANSCRIPT]
    assert all(grant.purpose == "transcript" and grant.account == "public" and grant.denied_urls
               for grant in public.broker.grants[1:])
    assert output["completeness_evidence"]["ordered_block_ids"] == [block["block_id"] for block in output["blocks"]]


def test_mismatched_or_ambiguous_episode_is_not_followed(tmp_path):
    public = collector(tmp_path, Broker(feed=rss(link="https://example.com/unrelated")))
    output = read(SelectedCollector(public, None, False).capture(ReadGrant(EPISODE)))
    assert not output["complete"] and output["body_markdown"] == ""
    assert [grant.url for grant in public.broker.grants] == [EPISODE, FEED]
    duplicate = rss().replace("</channel>", "<item><link>" + EPISODE + "</link></item></channel>")
    assert parse_feed(feed_request(duplicate))["status"] == "episode-unverified"


def test_no_advertised_feed_is_not_guessed_and_complete_page_needs_no_lookup(tmp_path):
    public = collector(tmp_path)
    public.broker.responses[EPISODE] = (PAGE.replace('<link rel="alternate" type="application/rss+xml" href="' + FEED + '">', ''), "text/html")
    output = read(SelectedCollector(public, None, False).capture(ReadGrant(EPISODE)))
    assert output["metadata"]["transcript_lookup"] == "publisher-feed-not-advertised"
    assert len(public.broker.grants) == 1
    public.broker.responses[EPISODE] = (PAGE.replace('</main>', '<section id="transcript"><p>Existing spoken words.</p></section></main>'), "text/html")
    output = read(SelectedCollector(public, None, False).capture(ReadGrant(EPISODE)))
    assert output["complete"] and len(public.broker.grants) == 2


@pytest.mark.parametrize("extra", [
    '<!DOCTYPE rss [<!ENTITY x "unsafe">]>',
    '<!DOCTYPE rss SYSTEM "file:///etc/passwd">',
])
def test_xml_external_entities_and_expansion_rejected(extra):
    with pytest.raises(ValueError, match="unsafe-podcast-feed"):
        parse_feed(feed_request(extra + rss()))


def test_only_exact_namespace_existing_text_and_full_transcripts_selected():
    assert parse_feed(feed_request(rss(mime="audio/mpeg")))["transcripts"] == []
    assert parse_feed(feed_request(rss().replace('https://podcastindex.org/namespace/1.0', 'https://evil.example/namespace')))["transcripts"] == []


def test_matching_item_comments_remain_in_screening_evidence():
    assert "REVIEW COMMENT" in parse_feed(feed_request(rss(extra="<!-- REVIEW COMMENT -->")))["evidence"]
    assert parse_feed(feed_request(rss().replace('type="text/plain"', 'type="text/plain" rel="captions"')))["transcripts"] == []


def test_redirect_and_rejection_decisions_are_not_swallowed(tmp_path):
    public = collector(tmp_path)
    original = public.broker.fetch
    def fetch(grant, destination):
        if grant.url == FEED:
            raise FetchError("redirect-grant-required", pending_redirect={"target_url": "https://new.example/feed"})
        return original(grant, destination)
    public.broker.fetch = fetch
    with pytest.raises(FetchError, match="redirect-grant-required"):
        SelectedCollector(public, None, False).capture(ReadGrant(EPISODE))


@pytest.mark.parametrize("mime,text,expected", [
    ("text/plain", "[00:02] Alice: Hello.\n00:04 Bob: Again.", "Alice: Hello.\nBob: Again."),
    ("text/vtt", "WEBVTT\n\n00:00.000 --> 00:02.000\n<v Alice><b>Hello.</b></v>\n\n00:02.000 --> 00:04.000\nAgain.\n", "Alice: Hello.\n\nAgain."),
    ("application/x-subrip", "1\n00:00:00,000 --> 00:00:02,000\nHello, Bob.\n", "Hello, Bob."),
    ("application/json", '{"version":"1.0.0","segments":[{"startTime":0,"endTime":2,"speaker":"Alice","body":"Hello."}],"unknown":"REVIEW ORIGINAL"}', "Alice: Hello."),
])
def test_existing_text_formats_strip_timing_and_preserve_original_screening_evidence(mime, text, expected):
    result = parse_transcript(transcript_request(text, mime))
    assert result["body_markdown"] == expected and result["complete"]
    assert any(block["text"] == text and not block["emit"] for block in result["blocks"])


@pytest.mark.parametrize("text,mime", [
    ("<html><body>Login required</body></html>", "text/plain"),
    ('{"version":"1.0.0","segments":[{"body":"No timing"}]}', "application/json"),
    ("1\n00:00:00,000 --> 00:00:02,000\nHello\n\n2\ntruncated", "application/srt"),
])
def test_invalid_or_truncated_files_are_not_published(text, mime):
    with pytest.raises(ValueError):
        parse_transcript(transcript_request(text, mime))


def test_incomplete_response_cannot_become_complete_transcript():
    request = transcript_request("Existing words")
    request["response_complete"] = False
    assert not parse_transcript(request)["complete"]
