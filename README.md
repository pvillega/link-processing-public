# Link processing

`links` captures web pages, posts, transcripts and bookmark exports as Markdown
documents with YAML metadata, ready to move into a notes vault and hand to AI
agents later. It treats every captured byte as hostile: the content may try to
instruct an agent, smuggle data out, or hide text from a human reader.

The supervisor keeps source text away from any agent that has tools:

- **Parsers run in networkless sandboxes.** HTML, bookmark, PDF, caption and OCR
  workers run under Bubblewrap with no network, no fork, a cleared environment,
  a read-only pinned runtime and hard CPU, memory and output limits
  ([launcher](src/link_processing/security/launcher.py),
  [seccomp filter](src/link_processing/security/seccomp.py)).
- **Isolation is tested, not assumed.** Before any source is fetched, `links
  preflight` runs 17 real escape attempts inside the sandbox and stops if any
  succeeds ([preflight](src/link_processing/security/preflight.py)).
- **Screening models get data and return data.** Reviewers receive a hashed
  capsule of text blocks and must answer with a strict JSON schema of verdicts
  and block IDs. Any tool call, extra output or unknown ID fails the review
  ([schemas](src/link_processing/review/schemas.py),
  [validator](src/link_processing/security/review_validator.py)).
- **Hidden and active content is made visible and inert.** Invisible Unicode
  becomes literal escapes such as `\u{200B}`, and raw HTML or image syntax is
  escaped so it never renders ([text encoding](src/link_processing/archive/text_encoding.py),
  [inert syntax](src/link_processing/archive/inert_syntax.py)).
- **Only code decides where to go next.** URLs pass strict public-address, DNS
  and redirect checks; models can only pick IDs from a list code built
  ([URL policy](src/link_processing/collect/url_policy.py),
  [HTTP egress](src/link_processing/collect/egress.py)).
- **Output stays untrusted.** Screening lowers risk; it does not make content
  safe. Saved documents never become instructions, permissions or code.

Read [the isolation policy](sandbox/policy-spec.md) and
[implementation status](docs/link-processing-implementation-status.md) for the
full design and its known limits.

## Install

Requires Linux, Python 3.12+, Node, Bubblewrap and an existing Codex subscription
session exposing its trusted runtime Responses transport. No separately billed
API fallback is configured. The native Linux path remains the default. On macOS,
the optional [OrbStack host](docs/orbstack.md) runs the Linux supervisor in a
dedicated isolated machine, restores an existing archive's state and publishes
screened captures back into this checkout.

Install the locked dependencies:

```sh
uv sync --locked
npm ci --ignore-scripts
uv run links setup
uv run links tokenizer-setup
uv run links preflight
uv run links evaluate
```

Image OCR additionally uses the local Tesseract library and English language data.
On Debian/Ubuntu, install them before refreshing the runtime:

```sh
sudo apt-get install --no-install-recommends libtesseract5 tesseract-ocr-eng
uv run links runtime-refresh
uv run links preflight
uv run links evaluate
```

The runtime pins the native libraries, their dependencies and language data.
Image decoding and OCR run only in the networkless worker. Missing OCR dependencies
leave an explicit image-text extraction gap; they do not authorize host parsing.

`setup` pins exact local runtime files and dependencies in a private manifest
outside the repository. `evaluate` runs a small synthetic compatibility baseline
on the current economical and capable roles. This checks basic detection and
schema behavior; it cannot prove that every injection will be detected.
The default model bindings come from the current Codex catalog. Explicit role
bindings can be configured without changing the skill.

The private state directory defaults to the user's XDG state location. A custom
directory must be outside the repository, owner-only (`0700`), with no symlinks:

```sh
uv run links --config config/local.toml setup --state-dir /path/to/private-state
```

Run the supervisor as a host command if your coding sandbox blocks network
sockets or nested user namespaces. Preflight always checks enforced isolation;
there is no production switch to bypass it. After changing worker code or
dependencies, refresh the runtime pin in the existing configuration and repeat
preflight and evaluation. This preserves browser settings, role overrides and
limits; a new configuration copy is unnecessary:

```sh
uv run links runtime-refresh
uv run links preflight
uv run links evaluate
```

## Quick start

```sh
uv run links ingest https://example.org/article
uv run links current
uv run links status --job JOB_ID --summary
```

Documents land in `documents/`, attachments in `media/`, and the URL-only
manual safety review list in `quarantine/`. All three are created on first use
and ignored by Git, because captured third-party content belongs to each
installation. See [operations](docs/operations.md) for every command, including
bookmark imports, browser capture, manual review and archive maintenance.

## Tests

```sh
uv run pytest -q
```

The suite is synthetic: fixtures are written for the tests, and no test reads
real pages or calls a real model. Transport tests use a loopback HTTP server
and need local socket permission. Fake inference providers exist only in tests
and cannot authorize production publication.

The real sandbox probes need a host with unprivileged user namespaces:

```sh
LINK_PROCESSING_ACTUAL_ISOLATION=1 uv run pytest -q tests/test_actual_isolation.py
```

## Documentation

| Guide | Covers |
| --- | --- |
| [Operations](docs/operations.md) | Every `links` command |
| [Implementation status](docs/link-processing-implementation-status.md) | What each adapter and guarantee does, and its limits |
| [Isolation policy](sandbox/policy-spec.md) and [seccomp policy](sandbox/seccomp-policy.md) | The worker sandbox contract |
| [Repository layout](docs/repository-layout.md) | Folders and file lifecycle |
| [Laptop Chrome](docs/laptop-chrome.md) | Capturing sign-in pages through your own Chrome |
| [OrbStack host](docs/orbstack.md) | Running the Linux supervisor on macOS |
| [Supplied page files](docs/supplied-page-files.md) | Importing saved pages and transcripts |
| [Transcript sources](docs/transcript-sources.md) | Where video and podcast transcripts come from |

## License

[MIT](LICENSE). Captured documents are third-party content and are not covered
by this license; keep them out of the repository.
