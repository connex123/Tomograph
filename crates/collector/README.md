# Local collector and shadow CPU policy

`tomo_collector::doctor()` emits a read-only Linux snapshot. Run `cargo test --locked --offline -p tomo-collector` for parser, real snapshot and synthetic policy tests. No credentials, hostnames, PIDs, mount paths, boot IDs or environment values are emitted.

- KVM checks device metadata only (Linux misc major 10, minor 232). The BTF header check reads 24 bytes and reports declared sizes from a recognized native v1 header. It does not inspect the type graph. Tracepoint layouts include offsets, widths and signedness for selected KVM exit, scheduler switch, wakeup and block issue fields only when all requested fields parse. Metadata visibility is reported separately. These observations cannot prove probe loading, nested virtualization or a live VM boot.
- CPU topology counts online logical CPUs, distinct package IDs and distinct package/core ID pairs in sysfs. A changed online set or unreadable ID makes the topology unknown. A virtual host may synthesize these IDs. The effective cpuset count describes the collector group and can differ from the online count and from thread affinity.
- Global pressure and available memory describe the visible procfs namespace. PSI averages are percentages over 10, 60 and 300 seconds and totals are cumulative microseconds. Missing or malformed data is null. No PSI measurement is synthesized.
- Cgroup values refer to this process's cgroup v2 membership on the standard mount. CPU counters use microseconds, memory values use bytes, and `max` means no local limit. Ancestors can impose tighter limits. For CPU, memory, IO, cpuset and PIDs, `controllers` lists those available to enable and `subtree_control` reports those enabled for children. An empty list records no matching controllers. A null value indicates missing or invalid data. No writes are attempted to test delegation rights. Sequential reads are non-atomic.
- `shadow::evaluate` compares adjacent samples from one independently verified exclusive binding. The caller supplies the remaining CPU budget, a maximum interval and per-sample loss counts. On invalid data discard the interval and require revalidation. A would-pause decision never changes host or guest state. The doctor snapshot alone cannot supply a verified machine binding.

### Advisory lifetime

Use one `shadow::Guard` per controller slot under its writer lock. Persist the highest issued epoch before binding. Tag samples when collected. Retire the epoch on a lifecycle change, even if a guest resumes with identical memory and boot ID. After recovery start unbound with the durable high-water mark. An expired or consumed advisory cannot be used again. The controller must still provide authoritative current identity, exclusive attribution, monotonic time and budget state. The guard has no actuator or durable storage.

The [wake replay](../../docs/runs/siblings/identity/) shows why two individually consistent old samples do not identify a current process.

### Cumulative budgets

Use [BudgetWindow](src/budget.rs) for one controller epoch. Set an absolute start and deadline in the same monotonic clock domain as the samples. The CPU limit and maximum sample interval are in microseconds. Call `observe` for every sample and `poll` on a timer with the authoritative binding even during telemetry loss.

The first accepted sample establishes the baseline. Each adjacent interval is charged immediately through the first crossing. Poll frequency cannot erase a crossing. The advisory includes the excess CPU measured at that sample. Later readings do not renew its lifetime. A gap, duplicate, dropped reading, counter reset or loss of exclusivity disables CPU decisions for this window. The original wall deadline still applies. A different binding or a reversal of controller time retires the entire window. A stale epoch cannot invalidate a newer one.

A poll returns at most one breach over the lifetime of the window. The deadline wins a tie. Discard the window when retiring the epoch. The caller must track time outside the observed intervals and persist budgets and action state separately before using this policy across restarts. No VM actuator is connected.
