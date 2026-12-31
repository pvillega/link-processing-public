"""Bounded acquisition of source-owned embedded text; no reference traversal."""
from dataclasses import replace
from uuid import uuid4

from ..contracts import canonical_json, strict_json, PipelineError
from ..security.launcher import WorkerResult
from ..security.promotion import seal_bytes
from .adapters import ExtractionHandle, AdapterError
from .egress import ReadGrant, FetchError
from .pacing import PacingStopped
from .scope import EMBEDDED_YOUTUBE_REASONS
from .url_policy import parse_url


def read_worker(result):
    if not result.ok or result.output is None:
        raise PipelineError(str(result.code), getattr(result, "diagnostic", None))
    try:
        return strict_json(result.output.read(), max_bytes=64 * 1024 * 1024)
    finally:
        result.output.close()


def reseal(handle, value):
    return replace(handle, worker_result=WorkerResult(handle.worker_result.code,
        seal_bytes(canonical_json(value), 64 * 1024 * 1024), handle.worker_result.runtime_sha256))


class EmbeddedResources:
    def __init__(self, public, browser):
        self.public, self.browser = public, browser
        self.attachments = {}

    def complete(self, handle, grant):
        if not handle.worker_result.ok:
            return handle
        if handle.adapter == "attachment":
            return self.document_text(handle)
        page = read_worker(handle.worker_result)
        objects = page.get("metadata", {}).pop("embedded_objects", [])
        # This is discovery, not an acquisition allowance. The sealed worker
        # output is byte bounded; attachment attempts are budgeted only after
        # the pipeline has chosen a content representation.
        if not isinstance(objects, list):
            raise PipelineError("invalid-embedded-objects")
        source = handle.resolved_url or (handle.fetch_result.resolved_url if handle.fetch_result else grant.url)
        visits=list(handle.visited_urls or (handle.fetch_result.visited_urls if handle.fetch_result else (source,)))
        roles=list(handle.visit_roles or ('original',)+('same-document-page',)*(len(visits)-1))
        videos=page.get('metadata',{}).pop('embedded_dom_videos',[])
        dom_complete=set()
        if videos:
            extra=read_worker(self.public.dispatcher.scope({'platform':'embedded-captions','url':source,'videos':videos}))
            dom_complete={item['video_index'] for item in extra.get('metadata',{}).get('video_transcripts',[]) if item.get('status')=='available'}
            page=read_worker(self.public.dispatcher.scope({'platform':'embedded-merge','page':page,'extra':extra,'source_url':source}))
        seen = set()
        for obj in objects:
            kind = url = None
            try:
                kind = obj["kind"]
                if kind=='unsupported-object':
                    page.setdefault('capture_limitations',[]).append('embedded-content-unavailable')
                    continue
                if kind=='unsupported-video':
                    if obj.get('native') and obj.get('video_index') in dom_complete: continue
                    page.setdefault('capture_limitations',[]).append('embedded-video-captions-unavailable')
                    continue
                url = parse_url(obj["url"], derived=True).url
                if (kind, url) in seen:
                    continue
                seen.add((kind, url))
                if kind in {"document","image"}:
                    candidate = str(uuid4())
                    self.attachments[candidate] = (url, grant, kind)
                    page.setdefault("media", []).append({"kind": kind, "url": source, "asset_url": url,
                        "caption": obj.get("caption", "Embedded image" if kind=="image" else "Embedded document"), "available": True,
                        "download_candidate_id": candidate, "trust": "untrusted", "inspection": "deferred"})
                    continue
                if kind == "caption":
                    if obj.get('video_index') in dom_complete:
                        continue
                    target = self.public.dispatcher.quarantine / (str(uuid4()) + ".caption")
                    response = self.public.broker.fetch(ReadGrant(url, purpose="transcript",
                        expected_content_types=("text/vtt", "application/x-subrip", "text/plain"),
                        approved_redirects=grant.approved_redirects,
                        redirect_allowed_hosts=grant.redirect_allowed_hosts, denied_urls=grant.denied_urls), target)
                    visits.extend(response.visited_urls)
                    roles.extend(['transcript']*len(response.visited_urls))
                    text = target.read_bytes().decode("utf-8-sig")
                    # HTML track sources are timed captions, never an arbitrary text file.
                    mime = "text/vtt" if text.lstrip().startswith("WEBVTT") else "application/x-subrip"
                    extra = read_worker(self.public.dispatcher.scope({"platform": "podcast-file", "url": source,
                        "title": "Embedded video subtitles", "transcript_url": response.resolved_url,
                        "content_type": mime, "language": obj.get("language", ""), "text": text,
                        "response_complete": response.response_complete}))
                elif kind in {"youtube","x-article","x-inline-article"}:
                    if self.browser is None:
                        raise PipelineError("embedded-transcript-browser-required")
                    capture = self.browser.capture_inline_article if kind=='x-inline-article' else self.browser.capture
                    embedded_handle = capture(ReadGrant(url,
                        approved_redirects=grant.approved_redirects,
                        redirect_allowed_hosts=grant.redirect_allowed_hosts,
                        denied_urls=grant.denied_urls))
                    extra=read_worker(embedded_handle.worker_result)
                    if not extra.get('complete') or not extra.get('body_markdown'):
                        raise PipelineError('embedded-transcript-incomplete')
                    # Queue only owned objects from this separately scoped article.
                    nested=extra.get('metadata',{}).pop('embedded_objects',[])
                    if not isinstance(nested,list):raise PipelineError('invalid-embedded-objects')
                    objects.extend(nested)
                    acquired=embedded_handle.visited_urls or (url,)
                    visits.extend(acquired);roles.extend(['same-document-page' if kind in {'x-article','x-inline-article'} else 'transcript']*len(acquired))
                else:
                    raise PipelineError("unsupported-embedded-object")
                if not extra.get("complete"):
                    raise PipelineError("embedded-transcript-incomplete")
                # Merge through an isolated worker so source evidence and exact body
                # mapping are rebuilt before ordinary source/output review.
                page = read_worker(self.public.dispatcher.scope({"platform": "embedded-merge",
                    "page": page, "extra": extra, "source_url": url, "include_candidates": kind in {'x-article','x-inline-article'}}))
            except (ValueError, KeyError, PipelineError, FetchError, AdapterError, PacingStopped) as error:
                if isinstance(error, FetchError) and error.code == "content-rejection-latched":
                    raise
                if isinstance(error, AdapterError) and error.code in {'browser-target-changed','browser-batch-action-budget'}:
                    raise
                if isinstance(error, PacingStopped) and error.code not in EMBEDDED_YOUTUBE_REASONS:
                    raise
                if kind == 'youtube' and url is not None and grant.optional_youtube_embeds:
                    reason = getattr(error, 'code', '')
                    if reason not in EMBEDDED_YOUTUBE_REASONS:
                        reason = 'embedded-transcript-unavailable'
                    # Keep the complete page, original embed link and an explicit
                    # gap. This grants no redirect, challenge retry or new hop.
                    page = read_worker(self.public.dispatcher.scope({
                        'platform': 'embedded-youtube-unavailable', 'page': page,
                        'url': url, 'reason': reason}))
                    continue
                if isinstance(error, PacingStopped): raise
                if isinstance(error, FetchError) and error.pending_redirect: raise
                if isinstance(error, AdapterError) and error.code in {'bot-challenge','browser-target-changed','browser-batch-action-budget'}: raise
                page.setdefault("capture_limitations", []).append("embedded-content-unavailable")
        return replace(reseal(handle, page),visited_urls=tuple(visits),visit_roles=tuple(roles))

    def attachment(self, candidate):
        if candidate in self.attachments:
            url, original, kind = self.attachments[candidate]
            target = self.public.dispatcher.quarantine / (str(uuid4()) + ".attachment")
            response = self.public.broker.fetch(ReadGrant(url, purpose="attachment",
                approved_redirects=original.approved_redirects,
                redirect_allowed_hosts=original.redirect_allowed_hosts, denied_urls=original.denied_urls,
                expected_content_types=("image/png","image/jpeg","image/webp","image/gif") if kind=='image' else
                    ("application/pdf", "application/vnd.openxmlformats-officedocument.presentationml.presentation")), target)
            handle = ExtractionHandle(self.public.dispatcher.binary(target.read_bytes(), response.content_type),
                                      response, "attachment", "file_type_probe")
        else:
            if self.browser is None:
                raise PipelineError("media-unavailable")
            handle = self.browser.capture_attachment(candidate)
        return self.document_text(handle)

    def document_text(self, handle):
        """Use the same isolated parser for standalone and embedded documents."""
        content_type=handle.fetch_result.content_type
        if content_type in {"application/pdf", "application/vnd.openxmlformats-officedocument.presentationml.presentation","image/png","image/jpeg","image/webp","image/gif"}:
            wrapper = read_worker(handle.worker_result)
            try:
                image=content_type.startswith('image/')
                extract=self.public.dispatcher.image_text if image else self.public.dispatcher.document_text
                extracted = read_worker(extract(handle.fetch_result.path.read_bytes(), content_type))
                wrapper["extracted_image" if image else "extracted_document"] = extracted
            except (PipelineError, AdapterError):
                wrapper["extraction_limitation"] = "image-text-extraction-failed" if content_type.startswith('image/') else "embedded-document-extraction-failed"
            return reseal(handle, wrapper)
        return handle
