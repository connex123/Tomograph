# Grade two forks from held checkpoints

Use a private, empty Virtax 0.1.21 lab with one operator. Follow the [adapter setup](../../../adapters/virtax/) and build the live driver with `virtax-021,fault-drills`. Use the trusted worker and task scanner. Keep the lab root at mode 0700 and the two distinct 32-byte challenges outside the repository. The fixture uses batch 317 and seed 2185029208.

The following Bash commands interrupt both arms. To collect an uninterrupted pair, invoke the same command once without any disconnect or resume flags.

```bash
umask 077
python3 -c 'import secrets,sys; sys.stdout.buffer.write(secrets.token_bytes(64))' > "$LAB/questions.bin"
capture=(python3 infra/test_branch_grade.py --held-checkpoint --review-stdin
  --live-disposable "$LIVE" --grader "$TOMO" --root "$LAB"
  --worker "$WORKER" --worker-sha256 "$WORKER_SHA256"
  --scanner "$SCANNER" --scanner-sha256 "$SCANNER_SHA256")
"${capture[@]}" --disconnect-checkpoint < "$LAB/questions.bin" > "$LAB/pending.json"
job=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["job"])' < "$LAB/pending.json")
resume=("${capture[@]}" --resume-capture "$job")
"${resume[@]}" --check-only < "$LAB/questions.bin"
"${resume[@]}" --disconnect-checkpoint < "$LAB/questions.bin"
"${resume[@]}" --check-only < "$LAB/questions.bin"
"${resume[@]}" < "$LAB/questions.bin" > "$LAB/result.json"
python3 infra/test_branch_grade.py --grader "$TOMO" --replay "$LAB/result.json" \
  --review-stdin --worker-sha256 "$WORKER_SHA256" --scanner-sha256 "$SCANNER_SHA256" \
  < "$LAB/questions.bin"
```

The first interruption leaves the positive parent held at event 10. The next resume completes that arm before interrupting the negative parent. Read-only checks inspect the private journal and two CLI inventories. Only a resume checks the provider labels, storage relationships and a fresh worker response, then records the original operation's receipt at event 11. Preserve the lab and journal if reconciliation fails. Never rerun a capture against retained resources.

Each arm has 144 events, including the hold and four distinct worker sessions. The original parent Point carries the barrier. The two later sibling Points supply frozen disk copies to two inspectors. Both scans must agree before the 28-event seeded grade. The public history uses marker-scoped hashes for resource identities so replay can recompute the barrier and session IDs. Only the private journal contains raw provider identities. The trusted single-writer protocol does not freeze arbitrary guest processes. This mode does not combine capture recovery with later inspection or grader interruptions.
