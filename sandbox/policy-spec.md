The installed launcher constructs fixed Bubblewrap arguments without a shell.
It requires Linux x86_64, user/PID/network/IPC/UTS/cgroup namespaces, disabled
nested user namespaces, capability dropping, a new session and parent-death
termination. Runtime manifest entries are exact regular files with SHA-256;
neither host root nor project/home/tmp directory trees are mounted. Input is a
sealed read-only memfd. Scratch and output directories are private sized tmpfs.
The only output bridge is one inherited writable memfd exposed through a fixed
namespace-local `/proc/self/fd` symlink, sealed after worker/reaper exit.
No host output directory is mounted. stdout/stderr have separate byte ceilings
and are discarded, never returned as diagnostics.

The fixed x86_64 seccomp program rejects other ABIs, network/socket operations,
host-control/namespace/kernel interfaces and process creation. clone is allowed
only for same-address-space threads; clone3 returns ENOSYS for libc fallback.
CPU, memory, process count, file size, core dumps and wall time have host limits.
The namespace bootstrap closes all runtime descriptors except that result
bridge, caps worker descriptors at 1024 and applies its process count limit
after namespace creation. The parent kills/reaps the process group on every timeout/error; PID namespace
exit removes remaining namespace members. Sealing refuses lingering writable
mappings. Node compatibility requires an actual extraction fixture test.

`security.runtime.build_runtime_manifest` records installed trusted runtime and
worker files explicitly. Each launch copies precisely those integrity-checked
files into a private supervisor-owned runtime snapshot and binds only that
snapshot read-only, avoiding argument/descriptor ceilings without exposing host
directory trees. Node runs with fixed `--jitless --max-old-space-size=256`,
verified against the pinned runtime and offline extractor fixture. Its manifest is a deployment artifact and changes
invalidate preflight. The example manifest intentionally fails preflight.
`python -m link_processing.security.host_job preflight --config POLICY` must run
as a normal host job outside any nested sandbox that blocks user namespaces.
There is no unsafe bypass. Actual file/proc/socket/network/fork/descriptor/quota
memory-exhaustion and timeout probes must pass before live collection. Production inference
compatibility/evaluation and authenticated-browser target tests are separate
gates. This policy makes no universal semantic detection claim.
