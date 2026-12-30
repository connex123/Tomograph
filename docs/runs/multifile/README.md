# Same score, different ledger bugs

Two patches each passed six of eight cases. One still exposed a balance from another ledger. The other silently dropped a valid debit. Only the two-file repair passed all eight cases in a clean grading VM.

![Case matrix showing the writer and reader repairs fail different pairs of tests](grades.svg)

## Compare the repairs offline

[Save repairs.html](https://raw.githubusercontent.com/connex123/Tomograph/main/docs/runs/multifile/repairs.html) and open the saved file in a modern browser with JavaScript and Web Crypto enabled. All data and code are embedded.

1. Start on **Writer only** and **Shared account name**. The query for east includes a 300¢ debit from west. Enable **Reader fix** to exclude it and restore the expected 700¢.
2. Select **Same ID across ledgers** and turn off **Writer fix**. The reader now sees zero because the writer discarded the west debit. Inspect the primary key in `journal.py` and turn the fix back on to restore −300¢.
3. Under **Try a different posting**, change the second request to **r2**. Compare the four balances. This is a local simulation that leaves the VM results unchanged.

![Repair comparison with the wrong ledger highlighted in the writer-only revision](repairs.png)

**Evidence JSON** exports the exact embedded input. The VM reports include failed observations and pass counts. Packaging verifies them against local SQLite. The viewer reconstructs posting annotations and passing values, checks all 32 outcomes, and displays the selected manifest and handoff digests. The embedded fingerprint detects changed data, but anyone replacing the entire file can also replace its verifier. Use the independent replay below to check the original recordings.

From the repository root, rebuild with `python3 scripts/package_repairs.py` or check for drift with `python3 scripts/package_repairs.py --check`. With Playwright and Chromium installed, run `python3 scripts/check_repairs_browser.py` to exercise the local bytes offline.

## What the two repairs change

The synthetic [SQLite fixture](../../../fixtures/multifile-case/) models two ledgers that can reuse request IDs and account names. The writer in `journal.py` must deduplicate requests within a ledger. The reader in `balance.py` must total postings only for the requested ledger and account.

| Revision | Clean VM result | Example from the protected cases |
| --- | ---: | --- |
| Original | 4/8 | Both the writer and reader confuse the two ledgers. |
| Writer only | 6/8 | A balance query for a missing ledger returns 700 cents from another ledger instead of zero. |
| Reader only | 6/8 | A 300-cent debit in the second ledger is dropped because its request ID already exists in the first. The grader reads zero instead of −300 cents. |
| Both files | 8/8 | All posting counts and balances match. |

## What ran on Virtax

The [first fork](complete.json) compared the original with the complete repair. The [second fork](partials.json) compared the partial fixes. Each fork began with its own prepared parent. After both children ran, the parent reproduced the original four failures. A late restore wrote an unapproved replacement to `balance.py` and rejected the change before exercising it.

For each fork, Tomograph made both child filesystems read-only and captured them. Two separate inspector VMs each read copies of both captured disks without mounting them. Each scan required exactly the two allowed files on a single disk, checked their metadata and measured their lengths and hashes. Both scans had to agree before grading.

Each of four clean VMs reconstructed one trusted revision from pinned source snapshots. The handoff binds the inspected history to both file manifests, including the protected-case digest. Replay checks the observed failed cases, insert counts and balances against local execution. A score of 6/8 alone cannot qualify either partial fix.

| Recording | Events | Operations | Inspectors | Clean graders |
| --- | ---: | ---: | ---: | ---: |
| Original and complete | 144 | 54 | 2 | 2 |
| Writer and reader | 144 | 54 | 2 | 2 |

Both runs used Virtax 0.1.21 on a dedicated Linux m7i.xlarge. Machine, disk, Point and network inventories were empty at the end. This verifies a fixed two-file workload. It does not establish safe execution of arbitrary patches, migration of existing databases, or performance savings.

## Replay the evidence

The [plan](plan.json) pins the driver, scanner, guest image, ordered comparisons, files and protected cases. The [collector](https://github.com/connex123/Tomograph/commit/22475bcf9ca4d6da0a8a270c3d6f608ce98af02d) checked private SQLite journals and their JSONL exports. The public recordings use aliases. Their integrity checks cannot authenticate the original host.

From the repository root with Python 3.10 or newer on Linux, run

```sh
python3 scripts/review_multifile.py replay docs/runs/multifile 50eef4efbd77901e716fd7a72592b945f68fd016bd579b03c0e158f614af9418
```

The [offline reviewer](../../../scripts/review.py) includes these results alongside fresh local checks. Regenerate the matrix with `python3 scripts/multifile_chart.py`. The [lab procedure](../../../fixtures/multifile-case/#run-the-inspected-ledger-profiles) describes the live commands.
