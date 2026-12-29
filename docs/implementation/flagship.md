# Flagship experiment and release priorities

The next milestone is one experiment a reviewer can challenge and reproduce. The [master design](../master-plan.md) defines the engineering gates. This sequence updates their priority after the [316-event grading run](../runs/branch-grade/held.md). Keep the original ticket IDs and their acceptance tests. Expand fault coverage when it protects an end-to-end experiment or closes a known correctness gap.

**Verified milestone.** The [SQLite repository experiment](../runs/repository/) now runs on restored machines and is included in the offline reviewer. Two independent disk reads and clean grading now cover one allowlisted source file. The clean graders reproduced both original failures and all eight repair passes. The [separate controls](../runs/repository/#can-a-misleading-patch-pass) caught a patch that only masked the exception and refused a changed assertion before execution. These controls used a trusted driver and fixed changes. The [first E1 pilot](../runs/e1/) matched all 18 outcomes. Five blocks had complete measurements. First image import took 64.3% of elapsed time at the median. The [six-run Virtax follow-up](../runs/e1/prefix/) matched both branch digests at 1,000 and 100,000 postings. Each reuse trial built its own parent. Next test repeated forks from one owned parent, charge all setup and retirement costs, and validate resource attribution before freezing a confirmation plan.

## P0 · Give the reviewer control

1. **Single entry point (G1, G4, G5, G8).** Start with an offline review of the pinned held grading run, three checkpoint recordings and sixteen public-challenge drills. Let the reviewer select a seeded case and run a fresh local batch. Label the origin of each result. A corrupt recording, changed grade or failed local check must fail the command. Keep the private challenges off GitHub.
2. **Repository workload (G3–G5).** Reproduce a real bug against two pinned revisions and an independent expected result. First compare the revisions locally. Then package the same source, dependency manifest, setup and tests into a prepared guest. Keep protected tests outside the candidate's write scope. Fork once after setup. Preserve the baseline on A, apply the repair on B and try a test edit on a separate control. Verify the candidate tree from frozen copies and rerun in clean graders. Require the same failed cases and passes as the local oracle. Include a candidate that merely suppresses the failure. Record whether changes came from a fixture, human or agent. Allow autonomous changes only after containment checks pass.
3. **Matched comparison (E1, G6–G8).** Compare boot plus prefix replay, direct Virtax Point forks and Tomograph-managed forks. Freeze the workload, expected state, verdicts, host profile and order before running. Separate cold and warm setups. Record setup, capture, restores, grading, cleanup, CPU time, peak memory, storage and failures. Keep failed attempts in the denominator. Reject a comparison with different outputs. Start with a pilot to estimate variance. Freeze a new confirmation plan before publishing effect sizes or latency tails. The [measurement gates](performance.md) still apply.
4. **Live operator path (G1–G5).** On an explicitly selected disposable lab, accept reviewer inputs and perform one fresh experiment. Show what was inherited, the changed answer, independent file reads, the denied edit and the recovered dispatch. Export one redacted bundle and replay it without provider access. Check that a protected sentinel survives and every owned resource is accounted for. Keep the host offline when running a recorded review.

## P1 · Establish trust and reproducibility

- **Reliability and security (G2, G3, G6).** Test a lost hold acknowledgment, a lost child binding and a second interruption during inspection or grading in the same held run. Reject mismatched ownership and stale sessions. Demonstrate resource attribution, descendant cleanup, isolation and bounded output before allowing untrusted workloads. A failed safety check blocks that workload.
- **Independent reproduction and hand-in (G8, G9).** Have another operator start from a clean compatible Linux host. Record prerequisites, setup time, execution time, cleanup and discrepancies. Recheck the [official rules](https://virtax.dev/hackathon/), registration, Discord and GitHub verification. Review provenance, licensing, README, release revision and redaction. Record a demonstration of at most three minutes and keep an uncut run available. Verify submission confirmation privately before the 2 January 2027 deadline at 23:59 CET.

## Evidence required for the next decision

| Question | Evidence |
| --- | --- |
| Did the reviewer run new work? | Separate fresh local results, recorded provider events and fresh live runs in every output |
| Can the repair be trusted? | Pinned before and after sources, independent cases, inspected candidate hashes and rejected test edit |
| Does branching pay off? | Matched correct outcomes with raw resource samples, uncertainty and failure counts |
| Can someone else reproduce it? | Clean-host log and replay from the published revision |

The existing held grading run uses a fixed batch of 317 and controlled edits. Changing an offline case selection does not change a recorded VM. No current speedup, general guest freeze, autonomous repair or hostile-workload isolation claim follows from this plan.
