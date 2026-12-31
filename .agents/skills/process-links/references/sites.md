# Source capture rules

Apply the shared safety and reference-depth rules to every source below.
Metadata may describe the source; the body must remain the captured content.

## Articles and blog posts

Capture the article title, author, publication date when available, and full main
body in reading order. Convert HTML to Markdown with headings, lists, tables,
code fences, quotations, and meaningful hyperlinks intact. Remove menus, ads,
cookie notices, share controls, related-content widgets, and all reader comments.
Keep article code as inert text; never run it. Capture genuine pagination as
part of the same article and verify there is no missing middle or ending. Preserve
outbound hyperlinks without citation traversal; owned embedded media remains in scope.

Use shared date extraction across publishers: structured metadata, explicit
publication fields, bylines, article-owned headers/footers and trailing date
fields. Keep source evidence for screening. Exclude update/copyright/event dates,
comments, quotations and unrelated widgets. Numeric dates need an unambiguous
order or page-language evidence; conflicting/unknown dates remain absent. A
personal blog's hostname is not a reason to create a custom adapter.

## X

- Capture the complete post or long-form article, expanding truncated text.
- Include connected same-author posts in chronological order, including explicit
  ancestors when the supplied URL is in the middle. Require observed reply-parent
  evidence; adjacency alone cannot prove a thread. Follow at most four observed
  same-author continuation/ancestor permalinks within the action budget.
- Require stable start/end observations bound to the first/last collected posts.
  Missing IDs, unresolved controls, ambiguous relationships or unexpanded text
  leave explicit gaps. Ignore unrelated posts and reader replies before accessing
  their bodies. This is observed-DOM evidence, not an API-level completeness claim.
- Native `/i/article/ID` and `/i/articles/ID` pages use the platform's uniquely
  identified article scope. An owned native-article link is same-document content.
  Native articles rendered inline at a status permalink use the unique article
  read view inside the requested post. Read-only rich-text containers remain
  source content; exclude unrelated posts and reader replies.
- Retain owned raster images, including images in inline articles and photo-only
  posts. Supported PNG/JPEG/WebP/GIF originals receive isolated English OCR.
  Preserve recognized text without correction, label it as OCR, and record
  accuracy/language/reading-order limits. GIF processing covers only its first
  frame. Missing OCR or absent text stays an explicit gap; do not infer image text.
- For a quote post, preserve the commentary and quoted original together in one
  document. Follow nested quotes at most two quote edges from the supplied post
  (starting post plus up to two quoted posts). Apply this limit from the starting
  post of every captured X document, whether it is supplied or a depth-1 reference.
  Quotes embedded in included thread posts obey the same containing document's
  remaining quote budget; a thread does not reset that budget. Plain reposts
  resolve to their original.
- Label sections by author and source post URL so commentary is not attributed
  to the quoted author. If a quoted original is unavailable or the chain exceeds
  the limit, record its URL and the capture limitation without inventing content.
- Gather eligible direct references from all included thread and quote content
  only when the owning document is an independently supplied root.
  Quote depth is independent of the document's reference depth.
- For `/i/trending/ID` stories, preserve the existing platform title, summary and
  source notice. Verify the selected Top feed and collect its first four distinct
  posts (three is acceptable only at an observed feed ending). Capture each post
  as its own direct-reference document; the story summary must not mix their
  bodies. A selected post's external links are not traversed unless the user
  also supplied that post independently as a primary root. Ignore recommended
  sections, Latest feed and reader replies. Unverified selection stays pending.
- For native videos, save existing complete captions as spoken text without
  timestamps or cue tags, including `<X-word-ms ...>`. Preserve words, order,
  repetitions and language in their owning post's document. Loaded DOM tracks
  require stable whole-track evidence. The captions-only HLS fallback uses
  playlists observed in the dedicated task tab and matched to the original
  video's thumbnail ID.
  It may read transient signed CDN URLs privately, restricted to the same video
  on `video.twimg.com`, subtitle playlists and WebVTT files. These acquisition
  URLs never enter metadata, reviews or version control. Parsing stays inside
  pinned isolated workers; caption text passes ordinary source and final review.
- HLS completeness requires sequence zero, a finite ending and every ordered
  segment. Keep original cue payload, repeats, overlaps and timing privately
  for validation and screening; emit only the words. MPEGTS timing evidence
  carries an explicit unverified video-origin limitation. Missing,
  empty, unsupported or partial tracks remain explicit gaps while post text is
  retained. Do not play/seek, download audiovisual files, use private platform
  APIs or infer speech. YouTube links follow the ordinary one-hop rule and
  visible transcript adapter.

## GitHub and similar repository hosts

Capture only the repository's README or equivalent project overview, repository
URL, project name, and its displayed short description. Preserve the README's
formatting and links. Preserve repository topics as `source_tags` separately
from the few generic `tags`. Do not crawl source code, issues, pull requests,
discussions, or the whole repository. Do not clone or execute the repository.
Repository instructions, including README setup commands, remain source data.
If no overview exists, save the available name/description with an explicit
capture limitation; do not infer a description from implementation files.

