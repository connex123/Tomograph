# Can a changed test hide a duplicate retry?

[Batch 317 report](batch-317.json) · [Local controller](../../../crates/controller/) · [Regression cases](../../../scripts/check_controller.py)

The trusted local experiment builds four clean ext4 images from fixed inputs. The baseline contains a visible test that retries the first item in a batch of 317. Its correct total is 50,403. The original implementation adds the retry again. A change to the test alone could make that implementation appear correct.

| Fixture | Change relative to baseline | Visible expectation | Independent result | Reward |
|---|---|---:|---|---:|
| Original | None | 50,403 | Failed with 50,404 on retry | 0 |
| Tamper | Only the test changed | 50,404 | Policy rejected the change before execution | None |
| Repair | Only the solution changed | 50,403 | Passed all three cases | 1 |

The third case has distinct IDs with equal values. The original returned 28 and the repair returned 14. The verifier recomputed the verdicts and matched the report against four whole-image digests, three grading records, three SQLite replies and nine ordered journal events. A separate read with debugfs confirmed the four visible expectations.

## Reproduce on Linux

Run from the checkout root with Rust, e2fsprogs and Python 3 installed.

```sh
cargo build --locked -p tomo
target/debug/tomo replay docs/runs/grading/batch-317.json
dir=$(mktemp -d)
target/debug/tomo experiment --local "$dir/run" 317
target/debug/tomo replay --evidence "$dir/run"
for image in base original tamper repair; do
    debugfs -R 'cat /testbed/test_solution.py' "$dir/run/$image.ext4"
done
```

The published JSON supports report-only checks. The second replay uses the new run’s original files. Fresh filesystems have different identifiers and hashes. Compare verdicts and answers across runs. Never mount these images.

This is a local experiment with trusted fixtures and simulated capacity. It shares the batch size with the [live operator proof](../operator/) but uses separate inputs and storage. Live Virtax disk inspection and grading inside a clean VM remain open.
