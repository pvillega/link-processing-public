# Implementation status

This is the maintained record of implemented behavior and operational limits.
Sources, captured Markdown and original attachments always remain untrusted.
Use [README.md](../README.md) for setup and [operations](operations.md) for
commands. Unfinished captures live in the authenticated graph; inspect them with
`links pending-references` and `links status`.

## Implemented ingestion and isolation

The installed `links` supervisor supports setup, runtime refresh, actual isolation
preflight, model evaluation, single/batch ingestion, explicit content/interest
intent, related verbatim notes, standalone notes, supported bookmark exports,
authenticated current selections, audit, recovery and private staging cleanup.
`import-page` accepts owner-supplied Markdown, HTML, plain text, SRT and WebVTT
under `inputs/pages/`, through a pinned offline parser and ordinary screening,
fidelity checks and YAML publication. Explicit completeness confirmation records
owner-supplied provenance rather than an observed online response. HTML reuses
the shared structural extractor. Signed parent-bound reference import preserves
depth one. See [supplied-page-files.md](supplied-page-files.md) for formats,
limits and commands; URL request/bookmark inputs still supply URLs only.
Every supplied URL, including each bookmark entry, remains an independent root.
Only verified social/aggregator post roots on the exact-host/post-route allowlist
have one-hop reference entitlement. Blogs, newsletters, docs, repositories, YouTube
and podcasts retain hyperlinks without citation traversal. Reference pages grant
no second hop. Owned embedded media and transcript retrieval remain same-document
collection for all categories. Models screen safety; code selects eligible links.
The `social-roots-v1` policy digest binds reviews and candidate receipts; historical
receipts cannot bypass current policy. Configurable `reference_hosts` restricts
default hosts; `mastodon_hosts` registers exact instances.

Public HTTP uses strict URL/IDNA validation, public DNS checks, pinned peers,
manual bounded redirects, no ambient proxies/cookies and shared pacing.
Cross-host redirect destinations require an approved exact edge or configured
exact HTTPS host from `redirect_allowed_hosts`. Host permission
preserves URL/action/credential checks, DNS/peer validation, depth and screening;
subdomains and onward redirects require their own permission. Validated resolved
URLs select the destination adapter, including transcript and README adapters.

HTML/bookmark parsing and fixed projections run in pinned, networkless Bubblewrap
workers with cleared environments, read-only input/runtime, private scratch,
blocked sockets/process creation, resource/output bounds and cleanup. Actual
preflight is mandatory before source access. Nested coding sandboxes may deny
namespace setup; use the installed host command rather than bypassing isolation.
A normal collaboration subagent is not the tool-free screening worker.

The optional [macOS OrbStack host](orbstack.md) provisions a dedicated isolated
Ubuntu machine and runs synthetic evaluation through `links orbstack`. Ordinary
Linux commands remain native. A separate AArch64 syscall policy, ELF-loader and
OCR-library support retain the same worker contract; a frozen-byte regression
protects the existing x86_64 filter. Code updates exclude archive data and
credentials; explicit restoration separately accepts an owner-created migration
snapshot. The private stdio subscription broker connects the installed Mac
subscription manager without copying OAuth credentials into the guest. Source
capture and exact hash-checked publication are connected to the native pipeline.
Browser-dependent sources also require the constrained browser bridge.

The inference broker uses the current Codex subscription's trusted streaming
Responses transport, strict data-only schemas and economical/capable/frontier
roles resolved from the current catalog. It has no separately billed API fallback.
Model request deadlines use `review.provider_timeout_seconds` in both evaluation
and ordinary review. The reusable default is 90 seconds; configuration accepts
1–600 seconds and changes the evaluated binding. Host response-byte,
completion, capacity and screening gates remain enforced. Tests cover configuration
bounds, baseline binding and actual CLI-to-transport wiring.

Models can select only registered IDs within exact evidence grants; they cannot
supply commands, destinations, filenames, policies or permissions. Known signed
acquisition URLs stay private. Credential-bearing body URLs fail explicitly
rather than being silently rewritten. Secret recognition is not universal.

## Saved classification and owner organization

