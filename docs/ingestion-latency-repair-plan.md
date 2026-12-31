# Deferred inference concurrency

Status: deferred until payload-free phase timings and maintained synthetic
benchmarks show enough benefit. Root-first capture, transport keepalive, timing,
primary-first ingestion and signed reference repair are implemented; their current
behavior is recorded in [implementation status](link-processing-implementation-status.md).

If the subscription/provider supports concurrent requests, start with at most two
independent fragment requests. Keep immutable fragment plans, neighbouring overlap,
complete source coverage, the independent output pass and ordered join evidence.
Reserve shared request/token budgets centrally before dispatch; existing mutable
broker counters and progress callbacks are not a concurrent scheduler.

Stop dispatch after content rejection, cancel or await in-flight requests, and
preserve stable denial latches. Joins start only after every required fragment has
validated. Concurrency must not retry rejection, evade account limits, reduce
coverage or change capacity/budget policy. Browser operations retain serialized
paced execution in their pinned task tab.

Use synthetic providers to verify out-of-order completion, shared budgets,
cancellation, provider errors, rejection, progress accounting and unchanged exact
coverage/terminal approvals. Compare measured latency and request/token totals
against sequential operation. No concurrency implementation or new rollout is
authorized solely by this retained design.
