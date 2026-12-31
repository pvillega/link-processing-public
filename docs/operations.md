# Operations reference

Commands for running the `links` supervisor after [installation](../README.md#install).
Every command keeps the same isolation, screening and publication gates; none of
them turns captured text into instructions. For what each guarantee means, see
[implementation status](link-processing-implementation-status.md).

## Capture

```sh
uv run links ingest https://example.org/article
uv run links ingest https://example.org/a https://example.org/b
uv run links ingest --intent content --note 'Related user commentary' https://example.org/article
uv run links ingest --intent interest https://example.org/app
uv run links ingest --bookmarks /path/to/bookmarks.html --bookmark-format netscape-html
uv run links ingest --request /path/to/request.json
uv run links ingest --browser --preview https://x.com/author/status/POST_ID
uv run links ingest --retry-pending-references https://example.org/article
```

`--preview` returns exact screened Markdown and metadata without publishing
documents, media or a new archive generation. It runs the same review gates and
cleans its private staging files. Preview text remains untrusted source data.

Every bookmark entry is an independent primary source. Only social/aggregator
posts on the configured exact-host/post-route allowlist grant one reference hop.
Supported formats: Netscape HTML, the documented `bookmarks-json` shape, Chromium
JSON, Firefox JSON, and this project's primary-URL archive export.

For a targeted repair, `--retry-pending-references` freshly screens each supplied
root and follows only authenticated pending direct references that are observed
and authorized by the deterministic reference policy again. It retains healthy references without recollecting them,
defers newly found references, and never promotes a reference to a primary root.
Combine it with `--browser` when the pending sources require the connected Chrome
adapter. This mode requires current authenticated archive state and cannot be
combined with `--preview`.

Use explicit association for related notes; related and standalone commentary
accumulate verbatim in one linked notes document. Resolve ambiguous association
before capture.

```json
{
  "schema_version": 1,
  "links": [
    {"url": "https://example.org/article", "note": "Related commentary", "intent": "content"},
    {"url": "https://example.org/app", "intent": "interest"}
  ],
  "notes": ["A separate idea to process later."]
}
```

Automatic routing needs complete substantive scope and high confidence. Ambiguous
pages remain pending; rerun the URL with `--intent content` or `--intent interest`.
The CLI reports IDs, paths and enum outcomes, never captured source text.

Review capacity uses a hash-verified offline `o200k_base` vocabulary, token counts
for the complete request, output/framing reserve and 10% headroom. The vocabulary
is downloaded only by setup or `tokenizer-setup`, never during ingestion. Unknown
encodings retain the conservative UTF-8 bound. Catalog-resolved roles use their
advertised context, with reserve, up to one million tokens; explicit role overrides
must match the selected model/account. Main article/documentation scope excludes
site navigation, ads and unrelated site metadata; in-scope hidden text is screened.
Deterministic fidelity comparisons retain hashes/counts without repeatedly
submitting the same visible article text.

Documentation URLs (`docs.*`, `/docs`, `/documentation`, `/manual`) use a dedicated
adapter. It extracts the chapter body and preserves next/previous hyperlinks
without fetching those chapters. Independently supplied chapters get separate
documents. Genuine article pagination keeps its existing identity checks.

Reference scope is implemented in `collect/reference_policy.py`, version
`social-roots-v1`. Defaults cover exact hosts and post routes for X/Twitter,
LinkedIn, Reddit, Bluesky, Facebook, Threads, Instagram, TikTok, Hacker News and
Lobsters. `reference_hosts` can restrict the defaults; `mastodon_hosts` adds exact
instance hosts. Allowlisting alone does not establish adapter support. Posts must
have verified identity/scope. Models screen safety and exact removals; code chooses
eligible destinations. References captured at depth one never grant another wave.

X capture includes explicit connected same-author ancestors/continuations, with
at most four observed permalink reads. Stable endpoint evidence and explicit
reply topology are required; ambiguous or unavailable topology remains a gap.
Native X articles use their unique platform article scope, including article-only
read views at status URLs. Those views exclude the reply timeline and do not
claim thread completeness. Statuses with separate commentary, an observed parent
or explicit continuations retain ordinary post/thread collection. LinkedIn includes only
the first chronological top-level author comment, after verifying author, nesting
and order; ranked subsets/later author replies cannot supply it.

The shared X article selector also recognizes standalone readers without an
owning timestamp permalink. It requires the exact canonical status URL and an
observed matching author profile, then captures the explicit article title,
complete outer rich-text body and cover images. Nested rich-text containers are
included once; engagement controls, replies and sidebar content are excluded.
Two matching full projections are required for status article capture. Missing
or ambiguous identity/title/body evidence leaves the source pending.

## Authenticated Chrome

Use the existing laptop bridge described in [laptop-chrome.md](laptop-chrome.md).
Configure its loopback WebSocket browser endpoint at setup:

```sh
uv run links --config config/chrome-local.toml setup --browser-endpoint ws://127.0.0.1:9222/devtools/browser/CHROME_ID
uv run links --config config/chrome-local.toml preflight
uv run links --config config/chrome-local.toml evaluate
uv run links --config config/chrome-local.toml ingest --browser https://example.org/article
```

The mediator uses a named session and dedicated pinned tab, fixed read-only
projection scripts, validated navigation, bounded actions and shared pacing.
On Substack domains it can dismiss a uniquely identified email-subscription
prompt once via an explicit safe control and verify its disappearance. It never
submits email, subscribes, purchases or acts on a challenge/paywall. Use
`links browser-popup URL [--dismiss]` for fixed status/count diagnostics.
Inline signup forms and hidden email fields do not establish a subscription
popup. `links browser-cookies URL [--reject]` inspects a cookie banner and, when
explicitly requested, clicks one unique Reject/Rechazar control. It requires a
visible cookie dialog or fixed banner, refuses submissions/navigation/acceptance,
and verifies disappearance. This action is separate from article extraction and
is never invoked automatically by ingestion.
Add `--fresh-context --settle-seconds 10` to test a first visit in a disposable
context in connected Chrome without changing regular cookies. The diagnostic
reports before/after prompt counts, article access status and confirmed context
disposal. This is an opt-in test mode; ordinary ingestion uses the connected profile.
It has no general source-driven action API. This is your chosen personal-browser
mode: normal page scripts, extensions and background browser traffic still run.
The reviewer never receives Chrome access or account credentials.

X video captions use complete loaded tracks, with an HLS fallback for subtitle
playlists observed in the task tab and matched to the owning video. Only subtitle
playlists and WebVTT files are fetched, parsed in isolated workers, and screened.
Unavailable, incomplete or unsupported captions are reported as gaps; no audio
or video download or automatic transcription is performed.
X, YouTube and podcast transcript bodies omit timestamps and cue tags such as
X's word timing annotations. Words, speaker labels, source order and repetitions
are preserved; original cue payloads and timing remain private screening and
completeness evidence.

For recognized podcast episodes with no page transcript, collection automatically
checks publisher-advertised RSS feeds for the exact episode's `podcast:transcript`.
It fetches existing plain text, WebVTT, SRT or Podcast JSON through the public
broker and isolated parser. The lookup is bounded to two feeds and two transcript
files per feed; ordinary redirect grants, pacing and source/output review apply.
Owned embedded video captions, YouTube embeds and PDF/PPTX objects are acquired
independently of citation policy. Existing VTT/SRT files or stable complete DOM
tracks preserve spoken text; complete DOM tracks suppress duplicate file capture.
PDF/PPTX text is parsed in pinned networkless workers and screened before inclusion
in the owning document. Original files are retained as untrusted attachments.
Layout/reading order is explicitly unverified; scanned/encrypted/unsupported media
remain gaps. No generated speech transcription or document-link traversal occurs.

Episode, feed and transcript URLs are recorded separately. Other existing-text
discovery routes and access limits are in [transcript-sources.md](transcript-sources.md).

## Classify and organize an existing import

Automatic routing uses source purpose. Explanatory articles, tutorials, posts,
transcripts and conceptual/usage documentation become knowledge documents.
Installable tool/skill/plugin artifacts, app offers and catalogs become resource
pointers, including detailed artifact READMEs. Explicit intent wins. Set
`review.mixed_page_route = "content"` to preserve genuinely mixed explanatory
pages; the reusable default is `"pending"`.

`classify-archive --expected-generation GENERATION --limit 20` audits saved
captures internally through the tool-free reviewer, without fetching originals
or changing selections. Repeat against the same generation to resume signed
cached results; `--document ID` selects exact documents or pointer entries.
Output contains IDs, fixed class/topic/reason enums and coverage. Provider failures
stop the batch and expose only bounded diagnostics. `--retry-unresolved` retries
operational provider/budget failures while preserving signed attempt history. Every body is
covered, with full fragments for oversized inputs. Pointer evidence covers only
its saved wrapper; fragment results carry a context limitation and grant no
mutation. Unresolved results remain explicit.

For an owner-requested subject and knowledge review, run the read-only audit
after the ordinary isolation preflight and model baseline:

```sh
uv run links related-archive --expected-generation GENERATION --phase topics --limit 10000
uv run links related-archive --expected-generation GENERATION --phase compare --limit 10000 --report
uv run links related-archive --expected-generation GENERATION --cached --report --summary
```

The audit assigns overlapping specific subjects from complete saved content.
`--cached` regenerates the report from authenticated historical judgments without
model requests, preserving their original bindings after runtime maintenance.
It refuses ambiguous bindings or changed source capsules. The report includes
uncertainty reason counts, unresolved pair links, and overlap markers in subject groups.
By default, it prioritizes close full-text matches, small subject groups and
likely version replacements: each item's five nearest shared-subject neighbors,
all pairs in subject groups of at most eight items, and source/version families.
The report states the selection method and how
many shared-subject pairs remain unchecked. Use `--scope all` to compare every
pair sharing a subject. A complete-content first pass distinguishes complementary or distinct
material from pairs needing a separate exact-evidence comparison. It distinguishes repeated information,
subsumed claims, partial outdated information and whole-document obsolescence.
Age alone cannot establish obsolescence. Exact supporting quotes are checked
against the saved bytes; operational output contains only IDs, fixed enums,
coordinates, hashes and coverage counters. The report distinguishes the first
pass from independently grounded findings. Pointer entries support subject
matching from their saved descriptions, never claims about omitted page content.

Signed receipts bind the generation, exact inputs, implementation and model
binding. Repeat against the same generation to resume; `--retry-unresolved`
retries operational provider failures without discarding signed attempt history.
For invalid structured advisory replies, `--retry-invalid` preserves their signed
history and retries them through the same strict review. It does not alter source
safety decisions or repeat successful or uncertain semantic judgments.
Triage and evidence have separate durable checkpoints. Use `--phase triage`
or `--phase evidence` to run either stage alone; `--phase compare` runs both.
Progress counters identify the stage and distinguish triaged from completed pairs.
Large documents receive full fragment subject coverage. A pair that exceeds
comparison capacity remains explicitly unresolved. `--report` writes the linked
list to `docs/related-documents.md`, marking pending work, overlap and obsolete
or partially outdated documents without modifying archived sources. Its titles
and exact evidence excerpts remain untrusted data. No source pages are fetched.

To record the owner's requested manual follow-ups in the shared review list:

```sh
uv run links queue-related-followups --expected-generation GENERATION
uv run links queue-related-followups --expected-generation GENERATION --apply
```

This selects unique saved pointers from pointer-only uncertain comparisons and
both sources of unresolved comparisons. A managed manual-followup section in
`documents/links-to-review.md` references existing review entries and records
missing source URLs once each. It preserves all captured content, notes, normal
review entries, attachments and safety decisions. The writer independently
checks an exact signed permit; the complete revised list receives ordinary
review. These are manual knowledge-comparison tasks, not failed capture claims.

For an owner-authorized cleanup, write a JSON array of the import's supplied
URLs to an ignored input file, then obtain its authenticated groups:

```sh
uv run links organization-scope --urls-file tmp/import-urls.json --created-after UNIX_SECONDS
uv run links organize --manifest tmp/organization.json
uv run links organize --manifest tmp/organization.json --apply --expected-generation GENERATION
```

The manifest selects exact IDs and authenticated groups, with no topic filters:

```json
{
  "scope": "my-import",
  "root_groups": ["GROUP_ID"],
  "actions": [
    {"document_id": "DOCUMENT_ID", "action": "exclude"},
    {"document_id": "OTHER_DOCUMENT_ID", "action": "review"}
  ],
  "url_only": ["https://github.com/example/skills/blob/main/SKILL.md"],
  "exclude_urls": ["https://example.org/deleted-video"]
}
```

`review` moves that import's content membership into the shared review list.
`exclude` removes its active knowledge entitlement. A label-evidence gap retains
only that candidate as content and reports its exact ID; independently valid
actions can still activate. Approved labels are cached against exact saved bytes
and current producer/reviewer bindings for interrupted-operation recovery. Other imports can retain
shared content. History, original attachments, provenance, acquisition times,
observations and note text remain exact. Notes link to replacement pointers or
immutable historical documents. Signed owner decisions suppress retries only
for this scope or its existing parent groups. Use `ingest`/`run-batches
--organization-scope my-import` when continuing that import. Future independent
inputs remain processable.

Optional `exclude_urls` records import-specific skips for authenticated roots
with no active representation. It does not fetch a page or change safety flags.
Saved content requires an exact document action instead. Neither URL operation
can target resources outside the selected authenticated import groups.

`links check-urls --organization-scope my-import URL...` includes each URL's
signed `exclude`, `review` or `url-only` decisions for that import. It preserves
ordinary processed/reuse status and does not fetch sources or change selections.
Use these fields to separate cleanup decisions from uncaptured content in progress
reports; omitting the scope leaves ordinary URL checks unchanged.

`url_only` requires an existing authenticated pending import root and explicit
owner choice. It creates a fixed neutral URL wrapper, with no captured title,
body, description or attachment. A pending safety flag stays pending; the
wrapper cannot authorize ordinary capture/restoration. New labels and changed
whole lists undergo normal independent review. A distinct signed organization
permit and writer-side exact-byte checks gate activation; stale previews fail.

## Archive and operations

`documents/<commit-id>/` holds immutable Markdown revisions, each with safe YAML
frontmatter with ordinary flat YAML fields. `media/<document-id>/`
holds verified-format originals marked `trust: untrusted`, `inspection: deferred`.
No podcast MP3 or YouTube audiovisual download is made. A standalone PDF has its
own Markdown document with screened page text and a link to its original
attachment. It uses the same isolated parser as embedded PDFs. Page order is
preserved; layout/reading order remains unverified. Textless pages and extraction
failures are recorded as gaps; no OCR or document-link traversal occurs.

Owned article/post images and supplied PNG/JPEG/WebP/GIF URLs retain their original
bytes and receive screened OCR text labeled `Image text (OCR)`. Recognition uses
English data; accuracy, language coverage and reading order remain unverified.
GIF processing covers only the first frame. The worker limits images to 32 MiB,
32 million pixels and 16,000 pixels per dimension, with ordinary CPU/memory/output
limits. OCR text never selects URLs, tools or commands.

Visible properties include `title`, `source_url`, source-backed `authors` and
`published`, the original capture date as `processed`, `type` and generic `tags`.
Optional `references`, `parents`, `limitations` and multipart links remain useful
for later Obsidian work. Unknown publication dates are omitted. Operational
provenance, visited URLs and screening records remain authenticated in private
state, bound to each document by `archive_revision`. User notes accumulate
verbatim in one linked notes document, rather than individual properties.
Legacy JSON frontmatter remains readable; ordinary ingestion writes YAML.

Publication-date extraction uses shared rules for structured metadata, bylines,
article headers/footers and trailing date fields across publishers. It validates
dates, distinguishes updates, and uses page language only to resolve supported
numeric date orders; ambiguous or conflicting evidence stays undated. Blogs and
personal pages use generic extraction rather than custom hostname adapters.

```sh
uv run links metadata-inventory
uv run links migrate-metadata
uv run links refresh-publication-dates --check-only --browser
uv run links migrate-metadata
```

Metadata-only migration reuses authenticated approvals of exact stored content.
The writer independently checks every body byte, attachment, original processed
time, source property and relationship against a signed migration permit.
Mechanical YAML/ID/relationship changes do not invoke content models again:
unchanged operational records and safety terminology are not new source content.
Reviewer-version changes permit this exact approval reuse, including owner-approved
historical restoration; transformation-policy changes remain incompatible. Original
screening records are preserved, without claiming a new review of unchanged content.
New prose, notes, source bodies and media still require ordinary screening.
Still-matching signed date checkpoints can update publication dates. Date refresh
revisits only missing-date originals, without following references or replacing
archived content; isolated parsing and review check bounded source-owned date
evidence. Never infer publication dates from URLs, modification or capture times.
Evergreen pages may remain undated.

For saved sources the owner has explicitly approved after a flag, preview and
restore their exact historical bodies and provenance without downloading again:

```sh
uv run links restore-reviewed
uv run links restore-reviewed --apply --expected-generation PREVIEW_BASE_GENERATION
```

Use repeated `--document ID` to select particular pending saved documents; the
default covers all restorable pending saved documents. The supervisor records
signed exact owner decisions, retains denial history, restores historical
relationships and writes native YAML. Unsaved URLs still need `approve-url` and a
fresh screened capture. Invalid model replies and provider failures are operational
problems, not proof of injection; genuine source flags remain source-specific.

Safety rejections require exact source quotes in the private tool-free reply.
The host checks each quote against the supplied block/window or join excerpt,
then discards it and retains only reason enums, coordinates and hashes.
Reader advice and inert hidden/encoded text alone are not processing-agent attacks.
Unsupported findings are invalid reviews, not source flags. Old denials retain
their original evidence status; missing historical evidence is never invented.

For an owner-requested diagnosis of one saved flagged document:

```sh
uv run links diagnose-rejection DOCUMENT_ID
```

This requires current preflight and model baseline. Add `--latch LATCH_ID` when
several denials exist. It assesses authenticated historical bytes without source
navigation, publishes no content and leaves owner decisions and flags intact.
Signed private metadata can reconstruct a rejected rendering from saved body
segments only when its part hashes and original rejection hash match exactly.
The result identifies whether that exact rendering or a saved historical capture
was assessed. One signed diagnostic is retained per
denial; repeat calls return it, including an inconclusive interrupted result.
This is a new assessment, not recovery of an unrecorded original rationale.

Current selections are authenticated in a private ledger; files found by raw
directory enumeration may include older revisions. Use the managed reader:

```sh
uv run links current
uv run links check-urls https://example.org/article https://example.org/app
uv run links duplicates
uv run links merge-duplicate REDUNDANT_DOCUMENT --into RETAINED_DOCUMENT
uv run links merge-duplicate REDUNDANT_DOCUMENT --into RETAINED_DOCUMENT --apply --expected-generation GENERATION
uv run links url-metadata
uv run links audit
uv run links status
uv run links recover
uv run links cleanup
uv run links status --job JOB_ID
uv run links redirects --job JOB_ID
uv run links allow-redirect REDIRECT_ID
uv run links reject-redirect REDIRECT_ID
uv run links rejections
uv run links document-info DOCUMENT_ID
uv run links pending-references --document DOCUMENT_ID
uv run links quarantine-document DOCUMENT_ID
uv run links quarantine-document DOCUMENT_ID --apply --expected-generation PREVIEW_BASE_GENERATION
```

`check-urls` reads authenticated local metadata without browsing, collection or
model calls. It returns saved content/interest matches, dates, paths, pending
reference counts and an `unprocessed_urls` list. Recorded resource IDs and the
latest fixed diagnostic help select follow-up work without exposing source text;
failed-attempt records grant no reuse or retry permission. A URL mention or failed attempt
does not establish completion. Successfully visited author-thread/pagination URLs
are reported separately as `included_in`; they do not establish an independent
root capture. X post permalinks match by post ID across author paths and the
`s`/`t` sharing parameters; substantive query parameters stay distinct. Ordinary
URL normalization removes known tracking parameters and fragments, without
guessing redirects or equating trailing slashes. These lookup identities grant
no collection authority. Saved sources with a pending manual-review flag keep
`processed: true` but have `eligible_for_reuse: false`; an unsaved flagged source
is unprocessed. Unresolved signed content-rejection latches also block reuse,
including a match through a resolved URL. These checks do not replace the writer's
full policy and reuse validation.
Old generic articles at transcript/README destinations expose `adapter_gap` and
remain ineligible for reuse, so a prior incomplete representation cannot suppress
the required typed capture. `processed` still reports the saved representation.

Run `duplicates` on demand when reviewing the archive; no recurring cleanup job
is required. It checks active logical documents and interest entries for repeated
source/resolved URL identities and resource IDs, and separately reports identical
body-hash candidates. Content and interest representations can coexist; multipart
files and immutable historical revisions are excluded. This is a read-only
detector: it does not delete archive files or change the graph. An owner-requested
`merge-duplicate` previews and applies consolidation of two authenticated captures
with the same source identity and complete equivalent bodies. It normalizes only
authenticated attachment paths to verified content hashes for comparison; all
attachment metadata must also match. Different source content fails closed.
The retained body and attachments remain exact. The signed merge permit and
writer independently preserve every observation, root entitlement, relationship
and user note; note links move to the retained selection. Original root identities
and supplied URLs remain in their groups/history while active member identities
point to the retained resource. Immutable historical files remain available.
Pending references on the removed capture block consolidation, as do unresolved
source flags or rejection latches. Application requires current isolation/baseline
gates and independent whole-list and graph review. Do not use safety quarantine
to emulate deduplication or delete retained revisions manually.

Source URLs are normalized before ingestion and matching: every `utm_*` query
parameter and common click identifiers (`fbclid`, `gclid`, `dclid`, `msclkid`,
`mc_cid`, `mc_eid`) are removed, case-insensitively. Substantive query parameters,
their order and repeated values are preserved. Duplicate detection uses these
same clean identities, so changing a campaign value does not hide a duplicate.
`url-metadata` checks authenticated stored URL fields before normalization,
including source/resolved URLs, visits and parent/reference metadata. It returns
counts, IDs and clean proposed URLs without page text or campaign values. Source
bodies and immutable historical revisions retain their original content; managed
metadata maintenance is required if the audit finds tracking fields to clean.

Independent rendered/retained-document content rejections are durably recorded
against their stable document and resource identities. A rejected source enters the URL-only manual-review queue while valid
independent batch items continue. Changing the job, revision, model or configuration
cannot turn a pending verdict into a retry. Operational/provider failures do not create these content denials.
`rejections` reports only fixed codes and identities. Existing private diagnostics
can be conservatively migrated as explicitly labeled denial evidence after
matching the authenticated current archive; they never become approval receipts.
`document-info` identifies an active document's authenticated source and resolved
URLs without emitting titles, notes or body text; those URLs remain untrusted data.

To reclassify historical pending relationships under the social-only policy:

```sh
uv run links reference-policy
uv run links reference-policy --apply --expected-generation GENERATION_ID
```

This metadata-only preview/apply issues authenticated parent-specific
`scope-excluded` decisions. It preserves saved bodies, active references,
independent roots and immutable history, and makes no source requests.

When the owner chooses to stop pursuing optional references, record the decision:

```sh
uv run links dismiss-references DOCUMENT_ID --target-resource RESOURCE_ID
```

Repeat `--target-resource` to dismiss several references of that document. Signed
parent-specific decisions remove those targets from scheduling and pending
reports without rewriting source bodies or historical archive generations.
Other parents and independently supplied primary URLs remain unaffected.

For an owner-selected rejected leaf direct reference, `quarantine-document`
first previews the exact generation, target and affected relationships. After
the owner chooses quarantine, `--apply --expected-generation` removes that
selection from the active graph while retaining historical documents and media.
Parent pending references and root inventories change together. Survivor bodies,
source metadata and attachments must remain exact; affected wrappers and the
whole graph still receive independent review. An additional survivor rejection
or stale preview leaves the old active generation intact. This initial operation
handles one leaf reference, not primary roots or multiple simultaneous rejections.
The denial remains recorded and blocks automatic reintroduction.

Unchanged documents retain their authentic immutable selection only when their
complete policy bindings, relationship metadata and related URL lists match.
Changed source content, notes, observations or relationships require new review.
A configuration/policy change requires fresh review or the owner-authorized exact
metadata migration proof. Owner decisions are signed against exact existing body
bytes and capture provenance; they retain denial history and never approve new
source bytes or later verdicts.

Jobs retain state history. `recover` repairs interrupted activation; retrying an
incomplete source creates a new observation and retains prior revisions.
Small logical documents keep complete-context final review. With the explicitly
configured `review.large_document_mode = "fragments-v1"`, oversized sources and
exact rendered output get full fragment coverage, neighbouring overlap and an
independent risk/boundary join check. Input tokens set fragment size; actual model
capacity, request/token budgets and `max_fragments` remain enforced. No safety
sampling or partial publication occurs. Tags aggregate full-coverage section votes
using an economical role when needed. All saved content remains untrusted.
The shared interest list and canonical graph still must fit whole final review.
`status --job` exposes payload-free fragment progress and body/source byte counts.

New failures include payload-free diagnostics: stage/role, fixed upstream error
class, completion/stream/deadline failure, byte/event counts, elapsed time and
retry eligibility. Capacity failures show token counts and the configured ceiling.
`status --job` retains those diagnostics after quarantine cleanup. It never prints
provider error messages, response fragments, credentials or source content.
Invalid routing replies identify the fixed validation gate (object shape, binding
mismatch or ID-list validation), capture hash and role. These diagnostics retain
no model prose or ungranted IDs and do not clear a safety decision.
Unknown upstream errors also expose their fixed envelope shape and bounded
`upstream_message_features` such as `schema`, `enum` or `context`. These are
message hints: an error can echo source text, so they neither establish a cause
nor change retry eligibility or any approval gate. Incomplete sources retain
fixed `capture_limitations` and actual boolean `completeness_flags`, distinguishing
scope selection, body fidelity, response completion and an observed ending.
Fidelity flags separately identify preserved words and preserved structural units;
either failed check keeps a source pending.

Ordinary screening uses 64,000-byte core windows, capped at 128 blocks, with
neighbouring overlap and an independent whole-source final review. Adjust
`review.screen_chunk_bytes` for a smaller model context; exact capacity and
budget checks still include overlap, candidate data and schemas. Changing this
setting requires reevaluation. Oversized sources continue using the configured
full-coverage fragment policy. Hidden browser evidence is captured once per
topmost in-scope hidden DOM root, preserving all descendant text and separate
identical roots without repeatedly copying nested wrappers.

`review.provider_timeout_seconds` controls each model request's total deadline
in both evaluation and ingestion. It defaults to 90 seconds and accepts 1–600
seconds. A longer deadline can accommodate slow source reviews while preserving
response-byte, capacity and completion checks. Changing it requires reevaluation.
`security.timeout_seconds` separately bounds isolated parser execution.

Reviewer rejections identify the reviewed resource/document and representation,
retain only validated fixed reason codes, and remain nonretryable. The audit
command authenticates current selections and returns relationship, source-read
date validation, encoding and caption-limitation counts without source text.
Job status also reports represented roots, roots with completed reference work
and staged-object counts. These are operational ledger counts, not publication
claims; only the authenticated current archive establishes saved documents.
`phase-complete` records the end of an attempt, including failed attempts; it
does not establish a passing review. Check the final job outcomes and archive.

Browser failures identify the fixed operation and phase, such as unreachable
bridge, process timeout, invalid command envelope, pinned-tab change or projection
failure. Counts cover actions, elapsed time, bytes and process exit/signal. A
reachable TCP port does not establish a working Chrome WebSocket or an accepted
connection prompt. HTML worker failures retain fixed check/stage categories from
the installed worker's exit codes. Diagnostics never contain browser endpoints,
tab identities, stdout/stderr, source text or exception/provider messages, and
cannot authorize retries or bypass review.

Cross-host redirect proposals record validated source/target URL identities in
private state. `redirects` explicitly returns these as untrusted URL data for a
decision. Public HTTP stops before requesting an unapproved target; an already
loaded browser redirect is marked `target_observed: true`. Signed/credential-bearing,
private, action and HTTPS-downgrade targets are not recorded as eligible proposals.
Allowing a proposal grants only that exact edge for its originating resource;
rerun the owning primary source to preserve reference depth. DNS/public-peer checks
run again during the retry, and the destination still requires ordinary screening.

For owner-authorized site permissions, set top-level `redirect_allowed_hosts` in
the ignored local TOML configuration, for example
`redirect_allowed_hosts = ["github.com", "www.youtube.com"]`.
Entries are exact canonical hosts,
apply only to HTTPS redirect destinations, and grant no wildcard/subdomain access.
Both public HTTP and the Chrome mediator enforce them; URL/action/secret checks,
public DNS/peer checks, budgets, one-hop depth and source screening still apply.
Changed configuration requires a fresh model baseline. Host permission does not
automatically approve a destination's onward redirect to another host.

See [implementation status](link-processing-implementation-status.md#fidelity-review-and-publication)
for the fragment policy, its weaker distant-composition context and the cases
that remain pending. Default installations use `whole`; the project
owner authorized `fragments-v1` in this box's ignored local configuration.

Read [implementation status](link-processing-implementation-status.md) for
verified adapter coverage and deployment limits. No vault files are accessed by
this pipeline. Any later vault export must use Obsidian tools.

## Manual safety review

`quarantine/urls-to-review.md` lists validated source URLs and fixed status codes
awaiting owner review. It contains no page text, excerpts, transcripts or media;
temporary rejected captures are cleaned. Historical saved revisions remain intact.
This list is separate from `documents/links-to-review.md`, which holds processed
app/service pointers. A flagged source is removed from active selection with an
authenticated exact-removal permit, and unrelated valid batch sources proceed.

```sh
uv run links manual-review
uv run links document-info DOCUMENT_ID
uv run links approve-document DOCUMENT_ID --expected-generation GENERATION_ID
uv run links approve-url https://example.org/previously-flagged-source
```

Run approval commands only after an explicit owner decision. Document approval
resolves existing denials for the exact saved body and provenance; changed content,
new captures and new verdicts remain subject to normal screening. URL approval
permits a fresh normally screened capture and provides no publication receipt.

Date checks can be bounded with `--document DOCUMENT_ID` (repeatable) and `--limit N`.

`links pending-references --document DOCUMENT_ID` lists pending resource IDs,
validated URLs and fixed latest diagnostics without loading pages or exposing
source prose. URLs recovered from historical reviewed candidates are labelled
as historical evidence; they grant no navigation or retry permission.

Browser pacing shares X/LinkedIn/YouTube account limits, while ordinary websites
use hostname-scoped limits across article/documentation/repository adapters.
Legacy generic stops are preserved on the originally challenged hosts using
observed browser diagnostics and authenticated URL receipts. An unknown origin
fails closed; the migration never clears a stop. Run one Chrome job at a time
per named automation session to keep pinned task-tab selection stable.

See [existing transcript sources](transcript-sources.md) for alternatives
when a video/episode page has no transcript, and [importing supplied page files](supplied-page-files.md)
for the supported manual-input formats. `links import-page inputs/pages/article.md
--complete --defer-references` runs ordinary isolated screening and YAML publication.
Use `--parent-document ID` for a signed pending reference so it stays depth one.
`--check-only` saves signed screened checkpoints without activating a generation.
The browser uses a passive requested-post date projection for X, with no thread
expansion or comment scrolling. Original article dates require explicit owned
publication evidence; evergreen pages may have no verifiable publication date.

## Repairs and diagnostics

Compact live progress is available with `links status --job JOB_ID --summary`.
`links repair-references DOCUMENT_ID --target-resource RESOURCE_ID --browser`
retries a signed eligible direct reference without recapturing its parent.
Repeat `--target-resource` to select more targets from that parent. Add
`--intent content` when the owner requests full content for a mixed target;
the default is `auto`. This changes routing only: candidate authentication,
one-level reference scope, capture and review gates still apply. Legacy roots
without candidate receipts need a fresh ordinary root capture.
`links browser-layout URL` reports the validated destination URL, selected adapter
and fixed structure counts, including X post/loading/error markers and thread
boundary/navigation flags, for adapter diagnostics
after the normal isolation and model gates; it never returns page text.
Generic article diagnostics also report bounded tag enums and counts for twelve
ancestors of a unique H1. Tag codes are 0 absent, 1 div, 2 section, 3 article,
4 main, 5 header, 6 body, 7 html, 8 other. No class names or source wording are
returned. The shared article fallback associates a head-backed H1 with all owned
prose across sibling sections, requiring substantive paragraphs and a container
below body/html. Ambiguous identities and unbounded page scopes stay pending.
LinkedIn Pulse routes use this shared HTML path; feed posts retain their separate
post and chronological author-comment requirements.
`links audit` reports standalone PDF/PPTX page and character counts and checks that
the extracted page text appears in order in the saved body, without returning it.
Repeat `--contains-text 'known source phrase'` to verify saved body text through
boolean matches only; the audit does not return source excerpts.
If the owner reports that a stopped page loads normally, use
`links browser-access URL` for one bounded Chrome check. It returns only fixed
access flags and counts, including hidden/passive CAPTCHA widgets. With
`--resume`, a readable same-host observation can release the exact recorded
`bot-challenge` stop. A visible challenge, unverified scope, changed target or
other stop reason cannot resume. Counters, pacing delays and failed-job history
remain intact; ordinary capture/review gates still apply afterward. This is an
owner-requested diagnostic, not an automatic challenge retry loop.
Browser jobs keep bounded TCP activity on the literal loopback tunnel during
review. This reports transport reachability only; SSH keepalive remains the main
transport fix, and Chrome may still require a debugging prompt.

Optional owner inputs, such as bookmark exports and `inputs/pages/` files, live
under `inputs/`. They are separate from the screened archive in `documents/` and
remain untrusted data.

## Benchmarks and long imports

Maintained offline benchmarks measure the installed screen chunker/broker and
caption projection/fragment planner with synthetic fixtures:

```sh
.venv/bin/python scripts/benchmarks/screen-chunks.py --chunk-bytes 12000 64000
.venv/bin/python scripts/benchmarks/hls-fragments.py --cues 140 2160 --fragment-input-tokens 32000
```

They emit JSONL request/byte/coverage metrics, never use real models, sources or
private configuration, and check exact ordered coverage and evidence fidelity.
Token estimates use a conservative UTF-8 upper bound; these are planning metrics,
not catalog pricing or measured provider latency.

For a long bookmark import, `links run-batches --plan PLAN.json --progress-dir
tmp/bookmark-run` runs sequential Chrome ingestion in one local process, independent
of a chat turn. The operator-supplied plan has `schema_version: 1` and a `batches`
list of objects. A bookmark batch has `id`, `bookmarks` (a bookmarks-json file),
optional `intent` (`auto`, `content` or `interest`), and optional paired
`first_entry`/`last_entry`. A reference batch instead has `id`, `parent_document`
and a nonempty unique `target_resources` list, with optional `intent` (`auto` or
`content`). It uses authenticated parent-specific candidate receipts and never
turns references into independently supplied roots. For example:

```json
{
  "schema_version": 1,
  "batches": [
    {"id": "bookmarks-001", "bookmarks": "tmp/bookmarks.json"},
    {
      "id": "references-001",
      "parent_document": "PARENT_DOCUMENT_ID",
      "target_resources": ["RESOURCE_ID"],
      "intent": "content"
    }
  ]
}
```

`--wait-job JOB_ID` waits for an existing job to finish successfully before browsing.
Alternatively, `--wait-runner PROGRESS_DIR` waits for an entire prior sequence:
its process must release the runner lock with a `complete` checkpoint. A failed
or interrupted sequence stops the dependent runner without browsing. This is
only a scheduling dependency; scratch progress grants no capture or reuse authority.
Every batch retains ordinary preflight, model, capture, pacing and review gates.
The runner stops on a failed job without retrying it. It writes source-free
`progress.json` and per-batch operational results in a fresh progress directory.
To resume, check supervisor state and supply a new plan for remaining work; saved
progress never authorizes reuse or clears a source flag. Keep the host process
running for the sequence to continue; chat-side tool loops alone do not provide
that guarantee.

For a primary-first batch, use `links ingest --defer-references URL...` (add
`--browser` when needed). Approved direct references remain pending without
being visited; published roots retain signed eligibility receipts so later
`repair-references` can process them without recapturing the primary. Existing
active references are retained. No source or output review is skipped.
Candidate loading reuses a parent's authenticated publication proof within that
repair invocation. Every candidate signature and scope/root binding still
validates, and later repairs authenticate the publication again.

YouTube embeds in secondary pages use the existing bounded transcript collector.
If an embed is unavailable, retain the complete page with the original video link
and `embedded-youtube-unavailable` limitation. Redirect/challenge failures do not
block that secondary page or authorize further navigation. Independently supplied
pages and videos retain their ordinary capture requirements. Safety flags and
browser boundary failures still prevent the affected capture.

Owned embed discovery has no separate object-count cutoff. Worker byte, block,
memory and time bounds still apply, and all source text and attribute evidence
receive screening. Image/document downloads and OCR run only for content
representations, after classification. `limits.max_media_per_document` (default
32) bounds attachment acquisition attempts, including failed downloads. Overflow
preserves the page with a `media-count-limit` limitation and per-asset gaps;
validated asset URLs remain in private provenance. Shared-list pointers download
no image/document assets. Owned caption/transcript text remains part of capture;
ordinary hyperlinks on secondary pages still receive no further traversal.

## Convert Mail exports to Markdown

`scripts/utilities/email-to-markdown.py` is a standalone local converter for Apple Mail mbox
exports and individual raw-message (`.eml`) files. It requires Python 3.9+
and uses only the standard library; no package installation, Linux sandbox,
model session or network access is needed for this conversion.

In Mail, filter messages with a Smart Mailbox or search, then export raw
messages. The converter accepts the extensionless mbox-style `export-email*`
files used here. It does not read `.rtf` files or expand `.mbox` directories;
for a mailbox package, point it at the directory containing its `mbox` file
and use `--pattern 'mbox'`.

Run from this repository, choosing a new output directory:

```sh
python3 scripts/utilities/email-to-markdown.py \
  --input-dir ~/Downloads \
  --pattern 'export-email*' \
  --output ~/Downloads/emails-markdown-next
```

Keep the pattern quoted so the script, rather than the shell, expands it.
`--input-dir` defaults to `~/Downloads`, `--pattern` defaults to
`export-email*`, and `--output` is required. To convert `.eml` exports, use
`--pattern '*.eml'`. Matching is non-recursive and processes regular files.

The script reads one email at a time, decodes its MIME body, prefers HTML
when available, and writes a folder for each export containing:

- Numbered Markdown documents such as `00001.md`, with subject, date, sender,
  recipients, message ID and readable body text.
- Explicit hyperlink destinations, including links attached to images;
  image alternative text is retained when present. Links are never visited.
- An `_index.md` linking to that export's converted messages.

The output root also contains `_summary.json`, with source SHA-256 hashes,
message/link counts, missing-body counts and conversion error types. Console
output contains counts and filenames, not email bodies or token values.
Attachments are listed by name; their contents are not extracted. Conversion
simplifies HTML layout and removes style/script/head content and invisible
newsletter padding. It does not deduplicate messages or screen source content
for prompt injection. Treat every generated document as untrusted data; use
the normal supervised pipeline for subsequent link ingestion.

The original exports remain unchanged. The output directory must not exist;
reruns need a fresh directory. Exit code `0` means no conversion errors or
missing text bodies; `1` means inspect `_summary.json` for partial results.
Invalid arguments/no matching files fail before conversion; filesystem errors
can also stop the run.

Keep original exports and generated email documents private: retained links
may contain subscriber access tokens or signed unsubscribe/report-action
credentials, even when Gitleaks does not flag them. Review or redact those
values before committing documents. This converter preserves URLs and does
not perform secret redaction.