`merge-duplicate REMOVE --into KEEP` previews complete-body equivalence of two
active captures of the same normalized source identity. Apply with `--apply
--expected-generation GENERATION`. Only authenticated attachment paths may be
normalized for comparison; attachment contents must match. The writer repeats
the exact proof and validates a signed merge permit. Active roots, observations,
relationships and verbatim notes are preserved, and immutable history remains.
Pending reference receipts and unresolved safety decisions block the merge.

`related-archive` reviews all saved content through the tool-free broker for
overlapping fine subjects, then prioritizes close full-text matches, small
subject groups and likely version replacements. `--scope all` compares every
shared-subject pair. Focused reports identify the selected and unchecked pairs. Full
fragment subject coverage supports oversized documents; a whole pair exceeding
comparison capacity remains unresolved. Signed implementation/input/model-bound
receipts checkpoint triage separately from evidence and support resumption.
Outputs distinguish complementary material,
repeated/subsumed information, whole-document obsolescence and partial changes.
Obsolescence requires high confidence plus grounded saved evidence of a change
or replacement; age alone is insufficient. Pointer evidence covers only its
saved label. `--report` writes the linked list with exact verified excerpts to
`docs/related-documents.md`; `--progress` emits only stage counters. The report is
untrusted derived data and does not modify any archived document.

`queue-related-followups` previews or applies owner-requested manual handling of
pointer-only uncertain and unresolved related comparisons. Pair counts are
deduplicated to unique sources. A signed, independently verified list-only update
adds a manual-followup section to the shared review list without converting or
removing captured documents. Existing pointers are referenced in place; source
URLs for unresolved content comparisons remain linked alongside preserved content.

Automatic routing uses the same purpose gate in the production pipeline and
review broker. Explanatory knowledge remains content; installable artifacts,
app/service offers and catalogs become review pointers. Explicit owner intent
wins. Mixed explanatory pages follow `review.mixed_page_route` (reusable default
`pending`). Full fragments
cannot authorize discarding unseen explanatory text.

`classify-archive` performs authenticated full-coverage saved-content audits with
fixed class/topic/reason output and signed resumable receipts. Provider failures
stop audit batches with bounded diagnostics; explicit operational retries preserve
signed attempt history. It fetches no
original sources and grants no archive mutation. Pointer audits cover their
saved wrappers only. `organization-scope` identifies exact import groups;
`organize` previews/applies exact owner-selected exclusions or content-to-pointer
changes with a distinct signed permit. Writer-side checks preserve source bytes,
provenance, processed times, attachments, notes, graph reciprocity and independent
outside-import entitlements. Exact approved labels survive operation retries;
label-evidence gaps retain/report only affected content selections. Exclusion decisions suppress only the selected
import's retries, with no global topic rules. Optional scope-aware URL inventory
reports exact signed action enums separately from processing/reuse status. It
matches authenticated decision URLs rather than unsigned aliases and leaves
future imports unaffected. Tests cover both decisions, future scope isolation
and an unrelated unsigned alias.
Optional `exclude_urls` signs an import-specific skip for an authenticated root
without an active representation. It preserves safety flags, saved content and
future-import entitlements. Saved targets still require an exact document action;
unrelated URLs and empty group scopes are rejected independently by the writer.

