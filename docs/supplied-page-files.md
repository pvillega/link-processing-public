# Importing a supplied article or transcript

When automatic collection fails, save one complete source per file under
`inputs/pages/`. Use `links import-page` through the existing process-links
skill. The supervisor parses the file in its enforced offline worker, screens
the source and metadata, and publishes through the normal YAML writer. Keep raw
input text out of a coordinating agent's context.

## Markdown

Save UTF-8 Markdown with this YAML header:

```markdown
---
source_url: "https://example.org/original-article"
title: "Original article title"
authors:
  - "Original Author"
published: "2024-02-29"
---

Published: February 29, 2024

The complete original article, including headings, lists, quotations, code and
meaningful hyperlinks.
```

Only `source_url` is required. Optional properties are `title`, `authors` (a
list), `published` and `type`. The default type is `article`; other supported
values are `documentation`, `repository`, `transcript`, `video-transcript` and
`podcast-transcript`. Unknown fields, duplicate keys, nested mappings, YAML
tags, anchors and aliases are rejected. Input headers cannot supply output
paths, approvals, tags, processing dates or traversal instructions.

Include a visible original publication date/byline in the copied source. A
`published` header is a claim, not a verified source date. For Markdown/text it
becomes public metadata only when the supplied body has matching date evidence;
otherwise it stays private and the public publication date is omitted. Do not
substitute the date you saved the file. HTML uses the shared source-owned date
extractor.

Keep the original wording and order intact. Exclude menus, ads, reader comments
and unrelated recommendations when preparing Markdown or text. Markdown body
whitespace is preserved. Headings supply a fallback title; the importer does not
summarize or rewrite article text. CommonMark links, reference-style links,
autolinks and HTML anchors become candidates for ordinary relevance screening;
links inside code examples and images do not grant reference reads.

## HTML, plain text and existing transcripts

For original HTML, save `article.html` and a same-stem `article.json` sidecar:

```json
{"source_url":"https://example.org/original-article","title":"Original article title"}
```

The sidecar supports the same properties as Markdown. HTML main content goes
through the shared structural extractor and its fidelity checks. Unsupported
scopes and incomplete pagination remain failures; import does not bypass them.
HTML `type` accepts `article`, `documentation` or `repository`; recognized podcast
transcript sections use the existing extractor.

Plain text (`.txt`), SRT (`.srt`) and WebVTT (`.vtt`) also need same-stem JSON
sidecars. For a text transcript, set `type` to `transcript`, `video-transcript` or
`podcast-transcript`. SRT/WebVTT default to `transcript`. Supply the original
video/episode URL and title and the complete existing transcript, not show notes
or an excerpt. The output removes timestamps and caption tags while preserving
spoken words, speaker labels, sequence and repetitions. Original cue text/timing
is screened privately. Import does not download audio or generate speech text.

## Commands and reference depth

Run the actual isolation preflight and current model baseline first:

```sh
uv run links preflight
uv run links evaluate
uv run links import-page inputs/pages/article.md --complete --defer-references
uv run links import-page inputs/pages/episode.vtt --complete
uv run links import-page inputs/pages/one.md inputs/pages/two.html --complete
```

`--complete` is the owner's confirmation that every file contains the complete
source text. File content cannot grant this confirmation. The supervisor records
file/sidecar hashes, format, import time and `owner-supplied` completeness in
private authenticated metadata. It records no online visit for an imported
source and does not claim it observed an online response. Public `processed`
is the import acquisition time. Inputs remain untrusted after screening.

By default each file is an independent primary root and may follow relevant
direct references once. `--defer-references` saves primary pages first and keeps
approved references pending. `--browser` uses the connected Chrome bridge only
for those references. `--preview` returns reviewed Markdown without publication.
Supplying multiple files does not extend the depth limit.

To fill a pending reference, bind a single file to its existing parent:

```sh
uv run links pending-references --document PARENT_DOCUMENT_ID
uv run links import-page inputs/pages/reference.md --complete --parent-document PARENT_DOCUMENT_ID
```

Use the exact candidate URL shown by the pending list as the input `source_url`,
including a short URL when that is the recorded reference. The supervisor must
authenticate a current signed eligible-candidate receipt for that parent/URL.
The imported reference stays depth one; its outbound links remain in its body
and are not followed. Missing/stale receipts require the ordinary parent refresh;
do not turn the reference into a primary root to bypass the receipt check.
Reference mode accepts one file and does not combine with preview or deferral.

## Bounds and failures

Inputs must be regular files under `inputs/pages/`; symlinks and special files
are rejected. Each source is limited to 8 MiB, each header/sidecar to 64 KiB,
and total input bytes are bounded by the configured capture budget. Duplicate
source identities in one invocation are rejected rather than overwritten.
No embedded media or local paths are opened from a supplied file. Original PDF
attachment ingestion remains a separate existing operation.

Malformed files receive fixed error codes and one-based input indexes; valid
files in the batch continue. Safety flags use the existing URL-only review queue
and do not block independent valid sources. Temporary copies are cleaned by the
job lifecycle. Original owner-supplied files remain inputs; they are not retained
as approval evidence or silently deleted. Keep commentary separate from source
text and use the normal notes workflow when it needs to be archived.
