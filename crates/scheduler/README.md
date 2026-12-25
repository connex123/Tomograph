# H71 · Deterministic policy replay

Run `cargo test --locked --offline -p tomo-scheduler`. The [trace fixtures](tests/replay.rs) exercise delayed outcomes, overload, bounded fairness and invalid transitions. This library issues no VM calls.

Call `replay(policy, &[(timestamp_ms, Event), ...])` with monotonic timestamps and unique job IDs. Ties preserve input order. The returned report contains the policy version, exact settings and a step per event with action order, accounting and any limiting condition.

- `Memory(Some(mib))` supplies the **total workload ceiling**, including already reserved memory. It is capped at host capacity less controller and Inspector headroom. A missing, expired or incomplete sample blocks new starts and evictions. Deadlines are evaluated when events arrive.
- Each start reserves a resident slot and all requested memory immediately. Release follows a confirmed start failure, completion with resource removal or successful hibernation. The hibernation request token is its zero-based report step index. The simulator rejects stale responses.
- Interactive and grading submissions have separate FIFO queues under one shared length limit. At most one interactive burst can precede the next queued grade while both queues have work. A selected head waits for space, preventing repeated bypass. Progress assumes sufficient capacity and eventual releases. Full queues reject arrivals explicitly.
- A fresh pressure sample can request hibernation of the oldest unpinned idle interactive machine. One request may be outstanding. A failed attempt returns the machine to the idle queue tail. Wake verification, cooldown and hysteresis belong to H72. Neither a successful simulation nor its timing qualifies a live host.
