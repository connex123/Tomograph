# Release candidate review

[Tomograph](../../README.md) / [Experiment guide](../experiments.md) / Release checks

**Scope** · This review covers the [updated video](../demo/#watch-the-recorded-walkthrough), the original demo from [22a6876](https://github.com/connex123/Tomograph/commit/22a6876259eda8cf51204c8b1897720c2e090157) and the [fresh-host repeat](../runs/proof/rehearsal/). The archive, recording, diagrams, video and timeline are pinned in [SHA256SUMS](SHA256SUMS). Use a trusted revision as the source of these checksums. A checksum alone cannot establish authorship.

## Rehearse from a clean checkout

Use x86-64 Linux with Python 3.10+, rustup, a C compiler, Bash and GNU coreutils. The first build needs the pinned Rust toolchain and dependency downloads. From the repository root run

```sh
git rev-parse HEAD
cargo build --locked -p tomo
env -i PATH="$PATH" bash scripts/rehearse_release.sh
```

The rehearsal reads local files and starts no VMs. Clearing inherited variables does not disable network access. The [public-replay job](../../.github/workflows/ci.yml) runs these checks separately from the full workspace build on Ubuntu 24.04 with Python 3.10. [Find a run by commit](https://github.com/connex123/Tomograph/actions/workflows/ci.yml).

| Check | Expected result |
| --- | --- |
| Eight published assets | Every checksum matches. The timeline and ZIP rebuild byte for byte. |
| Python ZIP | 347 events, seed 1327046951, three rejected simulations and a final PASS |
| Python and Rust-backed replay | Matching history and handoff digests, scores of 1/9 and 9/9, protected edit rejected |
| Fresh-host repeat | Both recordings have distinct histories and agree on all 36 answers. Duplicate evidence fails. |
| Edited recordings | Both CLIs reject each of the three [viewer edits](../demo/#verify-the-edits) without relying on a file digest |
| [Four-block benchmark](../runs/e1/balanced/) | Published totals give 30.8% less elapsed time and 33.4% less host CPU. Raw host samples remain private. |

Run the [browser checks](../demo/#verify-the-edits) separately for layout, navigation and exported files. For a standalone Python-only review, use the [ZIP instructions](../runs/proof/portable/).

## Evidence and remaining work

- **Recorded workload.** The [operator notes](../runs/proof/pooled.md#public-trial-and-offline-replay) document two excluded attempts and an export retry. The public data verifies the final recording. It cannot establish live isolation or provider cleanup.
- **Public data.** The [exporter](../../infra/export_pool.py) checks the private replay before publishing and excludes the original run tokens, source disk identifiers and private challenge keys. A targeted check of tracked documentation and both ZIPs at the reviewed revision found no AWS ARNs, long EC2 instance or volume IDs, AWS access key IDs with AKIA or ASIA prefixes, or private-key headers. This limited check does not cover the full Git history.
- **Independent operator.** Start with the [credential-free Linux build check](../runs/proof/pooled.md#build-and-test-without-a-cloud-account). Ask a second operator to follow the [dedicated lab procedure](../runs/proof/pooled.md#reproduction) with the documented public seed. Record the revision, OS, Virtax version, setup and execution times, recovery counts, grade order, inventory before and after, connectivity restoration and discrepancies. Keep private receipts off GitHub. The hosted replay checks existing evidence. Independent live reproduction remains open.
- **Submission.** The [official rules](https://virtax.dev/hackathon/) and [hand-in form](https://virtax.dev/hackathon/submit/) checked January 1, 2027 specify a January 2, 2027 deadline at 23:59 CET (22:59 UTC). A registered member supplies the team name, member email, public repository, accessible video of up to three minutes and a short engineering description. The demo link is optional. The [narrated replay](../demo/replay.mp4) runs 2 minutes 48 seconds. Confirm eligibility, Discord membership and GitHub verification privately. The last hand-in counts.

## Dependency review

The [crate inventory](crates.tsv) covers 185 distinct external name/version pairs. The workspace locks 57 and the Virtax adapter locks 182, with 54 in common. All 185 archives matched their lockfile checksums and supplied a license declaration. All five Virtax 0.1.21 packages declare Apache-2.0.

These counts include optional and platform-specific packages. Before distributing binaries, review the actual build, bundled native sources, notices and combined license terms, particularly for `matchit`, `ring` and `unicode-ident`. The inventory excludes Python development tools and guest images. The 13 local Rust packages have no declared distribution license. The project owner still needs to decide the terms.

To regenerate the inventory use Python 3.11+ for `tomllib`. Both fetch commands include dependencies for other platforms.

```sh
cargo fetch --locked
(cd adapters/virtax && cargo fetch --locked)
python3 -I -S scripts/locked_licenses.py | diff -u docs/release/crates.tsv -
```
