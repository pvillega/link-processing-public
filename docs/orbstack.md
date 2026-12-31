# Optional OrbStack host on macOS

Native Linux continues to use the ordinary `links` commands and Bubblewrap.
`links orbstack` is an explicit macOS alternative using the same Linux workers.
Trusted code, private state and captured files use separate transfers. Native
Linux remains the default, and the reviewer receives no browser or filesystem
tools.

## Commands

Install the project's locked Python dependencies on the Mac first. OrbStack must
already be installed. Run these as ordinary host commands; a coding sandbox may
block OrbStack's local control socket. Use authorized host execution while keeping
the inner isolation probes enforced. From this repository:

```sh
uv run links orbstack setup --machine link-processing-eval
uv run links orbstack restore --machine link-processing-eval
uv run links orbstack check-urls --machine link-processing-eval https://example.org/article
uv run links orbstack status --machine link-processing-eval
uv run links orbstack preflight --machine link-processing-eval
uv run links orbstack test --machine link-processing-eval
uv run links orbstack test --machine link-processing-eval --suite all
uv run links orbstack evaluate --machine link-processing-eval
uv run links orbstack ingest --machine link-processing-eval https://example.org/article
uv run links orbstack audit --machine link-processing-eval
```

`setup` creates the named Ubuntu 24.04 machine if absent, with 4 GiB memory,
two CPU cores and a 16 GiB disk limit. It requires isolated mode, network isolation,
no forwarded SSH agent and no host mounts; an existing machine with different
access settings is refused. The default name is `link-processing`; the live
evaluation used the explicit `link-processing-eval` name above.

Provisioning installs trusted Ubuntu packages inside that machine, UV 0.13.6,
and Node 24.21.0 matching `package.json`. The official Node archive is checked
against its release checksum. Python and JavaScript dependencies use `uv.lock`
and `package-lock.json`; npm lifecycle scripts are disabled. Provisioning can
take several minutes and does not request any article.

Only the four package manifests, `src/`, `workers/`, synthetic `tests/` and
`scripts/benchmarks/` are transferred over stdin. Symlinks are refused. There are
no shared Mac folders;
`documents/`, `media/`, inputs, private configuration, `.git`, agent instructions,
credentials and authentication state are excluded from code updates. The guest
keeps one trusted code installation and separate private runtime state. A guest
lock prevents overlapping updates, tests and ingestion. Tests run in a temporary
code-only workspace excluding the restored configuration, archive and keys.

`restore` explicitly transfers an owner-created `migration-state/` snapshot
(ledger, approval key, state files and configuration; never commit it) and
the checkout's documents/media into the guest. It refuses existing state and
nonempty archive destinations, validates archive paths and keeps private files
owner-only. Active private state lives at
`$HOME/.local/share/link-processing-orbstack/private-state`, independent of a
temporary location in the supplied configuration. Unique settings are preserved;
the installation-specific runtime pin is regenerated. `check-urls` and `audit`
authenticate the restored selections before any new source request.

After preflight and evaluation, `ingest` captures explicitly requested content
through the native Linux pipeline and private subscription broker. Public HTTP
articles need no browser. A restored archive can have different policy bindings
from the new installation. Retained selections require matching bindings;
ordinary ingestion must not silently rewrite the historical archive to fix this.

For an explicitly authorized archive-wide migration, `uv run links orbstack
migrate-metadata --machine link-processing-eval` rebinds unchanged historical
captures using authenticated approval and deterministic body/date/provenance
checks. It preserves source bodies, processed dates and attachment bytes, but
creates new public metadata revisions. It does not rescreen unchanged content or
revisit sources. This broad operation is separate from capturing one article.

Publication authenticates the guest's current selections, then copies exact
reviewed bytes back into this checkout. Every transferred file is hash-checked;
existing immutable captures cannot be overwritten. Changes to the shared links
or manual-review projections are checked against their values before the job,
so an owner's concurrent edit stops publication. Historical files are retained.

`preflight` refreshes the guest's exact runtime pin and runs all 17 existing
negative checks. `test` runs actual worker fixtures plus architecture/host
regressions; `--suite all` runs the complete regression suite with actual
isolation fixtures enabled. Results include a digest of the trusted source bundle.
An error returns a nonzero exit status. No raw source data enters these commands.

`evaluate` uses the installed `codex-multi-auth` subscription manager on the Mac
and the current economical/capable/frontier catalog bindings. It starts a
temporary authenticated loopback proxy with API-key routes disabled. The guest
and trusted host broker exchange serialized inference requests over private
stdin/stdout pipes; only count/status diagnostics reach the operator. The model
receives an empty tool list and `tool_choice: none`. OAuth credentials remain on
the Mac. The guest receives no proxy token, browser, credentials or host mount.
No `codex exec` or ordinary tool agent is used. The provider timeout comes from
the guest configuration. Code updates and evaluation share the same guest lock.

The synthetic baseline saves a configuration/policy-bound receipt in guest
private state. Re-run it after relevant code or role changes. A successful
baseline establishes compatibility, not universal injection detection. The
installed manager's library entry point is required; a missing or incompatible
installation fails closed rather than using another inference provider.

To stop the dedicated machine when idle, use the native command:

```sh
orb stop link-processing-eval
```

The machine and its private state remain available for later evaluation.

## Linux compatibility and isolation

The existing x86_64 BPF output is unchanged; a regression binds its exact Linux
SHA-256. A separate AArch64 policy uses the corresponding Linux syscall numbers,
including socket denial, clone3 fallback and thread-only clone restrictions.
The runtime builder and launcher also recognize ARM64 OCR libraries and the ELF
loader. Both architectures retain Bubblewrap namespaces, immutable sealed input
and output, read-only runtime mounts, closed inherited descriptors, cleared
environment, fork/socket denial and scratch/output/time/memory limits.

OrbStack's outer isolated mode removes Mac filesystem and integration access.
Its network-isolation option still permits internet access for trusted collection
and provisioning; the inner worker's seccomp/network namespace enforces its
network denial. Machines share OrbStack's Linux kernel. These probes validate
the configured worker boundary, not kernel-escape resistance or a separate-kernel
VM boundary. See [OrbStack's security model](https://docs.orbstack.dev/machines/isolated)
and [architecture](https://docs.orbstack.dev/architecture).

## Verified behavior and remaining work

A dedicated Ubuntu 24.04 AArch64 machine passes all 17 actual isolation checks,
including memory/output exhaustion and timeout cleanup, and the full regression
suite runs there with no skips. The native OCR fixture discovers its
architecture's library directory instead of skipping ARM64. These are
compatibility and worker-isolation results; successful publication is a
separate acceptance condition. Browser-dependent sources additionally need the
constrained Chrome bridge; public HTTP articles do not require browser access.

Other evaluated macOS routes remain alternatives: [Apple container](https://github.com/apple/container)
provides a separate VM per container; [Anthropic's sandbox-runtime](https://github.com/anthropics/sandbox-runtime)
wraps native Seatbelt, whose custom policy language is [unsupported by Apple DTS](https://developer.apple.com/forums/thread/777509).
Neither is configured here. Linux-specific sealed objects mean that changing only
the launcher would not provide a native macOS supervisor.
