# Repository folders and maintenance

The root holds project entry points and manifests. Reusable ingestion/maintenance
code belongs in the installed `links` command under `src/`; independent
owner-invoked utilities belong in `scripts/`. Sources and private runtime state
remain separate from trusted implementation.

| Folder | Purpose and handling |
| --- | --- |
| `src/link_processing/` | Trusted supervisor, collectors, review, archive and installed maintenance commands; `operations/` also owns the explicit macOS OrbStack evaluation host |
| `workers/` | Deterministic parsing/rendering and fixed browser projections pinned into isolation manifests; moves require runtime refresh and verification |
| `tests/` | Maintained synthetic regressions and fixtures; captured sources are not development fixtures |
| `sandbox/` | Isolation policy and manifest example; private executable manifests live outside the repository |
| `.agents/skills/process-links/` | Project workflow, safety, source and metadata rules |
| `docs/` | Maintained operational guides, implementation status and relevant deferred designs; completed plans/reports belong only in Git history |
| `config/` | Tracked example and ignored active local configuration; no superseded configuration copies or history folder; never publish endpoints/credentials |
| `scripts/benchmarks/` | Maintained offline synthetic measurements of the installed chunking/review and caption-fragment paths; JSONL metrics with no real sources/models/private configuration |
| `scripts/utilities/` | Independent owner-invoked utilities, including the Apple Mail export converter; separate from screened ingestion |
| `documents/` (created by `links`) | Ignored. Untrusted immutable capture revisions, generation snapshots and processed interest catalog; use `links current` for active selections |
| `media/` (created by `links`) | Ignored. Untrusted originals retained for later isolated parsing |
| `inputs/` (optional) | Ignored. Owner-supplied bookmark exports, `inputs/pages/` files for `links import-page` and other untrusted inputs |
| `quarantine/` (created by `links`) | Ignored. URL-only manual safety review list |
| `tmp/` (when needed) | Ignored active requests and disposable scratch; remove after completion/cancellation; absent when empty; no scratch/history pile |
| `.aws/` | Ignored local cloud configuration/credentials, if present |
| `.git/` | Repository history and internals |
| `.venv/`, `node_modules/` | Ignored locked dependencies reproducible from manifests |
| `.pytest_cache/`, `__pycache__/` | Disposable test/interpreter caches |

Root `AGENTS.md` and `README.md` define policy and usage; `pyproject.toml`,
`uv.lock`, `package.json` and `package-lock.json` define dependencies. Captured
archives, inputs and private state belong to each installation and are ignored
by Git, so a checkout holds only code, tests and documentation. Path
organization does not process or screen any input.

`documents/links-to-review.md` is a processed catalog of interesting apps,
services, courses and similar pointers with reviewed factual labels. It is not
a failure or retry queue. Unfinished content captures belong in authenticated
source/reference state; `links pending-references` lists them.
Archive history preserves provenance and authenticated selections; deleting
completed operational scratch is separate from removing immutable archive revisions.

## Maintained operations

```sh
links runtime-refresh
links preflight
links evaluate
links status --job JOB_ID --summary
links ingest --browser --defer-references URL
links repair-references DOCUMENT_ID --target-resource RESOURCE_ID --browser
```

On macOS, see [the optional OrbStack host](orbstack.md) for isolated-machine
setup, actual negative probes and synthetic regressions. Native Linux commands
keep their existing execution path.

`runtime-refresh` atomically updates only `[security].runtime_manifest` in the
selected configuration, preserving other TOML values and unrelated text. Missing
or ambiguous fields fail. Keep the active installation in one local configuration;
`--config` remains available for intentionally separate installations. Do not
refresh during live ingestion. Refresh requires actual preflight and a matching
baseline before the next source access; it grants no ingestion bypass.

Browser jobs own finite loopback TCP activity that stops on exit/cancellation.
It neither touches pages nor sends CDP commands and cannot prove an accepted
Chrome connection prompt. The [SSH keepalive options](laptop-chrome.md) are the
primary transport fix. `repair-references` uses authenticated candidate receipts,
ordinary review and publication; old roots without receipts require one fresh
owning-root capture. Archived links never provide unsigned navigation authority.

## Tool and file lifecycle

Keep one maintained implementation for reusable operations. Move a useful probe's
synthetic assertions into the corresponding tests or turn a reproducible performance
experiment into a maintained benchmark of the installed algorithm. Temporary pin,
status, keepalive and provider-envelope helpers are superseded by installed
commands and fixed diagnostics; duplicate source checkouts are disposable.

Delete completed/superseded plans, review reports, batch narratives, request files,
configuration copies and scratch probes once their remaining guarantees, limitations
and pending work are recorded in maintained docs/tests. Git history provides past
implementation context. Do not create `history/`, archive-of-scratch or renamed
legacy piles to avoid deletion. Preserve genuinely deferred designs while they
remain relevant; remove them when completed or abandoned.

Inspect ownership and live-job use before deleting active requests, code snapshots
or configurations. Keep private state and the active local configuration intact.
Classify scratch by structural evidence, trusted code or payload-free diagnostics;
do not read raw captures, source documents or provider prose into an agent just
to decide whether an operational file is disposable. Temporary data never becomes
trusted by being moved. Do not bulk promote probes into `scripts/`.

`quarantine/` contains the supervisor-managed URL-only manual safety review list.
It stores no rejected source payloads or media for approval. Temporary raw
quarantine remains private runtime state and is cleaned after each job.
