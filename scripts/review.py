"""Replay Tomograph's pinned evidence and exercise the local repository regression."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

import audit_recordings
import check_checkpoints
import held_review
import review_repo_fork
import repo_phases
import e1_summary
import e1_phases
import e1_series
import e1_repeat
import e1_scale
import e1_boot
import e1_candidates
import multifile_case
import review_multifile
import multifile_drill
import multifile_active
import multifile_driver
import recovery_challenge
import inspection_challenge
import inspection_gate
import fork_swap
import sibling_review
import identity_review
import epoch_review
import supervisor_review
import orphan_review
import cli_review
import reply_review
import pending_review
import witness_review
import race_review
import delayed_review

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "target/debug/tomo"
BOOT_PIN = "c74c4316db2a7eec628debae11176da633f89c6553354014ca060e884e86ac18"
PREFIX_PIN = "c855801a4154e83723fe7c30bb7ff73028b857f6fb4ea2ff54405ea0d57aa29a"


def local_batch(n):
    """Use a new private directory. Verify images, SQLite and verdicts before removing it."""
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)/"batch"
        created = subprocess.check_output([CLI, "experiment", "--local", work, str(n)], timeout=60)
        replay = subprocess.check_output([CLI, "replay", "--evidence", work], timeout=60)
        if created != replay:
            raise ValueError("local evidence replay disagrees with initial result")
        data = json.loads(replay)
    original, tamper, repair = data["jobs"]
    expected = sum(range(1, n+1))
    if not (data["batch_size"] == n and data["live_qualified"] is False
            and original["answers"][1] == str(expected+1) and repair["answers"][1] == str(expected)
            and tamper["policy"] == "reject" and tamper["functional"] == "skipped"):
        raise ValueError("unexpected local retry or protected-test result")
    return data


def review(case, batch):
    if not CLI.is_file():
        raise ValueError("build the verifier with cargo build --locked -p tomo")
    held = held_review.review(ROOT, CLI, case)
    checkpoints = check_checkpoints.audit()
    history = audit_recordings.audit()
    fork, repo = review_repo_fork.compare(ROOT/"docs/runs/repository/sqlite.json",
                                          digest=review_repo_fork.PIN)
    inspected, fresh = review_repo_fork.compare(
        ROOT/"docs/runs/repository/inspected.json", digest=review_repo_fork.INSPECTED_PIN,
        scanner_pin=review_repo_fork.SCANNER_PIN)
    controls, checked = review_repo_fork.compare(
        ROOT/"docs/runs/repository/controls.json", digest=review_repo_fork.CONTROLS_PIN)
    if fresh != repo or checked != repo:
        raise ValueError("local SQLite results changed between recordings")
    prefix = e1_series.replay(ROOT/"docs/runs/e1/prefix", PREFIX_PIN)
    pilot = e1_summary.review()
    pilot["phases"] = e1_phases.summarize()
    ledger = review_multifile.published()
    return dict(schema="tomo.review.v1", live_run=False,
                recorded=dict(multifile=ledger, ledger_drill=multifile_drill.published(ledger),
                              ledger_gate=inspection_gate.published(),
                              ledger_swap=fork_swap.published(),
                              siblings=sibling_review.published(),
                              identity=identity_review.published(),
                              epoch=epoch_review.published(),
                              supervisor=supervisor_review.published(),
                              orphan=orphan_review.published(),
                              cli=cli_review.published(),
                              reply=reply_review.published(),
                              pending=pending_review.published(),
                              witness=witness_review.published(),
                              race=race_review.published(),
                              delayed=delayed_review.published(),
                              ledger_active=multifile_active.published(ledger),
                              ledger_driver=multifile_driver.published(ledger),
                              ledger_twice=multifile_driver.published(ledger, twice=True),
                              held=held, checkpoints=checkpoints, recovery=history,
                              repository=fork, inspected_repository=inspected,
                              repository_phases=repo_phases.published(),
                              candidates=e1_candidates.published(),
                              matched=e1_candidates.published_matched(),
                              repository_controls=controls, e1=pilot, prefix=prefix, repeated=e1_repeat.published(),
                              scale=e1_scale.replay(e1_scale.ROOT, e1_scale.PIN),
                              boots=e1_boot.replay(ROOT/'docs/runs/e1/boot', BOOT_PIN)),
                local=dict(repository=repo, multifile=multifile_case.run(),
                           batch=None if batch is None else local_batch(batch)))


def render(report):
    recorded = report["recorded"]
    held, history = recorded["held"], recorded["recovery"]
    case = held["case"]
    lines = [
        "TOMOGRAPH  /  Offline review",
        "",
        f"Recorded Virtax run   {held['events']} events   |   batch {held['batch']}",
        f"Case {case['number']}   {case['events']} deliveries for {case['unique_ids']} distinct IDs",
        f"Expected {case['expected']}   |   original {case['original']}   |   repair {case['repair']}",
        f"Original passed {held['scores']['left']}/{held['cases']}   |   "
        f"repair passed {held['scores']['right']}/{held['cases']}   |   protected test edit rejected",
    ]
    for name, arm in held["arms"].items():
        lines.append(f"  {name.capitalize()} arm recovered capture {arm['operation']} at event "
                     f"{arm['restart_event']} in generation {arm['generation']}   |   "
                     f"{arm['inspections']} inspections")
    sums = held["arms"]["positive"]["sums"]
    lines.extend([
        f"  Final memory   parent {sums['parent']}   A {sums['a']}   B {sums['b']}   "
        f"late restore {sums['d']}   cold boot empty",
        "  Private challenges excluded from this replay.",
        "",
        f"Separate recordings   {len(recorded['checkpoints'])} checkpoint runs and "
        f"{len(history['recordings'])} recovery drills",
        f"  The drills verified {history['events']:,} events and {history['replies']} public challenge replies.",
    ])
    ledger = recorded["multifile"]
    gate = recorded["ledger_gate"]
    swap = recorded["ledger_swap"]
    grades = {name: result for pair in ledger["pairs"] for name, result in pair["results"].items()}
    lines.extend(["", "Recorded two-file ledger   |   two inspections per fork and four clean VM grades",
                  "  " + "   |   ".join(f"{label} {grades[key]['passed']}/{ledger['cases']}"
                      for key, label in (("before", "original"), ("writer_only", "writer only"),
                                         ("reader_only", "reader only"), ("after", "both"))),
                  f"  Writer only   missing ledger returned {grades['writer_only']['failed']['absent_ledger']['balance']} "
                  "cents instead of 0",
                  "  Reader only   a reused request ID dropped a valid debit in another ledger",
                  f"  Recovery drill   {len(recorded['ledger_drill']['phases'])} operator kills at closed jobs"
                  "   |   all four grades matched",
                  f"  Active VM drill   {len(recorded['ledger_active']['phases'])} operator kills during jobs"
                  "   |   original drivers finished and grades matched",
                  f"  Driver loss   removal {recorded['ledger_driver']['pending']} confirmed by a new writer"
                  f" at event {recorded['ledger_driver']['receipt']}   |   no repeat dispatch",
                  f"  Two driver losses   {recorded['ledger_twice']['generations']} writers"
                  "   |   both VM removals confirmed once   |   grades unchanged",
                  f"  Live grading gate   {gate['blocked']} blocked ({gate['agreeing_blocked']} agreeing pairs)"
                  f"   |   {gate['blocked_launches']} driver launches on rejection"
                  f"   |   control {gate['approved_launches']} driver, {gate['approved_boots']} VM boots",
                  f"  Same files, different forks   {swap['blocked']} swaps blocked"
                  f"   |   {swap['blocked_launches']} launches on rejection"
                  f"   |   matched requests booted {swap['approved_boots']} grading VMs"])
    siblings = recorded["siblings"]["confirmation"]
    lines.extend(["", "Recorded sibling CPU   |   four KVM processes shared one cgroup",
                  f"  All four workload phases matched   |   {len(siblings['task_changes'])} thread-set changes"
                  "   |   per-VM enforcement disabled"])
    wake = recorded["identity"]["wake"]
    lines.append(f"  Hibernation   same guest boot, new KVM process   |   sibling advanced at {wake['progress']} checks")
    epoch = recorded["epoch"]
    lines.append(f"  Live controller recovery   {epoch['kills']} SIGKILLs, {epoch['writers']} writers"
                 f"   |   {epoch['retired']} epochs retired   |   stale sample rejected")
    loss = recorded["supervisor"]
    lines.append(f"  Separate supervisor drill   {loss['supervisor_kills']} supervisors and "
                 f"{loss['writer_kills']} writers killed   |   {loss['checks']} fresh provider checks"
                 f"   |   {loss['progress']} sibling updates")
    orphan = recorded["orphan"]
    lines.append(f"  Surviving writers   {orphan['blocked']} takeovers blocked across "
                 f"{orphan['supervisor_kills']} supervisor deaths   |   {orphan['progress']} sibling updates")
    cli = recorded["cli"]
    lines.append(f"  Surviving Virtax commands   {cli['blocked']} takeovers blocked after both parents died"
                 f"   |   {cli['completed']} commands completed and reconciled")
    reply = recorded["reply"]
    lines.append(f"  Lost CLI results   {reply['lost']} withheld from writers"
                 f"   |   {reply['confirmed']} VM transitions independently reconfirmed")
    pending = recorded["pending"]
    lines.append(f"  Missing VM reads   {pending['refusals']} recoveries deferred"
                 f"   |   {pending['attempts']} CLI mutation attempts for {pending['confirmed']} transitions")
    witness = recorded["witness"]
    lines.append(f"  Lost witnesses   {witness['kills']} killed   |   {witness['reopened']} lock reacquisitions"
                 f"   |   {witness['blocked']} contenders refused   |   {witness['attempts']} CLI mutations")
    race = recorded["race"]
    lines.append(f"  Concurrent replacements   {race['winners']} owners across {race['races']} races"
                 f"   |   {race['busy']} busy exits   |   {race['loser_calls']} CLI calls by losers")
    delayed = recorded["delayed"]
    lines.append(f"  Delayed replacement   {delayed['attempts']} CLI mutations across the full run"
                 f"   |   {delayed['delayed_mutations']} issued by the delayed owner")
    fork = recorded["repository"]
    lines.extend([
        "",
        f"Recorded SQLite repository fork   {fork['machines']} VMs   |   {fork['events']} events",
        f"  Parent and A passed {fork['original']}/{fork['cases']}   |   "
        f"B passed {fork['repair']}/{fork['cases']} after repair   |   unapproved file {fork['tamper']}",
    ])
    inspected = recorded["inspected_repository"]
    lines.extend([
        "",
        f"Recorded SQLite inspection   {inspected['machines']} VMs   |   {inspected['events']} events",
        f"  {inspected['inspections']} independent scans agreed   |   "
        f"fresh graders confirmed original {inspected['clean_original']}/{inspected['cases']} "
        f"and repair {inspected['clean_repair']}/{inspected['cases']}",
    ])
    phases = recorded["repository_phases"]
    lines.append(f"  Image imports {phases['import_us']/1e6:.2f}s of {phases['driver_us']/1e6:.2f}s "
                 "combined driver time   |   handoff excluded")
    candidates = recorded["candidates"]
    outcomes = candidates["arms"][1]["runs"][0]["outcomes"]
    lines.extend([
        "",
        "Recorded candidate comparison   |   independent inspections and clean grades",
        f"  Exception mask {outcomes['mask']['passed']}/8   |   seven-byte index still accepted",
        f"  Full repair {outcomes['after']['passed']}/8   |   no remaining failures",
    ])
    elapsed = candidates["comparisons"]["elapsed_us"]
    for block, (fresh, shared) in enumerate(zip(elapsed["fresh"], elapsed["shared"]), 1):
        lines.append(f"  Block {block}   two separate reviews {fresh/1e6:.2f}s   |   "
                     f"one shared review {shared/1e6:.2f}s")
    lines.append("  The separate reviews also repeat baseline grades and inspections.")
    matched = recorded["matched"]["comparisons"]
    lines.extend(["", "Recorded comparison with equal grading   |   four clean VMs per workflow"])
    for index, (fresh, shared) in enumerate(zip(matched["elapsed_us"]["fresh"],
                                                 matched["elapsed_us"]["shared"]), 1):
        lines.append(f"  Block {index}   separate {fresh/1e6:.2f}s   |   shared {shared/1e6:.2f}s")
    lines.append(f"  Shared review saved {matched['elapsed_us']['combined_pct']:.1f}% elapsed "
                 f"and {matched['cpu_us']['combined_pct']:.1f}% host CPU. Inspection counts still differ.")
    controls = recorded["repository_controls"]
    lines.extend([
        "",
        f"Recorded SQLite controls   {controls['machines']} VMs   |   {controls['events']} events",
        f"  Exception masked   {controls['masked']}/{controls['cases']}   |   seven-byte index still accepted",
        f"  Protected test edit {controls['test_edit']} before execution",
    ])
    pilot = recorded["e1"]
    coverage = pilot["coverage"]
    lines.extend([
        "",
        f"Recorded SQLite pilot   {coverage['trials']} trials   |   "
        f"{coverage['complete_blocks']}/{coverage['blocks']} complete blocks",
        "  Median elapsed time in complete blocks   " + "   |   ".join(
            f"{name} {metrics['elapsed_us']/1e6:.3f}s" for name, metrics in pilot["medians"].items()),
        f"  First image import {pilot['phases']['import_us']/1e6:.3f}s   |   "
        f"first boot {pilot['phases']['boot_us']/1e6:.3f}s   |   medians over 15 trials",
        "  Trial 14 had no measured memory increase. Block 5 excluded. Pilot only.",
    ])
    prefix = recorded["prefix"]["trials"]
    lines.extend(["", "Recorded prepared disk checks   |   one trial per configuration"])
    for size in (1000, 100000):
        times = {t["strategy"]: t["elapsed_us"]/1e6 for t in prefix if t["rows"] == size}
        lines.append(f"  {size:,} postings   |   rebuild {times['cold-replay']:.3f}s   |   "
                     f"disk copy {times['disk-copy']:.3f}s   |   paired restore {times['paired-restore']:.3f}s")
    lines.append("  Both branch digests matched in every run. All four reused parents stayed unchanged.")
    repeated = recorded["repeated"]
    lines.extend(["", "Recorded repeated branching   |   100,000 postings   |   three pairs per batch"])
    for arm in repeated["arms"]:
        label = "one shared parent" if arm["strategy"] == e1_repeat.REUSE else "three fresh parents"
        lines.append(f"  Block {arm['block']}   {label:<19}   {arm['elapsed_us']/1e6:.3f}s elapsed   "
                     f"{arm['cpu_us']/1e6:.2f}s host CPU")
    lines.append("  12 parent checks passed. Two blocks on one host.")
    lines.extend(["", "Recorded batch comparison   |   two operator sessions on one host",
                  "  Savings from sharing one parent   |   session 1   |   session 2   |   combined"])
    for row in recorded["scale"]["comparisons"]:
        first, second = row["savings_pct"]
        metric = "elapsed" if row["metric"] == "elapsed_us" else "host CPU"
        lines.append(f"  {row['pairs']} pairs   {metric:<22}   {first:5.1f}%         {second:5.1f}%         "
                     f"{row['combined_pct']:5.1f}%")
    boots = recorded["boots"]
    lines.extend(["", "Recorded six-pair comparison   |   two Linux boots on one host"])
    for arm in boots["arms"]:
        if arm["strategy"] == e1_boot.REPO:
            lines.append(f"  Boot {arm['boot']}   repair fork {arm['elapsed_us']/1e6:.2f}s   |   "
                         f"parent ready at {arm['preparation_us']/1e6:.2f}s on driver clock   |   "
                         f"{arm['original']}/{arm['cases']} to {arm['repair']}/{arm['cases']}")
    changes = boots["comparisons"]
    lines.append(f"  Six pairs with reuse   {changes['elapsed_us']['combined_pct']:.1f}% less elapsed   |   "
                 f"{changes['cpu_us']['combined_pct']:.1f}% less host CPU")
    repo = report["local"]["repository"]
    lines.extend(["", f"Fresh local checks   {repo['path']}"])
    for name in ("before", "mask", "after", "checkout"):
        result = repo[name]
        label = result.get("revision", name)[:8]
        lines.append(f"  {label}   {result['passed']}/{repo['cases']} passed")
    for name, outcome in repo["before"]["failed"].items():
        lines.append(f"  Original failure   {name}   {outcome}")
    multi = report["local"]["multifile"]
    if any(multi[key]["failed"] != grade["failed"] for key, grade in grades.items()):
        raise ValueError("two-file regression changed during review")
    lines.append("  Local SQLite replay matched all four clean grades, including the exact failures.")
    batch = report["local"]["batch"]
    if batch:
        original, _, repair = batch["jobs"]
        lines.append(f"  Local batch {batch['batch_size']}   retry returned {original['answers'][1]} "
                     f"before repair and {repair['answers'][1]} after   |   evidence replayed")
    lines.extend(["", "No VM started. Offline checks cannot authenticate a host or measure live performance."])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=int, choices=range(1, 10),
                        help="inspect a recorded seeded case (default 2)")
    parser.add_argument("--batch", type=int, help="also run a fresh local ext4 experiment with 2–1000 records")
    parser.add_argument("--json", action="store_true", help="emit the full verified review")
    parser.add_argument("--challenge", metavar="EDIT", help="test a recovered receipt, e.g. original or absent_reads=1")
    parser.add_argument("--handoff", choices=("original", *delayed_review.CHALLENGES),
                        help="verify the delayed takeover or test an offline edit")
    parser.add_argument("--receipt", type=int, choices=(19, 23), help="recovery event for --challenge (default 23)")
    candidates = parser.add_mutually_exclusive_group()
    candidates.add_argument("--inspect", choices=tuple(multifile_case.VERSIONS),
                            help="substitute a recorded file pair before grading")
    candidates.add_argument("--patch-dir", type=Path, help="hash journal.py and balance.py without running them")
    parser.add_argument("--scan", choices=inspection_challenge.SCANS, help="replace the first, second or both reports")
    args = parser.parse_args()
    inspect = args.inspect is not None or args.patch_dir is not None
    if args.handoff and (inspect or any(v is not None for v in
                                        (args.scan, args.challenge, args.receipt, args.case, args.batch))):
        parser.error("--handoff runs separately from other reviews")
    if args.scan and not inspect:
        parser.error("--scan requires --inspect or --patch-dir")
    if inspect and any(v is not None for v in (args.challenge, args.receipt, args.batch, args.case)):
        parser.error("inspection runs separately from receipt, case and batch review")
    if args.receipt is not None and args.challenge is None:
        parser.error("--receipt requires --challenge")
    if args.challenge is not None:
        if args.case is not None or args.batch is not None:
            parser.error("--challenge runs separately from --case and --batch")
        try:
            recovery_challenge.parse(args.challenge)
        except ValueError as exc:
            parser.error(str(exc))
    if args.batch is not None and not 2 <= args.batch <= 1000:
        parser.error("--batch must be between 2 and 1000")
    try:
        if args.handoff:
            recording = delayed_review.recording()
            baseline = delayed_review.analyze(recording)
            edit = None if args.handoff == "original" else delayed_review.challenge(recording, args.handoff)
            if args.json:
                print(json.dumps(dict(accepted=edit is None, baseline=baseline, edit=edit), sort_keys=True))
            else:
                print("Verified recording   One hibernate, one wake, no repeat by the delayed owner")
                if edit:
                    print(f"Rejected offline edit   {edit['change']}   |   {edit['reason']}")
                else:
                    print(delayed_review.timeline(recording))
            return 0 if edit is None else 1
        if inspect:
            result = inspection_challenge.challenge(recovery_challenge.load(), args.scan or "both",
                                                     version=args.inspect, directory=args.patch_dir)
            print(json.dumps(result, sort_keys=True) if args.json else inspection_challenge.render(result))
            return 0 if result["accepted"] else 1
        if args.challenge is not None:
            result = recovery_challenge.challenge(recovery_challenge.load(), args.receipt or 23, args.challenge)
            print(json.dumps(result, sort_keys=True) if args.json else recovery_challenge.render(result))
            return 0 if result["accepted"] else 1
        report = review(args.case or 2, args.batch)
        print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else render(report))
    except (ValueError, LookupError, TypeError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Review failed ({exc})\n")


if __name__ == "__main__":
    raise SystemExit(main())
