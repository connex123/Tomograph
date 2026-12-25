# Local collector and shadow CPU policy

`tomo_collector::doctor()` emits a read-only Linux snapshot. Run `cargo test --locked --offline -p tomo-collector` for parser, real snapshot and synthetic policy tests. No credentials, hostnames, PIDs, mount paths, boot IDs or environment values are emitted.

- KVM checks device metadata only (Linux misc major 10, minor 232). BTF and tracepoint checks report visibility at conventional paths. Neither proves access, nested virtualization, probe loading, worker readiness or a live VM boot.
- Global pressure and available memory describe the visible procfs namespace. PSI averages are percentages over 10, 60 and 300 seconds and totals are cumulative microseconds. Missing or malformed data is null. No PSI measurement is synthesized.
- Cgroup values refer to this process's cgroup v2 membership on the standard mount. CPU counters use microseconds, memory values use bytes, and `max` means no local limit. Ancestors can impose tighter limits. Controllers visible in the group do not establish delegation rights. Sequential reads are non-atomic.
- `shadow::evaluate` compares adjacent samples from one independently verified exclusive binding. The caller supplies the remaining CPU budget, a maximum interval and per-sample loss counts. On invalid data discard the interval and require revalidation. A would-pause decision never changes host or guest state. The doctor snapshot alone cannot supply a verified machine binding.