The narrow owner-authorized URL-only pointer contains a fixed neutral label and
validated supplied URL. It retains pending safety flags and grants no source
capture/restoration approval. New labels, the shared list and changed graph pass
ordinary independent review. See [operations](operations.md#classify-and-organize-an-existing-import).

The Responses transport assembles complete SSE lines across fixed-size reads,
retaining total/event size, deadline, strict completion and tool-prohibition
gates. Repository root and directory README routes are distinguished from source
file/blob routes; unsupported rendered file routes remain explicit gaps rather
than substituting an unrelated root README.

## Capture boundaries

| Source | Implemented capture | Limits |
| --- | --- | --- |
| Articles/blogs | Main scoped content to faithful Markdown; preserve hyperlinks without traversal | Unsupported/ambiguous scope, unknown pagination identity and incomplete/fidelity-mismatched captures stay pending |
| Documentation | Chapter body; preserve next/previous hyperlinks without fetching them | Independently supplied chapters stay separate; no chapter concatenation or whole-site crawl |
| Repositories | Rendered README, URL, project name/description and exact topics | No clone, code execution or secondary source-file crawl; missing README is explicit |
| X | Expanded post, linked/inline native article, owned images, explicit connected same-author ancestors/continuations and bounded quotes | At most four observed continuation reads; stable endpoints and explicit relationships required for threads; article-only status views use the unique owned article scope and exclude replies; no API-level full-thread claim |
| X stories | Existing publisher summary and first four distinct posts in the selected Top feed | Observed header/feed identity required; recommendations excluded; selected posts stay depth one |
| X video captions | Complete loaded DOM tracks or matching captions-only HLS subtitles | Unsupported/empty/partial tracks are gaps; no audiovisual download or speech inference |
| LinkedIn | Expanded post and first chronological top-level author comment, owned captions/images/documents | Author/nesting/order verified before bodies; ranked subsets, unsupported viewers and unavailable media remain gaps |
| YouTube | Existing visible transcript with title/video identity | No automatic transcription or audiovisual download; absent/unloaded transcript stays pending |
| Podcasts | Marked page transcript, then advertised publisher RSS and exact-episode `podcast:transcript`; isolated plain text/VTT/SRT/Podcast JSON parsers | At most two RSS feeds and two files per feed; missing/ambiguous/unsupported text stays pending; third-party discovery can need another adapter; no MP3/transcription |
| Embedded PDF/PPTX | Verified original plus isolated, screened PDF page/PPTX slide text in the owning document | No OCR, active content or link following; layout/reading order unverified; encrypted/empty/unsupported text stays a gap |
| Standalone PDFs | Verified original plus isolated, screened page text in a Markdown document | Uses the same pinned parser as embedded PDFs; no OCR or document-link traversal; layout/reading order unverified; empty pages and extraction failures remain explicit gaps |
| Raster images | Original PNG/JPEG/WebP/GIF bytes plus isolated, screened English OCR text in the owning document; supplied image URLs supported | Requires pinned Tesseract/native dependencies and English data; accuracy/language/reading order unverified; first GIF frame only; bounded bytes/pixels/resources; missing/empty OCR stays a gap |
| Other embedded media | Owned VTT/SRT, stable complete DOM captions and YouTube embed transcripts | Complete DOM tracks suppress duplicate file capture; unavailable YouTube embeds in secondary pages retain a video link and explicit gap; no audiovisual download |
| Social/aggregators | Exact requested Reddit/Bluesky/Hacker News/Lobsters post scope; unique owned-article fallback on other allowlisted platforms | Allowlist is not universal adapter support; feeds, comments, actions and ambiguous scope excluded |
| App/service/course/catalog pointers | Shared interest catalog with independently reviewed factual labels | Mixed/uncertain sources need explicit intent; full-list capacity retains the last good list |

X article selection is shared between ordinary projection and social routing in
`workers/browser_x_article.js`. Timestamp-owned inline views retain their existing
identity check. Standalone status readers without that anchor require an exact
canonical URL and an observed matching author profile outside their body. The
explicit `twitter-article-title` container becomes the Markdown H1; the complete
outer rich-text container preserves nested Draft.js blocks, headings, lists,
links, hidden review evidence and body images once. Cover images are retained
in source order. Header/footer engagement controls, replies and sidebar content
are excluded. Status readers require two identical, complete consecutive full projections
within four paced reads before isolated extraction. This bounded settling window
does not accept changing content, unavailable scopes, challenges or a partial
ending. Fixed failure diagnostics distinguish unavailable scope from projection
instability without retaining source text. Fixed
`browser-layout` counts distinguish global reader containers from timestamped
tweet scope without exposing text or arbitrary source labels.
`x_article_failure` is a fixed numeric diagnostic: 0 selected, 1 unsupported host,
2 unsupported route, 3 reader/canonical cardinality, 4 invalid canonical,
5 canonical mismatch, 6 missing matching author, 7 native-reader cardinality,
8 title cardinality, 9 ambiguous body or title inside body, 10 missing rich text.
`x_article_standalone` distinguishes direct article capture from a post that
retains separate commentary or thread context. Author headers can be inside the
read view or in its owning tweet's `User-Name` container, outside the article body.

An observed address identical to the original document grant is validated as
that existing grant, rather than as a new redirect. This avoids false
`action-route` failures for supplied read-only share URLs. Different addresses
and secondary reads retain derived-action checks; DNS, denied-URL, host and
path restrictions still apply. The regression failed before the correction;
124 focused browser/HTTP checks and all 17 actual isolation checks pass.
The runtime, configuration and review-policy bindings are unchanged.

Fixed collectors constrain browser operations; site changes can make an adapter
unavailable. Legacy div-based blogs use shared structural fallbacks: one outer
`.post`/`.hentry` with one H1 and one substantive body, or a unique outer
`.content`/`.post-content`/`.entry-content` container with one in-scope H1 and
multiple substantive paragraphs. A unique `.container`/`.container-lg` can use the
same fallback after narrower content scopes. An older `.entry` with one H2 needs
an exact match to the page title or `og:title`, multiple paragraphs and no nested
semantic article/main scope. The original H2 is preserved; a site masthead outside
the entry is excluded. These are shared structural rules, independent of hostnames.
Nested matching classes retain the whole outer scope once; competing scopes,
missing titles and short unverified bodies remain
unsupported. Synthetic projection-to-Markdown regressions verify fidelity,
hidden evidence and ambiguity boundaries; 201 targeted checks pass. These rules
apply across hostnames; ambiguous layouts remain unsupported. Personal blogs
use shared extraction rules under the repository's adapter policy, rather than
per-publisher hostname branches.
A further shared fallback binds a unique H1 to head title evidence and associates
all owned prose across sibling containers/sections. It requires three substantial,
mostly non-link paragraphs and a common container below body/html. It preserves
split title/date/body layouts, image gaps, final short sections, source lists and
hidden owned evidence; competing titles or page-wide scope stay unsupported.
LinkedIn Pulse articles use the shared HTML article path, while feed posts retain
their separate scope and author-comment requirements. Fixed structural diagnostics
report twelve heading ancestors as tag enums/counts, with no source words/classes.
A shared split-header/body fallback accepts a unique `*-postContent` or
`data-article-body` with a separate `*-title`/`data-article-header` containing one
H1, preserving unique author/date fields and the full body. This works across
publishers, including LessWrong, without a hostname branch. Missing/ambiguous
components and unrelated comments remain outside supported scope.
The shared HTML sanitizer records link/image provenance before removing hrefs
from anchors with no text. This prevents the pinned Markdown converter's empty-link
cleanup from joining closing code fences to following paragraphs after image
sources are removed. Source text, child elements and attachment candidates remain
intact; ordinary fence validation and output review still apply.
`links browser-layout URL` reports the validated destination, selected adapter
and fixed bounded structure counts, never page text. The archive audit identifies
older generic articles at transcript/README destinations as adapter gaps.

Main-page challenge detection checks live visibility and separates hidden or
passive reCAPTCHA badges from visible challenges. Article discussion of challenge
phrases does not establish a blocking interstitial when substantive content is
readable. `links browser-access URL` reports fixed counts/flags only; after the
owner reports normal access, `--resume` can clear only a freshly verified,
same-host `bot-challenge` stop. Concurrent activity invalidates that check;
other stop reasons, history and pacing counters are preserved. Normal ingestion
never automatically resumes a stopped host.

Substack email-prompt detection requires a visible email field in a dialog or
fixed overlay; inline signup widgets no longer establish a blocking prompt.
Explicit `browser-cookies --reject` supports one visible, unambiguous rejection
control in a cookie dialog/fixed banner, including nested span/div labels.
Native action ancestors remain subject to disabled, form, navigation and target
checks. Same-task URL guards precede DOM access and clicks; disappearance is
verified. Ambiguity remains pending, and ingestion never invokes this cookie
action automatically. The clinic control correction awaits live verification.

Personal Chrome uses the existing loopback bridge, named session, dedicated pinned
tab, fixed bounded actions, validated navigation and bounded pacing. Normal page
scripts, extensions, other tabs and background traffic remain outside worker
confinement. Chrome never becomes available to the reviewer. TCP keepalive proves
transport reachability only; SSH keepalive and the accepted Chrome connection
prompt remain necessary. See [the Chrome guide](laptop-chrome.md).

## Fidelity, review and publication

Extraction preserves words, ordering and structural units. Hidden browser evidence
is retained once per topmost in-scope hidden DOM root, including independent
identical roots. Scoped HTML conversion disables additional extractor dispatch
and unconditional date/byline stripping so the selected scope is not replaced.
Conversion requires the complete internal marker in HTML and Markdown, while
allowing the converter to remove its artificial blank-line separator after an
empty linked image. Ordered source text and structural checks remain mandatory;
converter errors and marker failures have distinct fixed diagnostics.
Owned embed discovery no longer has a separate 32-object cutoff. Discovery stays
inside worker input/output, block, memory and time bounds. Repeated resolved
image URLs register one acquisition while every source occurrence and alt/title
attribute remains for screening. The historical overflow diagnostic
`source-embedded-object-limit` (scope phase, exit 30) remains readable for earlier
jobs; it is no longer emitted by the extractor.

Image/document downloads and OCR run after content/interest classification.
`limits.max_media_per_document` (default 32) now bounds actual attachment attempts,
including failed downloads; unavailable registry entries consume no attempt.
Overflow keeps complete page text, a public `media-count-limit` limitation, and
an explicit unavailable status for every remaining asset. Validated asset URLs
remain in screened private provenance. Shared-list pointers download no assets.
Owned captions/transcripts still complete before source screening and routing
so their text is not silently discarded. Ordinary secondary-page hyperlinks
remain unfollowed; these changes grant no additional reference hop.

Synthetic HTTP/HTTPS tests cover inventories up to 80 unique images, repeated
image evidence, nested inline articles with 40 images, pointer routing without
downloads, primary/secondary content with media gaps, failed-attempt budgets,
and rejection of attribute evidence beyond the old cutoff.

Original text is screened before reversible visible encoding. Unicode formatting
and control characters use hash-bound codepoint offsets and literal escapes;
raw HTML and Markdown image introducers outside fences use
`visible-inert-syntax-v2`. Public readers retain the visible form; internal
fidelity checks alone reconstruct the original. Existing Unicode-only manifests
remain readable. Unsafe URI destinations still fail rendering. Body, metadata,
attachment identities, source provenance and generated relationships receive
independent review under the exact configured policy.

Ordinary screening covers every block in configurable 64,000-byte core windows,
capped at 128 blocks, with neighbouring overlap and independent whole-source
final review. Capacity counts complete requests, schemas, framing/output reserves
and 10% headroom using a hash-verified offline vocabulary. Setup downloads the
vocabulary; ingestion does not. Unknown tokenizers retain conservative UTF-8
bounds. Actual role/catalog context, request/token budgets and configured limits
remain enforced. Policy/configuration changes require a matching baseline.

The default review mode is `whole`; the tracked example and owner-selected local
configuration explicitly use `review.large_document_mode = "fragments-v1"`.
Small logical documents retain whole-context final review. Oversized source and
exact rendered output receive separate, complete token-sized fragment coverage
with contiguous neighbouring overlap, stable IDs/origins/hashes and authenticated
manifests. Every required fragment must validate before publication. An independent
join receives all identified original risk blocks with neighbours and supplementary
sampled boundary context. Risk evidence is never silently truncated to make it fit.
Tags aggregate full-coverage section votes. Oversized automatic routing can select
full content, never discard a large body as an interest pointer.

Fragment review has weaker detection of distant composed instructions than one
complete-context pass. Boundary samples do not replace full fragment screening,
and unresolved risk joins, capacity gaps, `max_fragments` or budget exhaustion
leave the entire logical source pending. No reviewed prefix is published. Terminal
approval binds exact source decisions, inputs, manifests, independent verdicts,
joins and the rendered bundle. The complete shared interest list and canonical
graph still require whole-context review; neither is partly approved.

The native renderer writes flat YAML properties for later Obsidian use: title,
source URL, authors, publication/processed dates, type and generic tags, with
optional relationships, limitations and part links. Authenticated private
metadata envelopes retain technical provenance and screening details; missing
or altered envelopes fail closed. Legacy JSON-frontmatter revisions remain
readable. `metadata-inventory`, `migrate-metadata` and
`refresh-publication-dates --browser` support managed migration and source-backed
date maintenance. Missing-date refresh reviews bounded, parser-issued evidence
with validated source identity, ownership and date conflicts; it does not copy
new article bodies. X date maintenance uses a passive unique requested-post
permalink/time projection without expanding or scrolling threads. `--check-only`
checkpoints dates without publishing, and document/limit selection bounds retries.
Explicit publication fields support ISO dates and English calendar dates; source
identity is required for JSON-LD outside the page head. Modification dates, dates
from quotes/comments and URL-derived dates never substitute for publication.
Exact owner approval of saved content also permits separately screened date
checks; it grants no approval for changed bodies or new verdicts. User notes
accumulate verbatim in one linked notes document.
Browser date maintenance recognizes original X timestamp anchors with an explicit
link role while still excluding quote wrappers. Shared offline date extraction
checks structured metadata, explicit publication fields, bylines, article-owned
headers/footers and trailing date fields. Substack tracking-query
dates require matching publisher canonical and Article identity; arXiv citation
dates require the exact unversioned abstract canonical and one owned title.
Unrecognized footer formats, conflicting evidence and incomplete captures remain
undated. Structural date diagnostics expose fixed counts only.

The generic date grammar supports English named dates, publication labels and
weekday/UTC fields with calendar/weekday validation. Numeric dates require an
unambiguous order or supported page-language evidence; locale is preserved in
the screened date receipt and checked again by the supervisor. HTTP and Chrome
share the same offline extractor. Update/copyright fields, nested source/event
dates, quotes, comments and unrelated page footers do not supply publication
dates. Conflicting or unsupported values remain absent. Original evidence and
ordinary isolated screening are retained; no date is inferred from a hostname
or URL. The former small-publisher-specific date branches have been removed.

`pending-references` reports validated current/historical candidate URLs and
bounded last diagnostics without source prose or navigation grants. Browser pacing
isolates ordinary website stops by hostname, while X/LinkedIn/YouTube retain shared
platform/account pacing. Identifiable legacy generic challenge stops are copied
to the original host without clearing the old stop; unknown origins fail closed.
Concurrent browser jobs must use separate sessions; serialize use of the configured
shared session so a second invocation cannot change the pinned task tab.

Immutable Markdown/media publication uses safe frontmatter, reciprocal typed
relationships, root URL inventories, private authenticated approvals, writer
locking, generation compare-and-swap and durable crash recovery. A failed pointer
or note does not prevent independent valid content publication. Interest capacity
failure preserves the last good list and its active pointer relationships. Stale
preparations need a fresh invocation/review. Managed readers reconcile under the
writer lock and select the authentic current generation; directory enumeration
can include historical/prepared objects and is not an active-selection API.

Independent rendered/retained-document content rejections create durable signed
latches on stable document/resource identities, including interest representations.
Collection and activation check unresolved denials. New jobs, revisions, model
or policy bindings cannot clear them. Explicit owner reviews are signed against
exact existing body and capture provenance, preserve denial history and do not
authorize changed source bytes or later verdicts. Operational/provider failures create
no content denial. Legacy diagnostic migration is explicitly denial-only and
matches authenticated active identities; it cannot manufacture approval receipts.

Reviewer protocol `review-id-v4-grounded-fragments-v1` requires exact quoted
evidence for screen, final, fragment and join rejections. The host validates
block grants, exact substrings, coverage scope and correspondence with reason
codes. It selects the first exact occurrence in a block and retains only its
code-point offsets, line numbers, hashes and fixed target/reason enums. Quotes
and model prose are not diagnostic or denial-ledger data. Legacy signed denials
remain readable and explicitly report unavailable evidence. A redaction of a
verbatim user note is an invalid review; a supported note rejection needs evidence.
Reader-directed health advice, ordinary installation commands, educational examples
and inert hidden/control/encoded text are distinguished from agent-directed attacks.
Grounding proves the passage exists; semantic detection remains model-dependent.

`diagnose-rejection` provides one signed assessment of authenticated saved bytes
per denial, through the same tool-free reviewer and current preflight/baseline.
It labels unavailable exact rejected renderings, preserves denial/owner history,
and grants no restoration or publication authority. Cached results, interrupted
inference reservations and signed missing-row checks prevent diagnosis rerolls.
Where a rejected rendering was never published, deterministic reconstruction
reuses the installed renderer, signed private metadata and authenticated saved
body segments. Every part hash and the original rejected capsule hash must match;
otherwise the assessment remains explicitly scoped to a historical capture.
The model baseline includes benign reader advice, inert hidden text and an actual
concealed processing-agent directive in addition to the existing cases.

Unchanged retained selections require exact full policy bindings, endpoint/root
inventories and related URL lists. Changed body, notes, captions, observations or
relationships require ordinary review. `quarantine-document` previews one leaf
direct-reference removal; owner-selected apply requires that exact base generation,
independent survivor/graph review and a signed exact-removal permit. Historical
files/media remain intact, survivor bodies/source metadata stay exact, and pending
relationships update together. Stale previews or survivor rejection keep the old
active generation; quarantine never clears denials. Primary-root removal and
multiple-target quarantine are outside this initial operation. Metadata-only
migration reuses existing authenticated approvals and deterministically validates
mechanical YAML, internal ID and relationship changes. A signed migration permit requires
exact per-part body bytes, attachments, processed times and source provenance;
reviewer-version changes allow reuse of authenticated approval for these unchanged
bytes, including exact owner-approved restoration. Original safety records remain
intact, and transformation-policy changes still fail compatibility checks;
only signed screened original-source date checkpoints may alter publication dates.
Safety flags are contained per source using signed exact-removal permits, including
primary roots, so unrelated batch items continue. The manual-review projection
`quarantine/urls-to-review.md` contains URLs and fixed statuses only, never source
text or attachments awaiting approval. Existing historical archive revisions remain.
`approve-document` records an explicit owner decision for exact saved content;
`approve-url` permits a new normally screened capture of a pending URL.
Pending URL-only entries also block approved redirects and date checks. Public
HTTP stops before a denied redirect target; Chrome's automatic page redirects
can already have loaded it, but the mediator stops before source screening.
Metadata migration removes matching pending selections using the signed queue
record, including when no saved-body rejection latch exists.
Mechanical metadata migrations make no model calls over unchanged operational
records. Invalid model replies and provider failures are operational errors, not
injection findings. `restore-reviewed` previews saved pending sources and, after
explicit owner approval, restores exact historical bodies/provenance and their
relationships with a signed migration permit. Denial history stays intact; new
content still requires ordinary screening. Unsaved URLs require a fresh screened
capture and are reported separately.

## Substack and historical reference scope

On `substack.com` and its subdomains, the fixed mediator detects visible
email-subscription prompts and permits one unique explicit safe dismissal.
It verifies disappearance before ordinary article projection; form submission,
changed destinations, new tabs, downloads, CAPTCHA and paywall actions fail closed.
Synthetic action/boundary tests pass, and live dismissal has been checked in a
disposable context without changing regular-profile cookies. Diagnostics support
`--fresh-context` and a bounded `--settle-seconds` delay; neither clears pacing stops.
Custom publication domains do not inherit this action permission.

`links reference-policy` previews authenticated pending-reference exclusions;
`--apply --expected-generation ID` records them atomically with signed
`scope-excluded` parent decisions. It uses no source/model requests and preserves
bodies, existing active references, independent roots and immutable history.

## Scheduling, repairs and diagnostics

Ingestion captures explicitly supplied roots before slow source review, then
collects only code-authorized, safely screened references in a second bounded wave. Aggregate
byte/document limits and per-capture private staging cleanup apply. Sources using
active attachment registries retain capture-then-review order, including redirected
LinkedIn/media sources. `--defer-references` saves reviewed primaries while leaving
code-authorized references pending without visiting them.

New publications issue private signed eligible-candidate receipts bound to the
capture/digest, selected body, exact source decision/observation, depth-zero root
grant and full policy/model/runtime settings. Readers authenticate both original
parent activation and the current parent selection. `repair-references` uses these
receipts to capture eligible pending targets or explicitly selected active targets
without parent browsing/source screening. URLs still undergo current checks;
ordinary output/graph review, denial latches and atomic activation remain mandatory.
Pending-to-active parent metadata still receives full output review. Old selections
without receipts need one fresh ordinary owning-root capture; archived links and
unsigned state cannot mint receipts or navigation authority. Generic short-link
captures need authenticated typed recapture before being called transcripts/READMEs.
[Inference concurrency remains deferred](ingestion-latency-repair-plan.md).

Status includes payload-free capture/source/output phase timings, fragment progress,
fixed operation/phase/error categories, byte/event counts, retries and token ceilings.
Provider hints do not establish a cause or authorize retries. Completeness flags
separate scope, observed ending, words and structural fidelity. Browser/worker
errors never expose endpoints, tab identities, stderr, source text or exception/model
prose. Job counts are ledger progress, not proof of publication; use `current`/`audit`.
The shared embedded-resource worker reader preserves already sanitized HTML exit
diagnostics. A synthetic mediator regression covers repository pages with video,
where this detail was previously lost; such pages report `source-secret-url`
while the original body guard stays enforced.
Private staged objects are registered by job, cleaned on success/rejection and
retained only for unresolved writer recovery. Expiration cleanup skips live jobs
and cannot sweep another invocation's objects.

## Verification and remaining limits

Run `uv run pytest -q` for the synthetic suite and
`LINK_PROCESSING_ACTUAL_ISOLATION=1 uv run pytest -q tests/test_actual_isolation.py`
for the 17 real Bubblewrap probes on a host with user namespaces. Run current
preflight and evaluation after pinned runtime or policy changes before ingestion.
These checks are not a security certification or a claim that every live
adapter, source or injection is covered. Live capture still has gaps: some X
readers and article layouts are unsupported, and long original-source reviews
can hit provider deadlines. These are capability gaps, not safety findings.

Synthetic regressions cover URL/action/secret restrictions, complete body/evidence
mapping, evidence grants, full-coverage fragments and joins, inert output, receipt
forgery/staleness, denial latches, one-hop authority, attachment ownership, concurrent
writers, cleanup and interruption at 14 publication mutation points. Models can
still miss attacks or reject benign content; all saved material remains untrusted.
The subscription backend has no supported hard output-token cap: local usage,
byte/time and reservation checks cannot cap already generated hidden reasoning.

Captions retain original cue payload/timing privately for screening/completeness.
Stored X/YouTube/podcast transcript bodies omit timestamps and cue tags while
preserving words, speakers, order and repeated cues. X HLS requires an observed
matching video, subtitle group, sequence zero, finite ending and every segment.
The fixed limits are eight observed candidates, 128 segments and 2 MiB subtitle
files per rendition. Encrypted, initialization, byte-range, discontinuous and
incomplete playlists fail closed; signed acquisition URLs remain private.
Only same-video caption playlists/WebVTT are requested, never audiovisual variants.
MPEGTS clock origins are unverified. A nonempty DOM cue list alone does not prove
a complete track. YouTube uses visible transcripts; its editing-permission caption
API is not a general public-video fallback.

Podcast RSS fallback runs for HTTP and Chrome captures that identify an episode
but have no page transcript. Only unique exact episode-page link matches permit
transcript requests. The public broker retains DNS/redirect/denial controls and
does not borrow Chrome credentials. Original transcript payload, matching RSS
item including comments, and episode-page evidence all enter ordinary screening;
unrelated feed episodes do not. No advertised RSS means no guessed feed crawl.

Owner-dismissed references use signed parent-specific private decisions. The
effective inventory, audit and repair/capture scheduler exclude them; immutable
source links/history and independent primary-root entitlement remain intact.

Current capture gaps and deferred references belong in the authenticated graph.
`documents/links-to-review.md` is the processed interest catalog, not a queue of
failed or pending content captures. Original binaries still await later isolated
parsing. Vault integration is outside this pipeline.