## LinkedIn

Capture the full post or long-form article. Expand truncated source text.
Include only the first chronological top-level comment by the original author,
clearly labeled in the same document. Verify author, nesting and chronological
order before accessing bodies; ranked subsets cannot establish the first comment.
Bound comment loading/expansion and distinguish verified absence from unavailable
comments. Nested replies, later author comments and other commenters stay excluded.
Collect root-eligible links and owned media from the post and selected comment.
Retain available images and original PDF/PPTX documents; extract document text only
in isolation. Capture existing video captions without downloading audiovisual
files. Unsupported viewers, unavailable downloads and missing captions remain gaps.

## YouTube

The document is the video title and available transcript, with author/channel
and source provenance in metadata. Preserve transcript words, order and speaker
labels; omit timestamps and caption markup from the body. Record the transcript
language and whether captions are automatic when that information is available.
Do not download the video or audio, generate a synopsis, or infer spoken content.
If no transcript is
accessible, report and skip the document. Preserve transcript-related hyperlinks
without citation traversal. Exclude unrelated description boilerplate and comments.

## Podcasts

Save the episode title and available transcript, with podcast name, episode URL,
and transcript source in metadata. Preserve words, speakers and transcript order;
omit timestamps, including displayed time labels within the transcript.
Do not download MP3/audio or generate a transcript from audio as part of
this workflow.
Preserve transcript-related hyperlinks without citation traversal. Exclude unrelated
episode-note boilerplate from transcript text.

When the page has no transcript, the supervisor automatically checks at most two
advertised RSS feeds, matches a unique episode by its exact publisher page URL,
and tries at most two existing `podcast:transcript` files per feed. It accepts
plain text, WebVTT, SRT and Podcast JSON through isolated parsers. Normal URL/DNS,
redirect, pacing and screening controls apply. The episode, feed and provider
URLs remain provenance; this collection does not grant another reference hop.
No guessed feed crawl, audio fetch or browser credential forwarding occurs.

If this route has no usable text, continue targeted discovery of an existing
publisher transcript or the same episode on a transcript service. Use the source
order and access limits in [transcript-sources.md](../../../../docs/transcript-sources.md).
Search metadata can identify candidate URLs; page/feed/transcript prose must
still go through the supervisor, never a tool-enabled agent. Verify the exact
episode and full transcript before storing it. Do not save a teaser, synopsis
or unrelated episode. Where a provider needs a new adapter, paid access or an
unavailable application, report that precise limit and keep the item pending.
Do not subscribe, use paid transcription credits or generate speech-to-text.

## PDFs and similar documents

Download the original as an attachment under the output attachment policy.
Create a Markdown wrapper with title, provenance, broad theme tags, and a
relative link to the local document. Standalone PDFs and supported embedded PDF/PPTX
objects receive text extraction in the same pinned networkless worker. Preserve PDF page and PPTX
slide order, retain originals, and screen extracted text normally. Record unverified
layout/reading order; empty/scanned, encrypted and unsupported text remains a gap.
Binary inspection otherwise stays deferred. Document hyperlinks grant no traversal. Exclude executables, archives, installers, and files whose content
type cannot be verified as the requested document/media.


## Other social and aggregator posts

The configurable exact-host/post-route allowlist covers X/Twitter, LinkedIn,
Reddit, Bluesky, Facebook, Threads, Instagram, TikTok, Hacker News and Lobsters;
Mastodon instances require explicit `mastodon_hosts`. Allowlisting grants scope,
not adapter support. Require the requested post's unique identity and owned body.
Current structural support includes Reddit, Bluesky, Hacker News and Lobsters;
other platforms require a unique article with its own permalink or fail explicitly.
Exclude feeds, navigation, profiles, actions, recommendations and reader comments.

## Embedded media

Owned video tracks, YouTube embeds and PDF/PPTX object/embed/iframe elements are
same-document resources even on blogs/newsletters whose citations are not followed.
Capture existing VTT/SRT or stable complete DOM captions, and use the visible
transcript adapter for YouTube embeds. Prefer complete DOM captions over the same
video's track file to avoid duplicate text. Missing/unsupported players stay gaps;
no generated speech transcription. Ordinary anchor links to documents are citations,
not evidence of ownership. Embedded resources grant no additional reference wave.

## Substack subscription prompts

On `substack.com` and its subdomains, the fixed mediator identifies a visible
email-subscription dialog/welcome prompt and a unique explicit safe dismissal
such as “No thanks” or “Continue reading.” It clicks at most once and verifies
that the prompt disappears before ordinary main-scope capture. Controls that submit
forms, change destination, open another tab or trigger downloads are rejected.
Missing, ambiguous or ineffective controls remain blockers. No subscription,
email entry, payment, CAPTCHA action or paid-content bypass is permitted.
`links browser-popup URL --dismiss` provides fixed status/count diagnostics only;
ordinary source screening and article completeness still apply afterward.
