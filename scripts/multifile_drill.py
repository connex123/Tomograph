"""Kill the disposable ledger operator after each closed job and verify its receipts."""
import argparse
import multiprocessing
import os
from pathlib import Path
import signal

import review_multifile as op


def worker(send, args, resume):
    def stop(phase, head):
        send.send((phase, head))
        os.kill(os.getpid(), signal.SIGKILL)

    op.capture(**args, resume=resume, checkpoint=stop)
    raise RuntimeError("expected a new checkpoint")


def verify(directory, pin):
    result = op.replay(directory, None)
    with op.archive._directory(directory) as fd:
        trace = op.archive._read(fd, "drill.json", compact=True)
        frozen = op.archive._read(fd, "plan.json", compact=True)
        head = op.repo.ledger.hex_value(trace["initial"], 64)
        cuts = []
        for mode in op.PAIRS:
            bundle = op.archive._read(fd, mode+".json", compact=True)
            rows = bundle["rows"]
            request = op.admit(rows, mode, frozen["scanner_sha256"], op.case.run())
            for stage, record in (("inspected", dict(rows=rows, request=request)), ("graded", bundle)):
                phase = mode+"-"+stage
                head = op.advance(head, phase, record)
                cuts.append(dict(phase=phase, checkpoint=head, signal=9))
    expected = dict(schema="tomo.ledger-drill.v1", initial=trace["initial"], cuts=cuts,
                    recording=result["sha256"], final=head)
    op.require(op.digest(trace) == op.digest(expected) == pin, "wrong recovery transcript")
    return dict(sha256=pin, phases=[cut["phase"] for cut in cuts], recording=result)


def published(baseline):
    report = verify(op.ROOT/"recovery", "9a8c9ead220a2600ac5daf63d07b0082f846a0fc3381c36a1dcd05e82c92b90e")
    for prior, recovered in zip(baseline["pairs"], report["recording"]["pairs"], strict=True):
        op.require(prior["results"] == recovered["results"]
                   and prior["handoff_sha256"] != recovered["handoff_sha256"],
                   "expected matching grades from independent forks")
    return report


def drill(directory, **kwargs):
    args = dict(directory=directory, **kwargs)
    ctx = multiprocessing.get_context("fork")
    resume, cuts = None, []
    for mode, stage in op.PHASES:
        receive, send = ctx.Pipe(duplex=False)
        child = ctx.Process(target=worker, args=(send, args, resume))
        child.start()
        send.close()
        child.join()
        with receive:
            op.require(child.exitcode == -signal.SIGKILL, "operator did not stop at checkpoint")
            phase, resume = receive.recv()
        op.require(phase == mode+"-"+stage, "skipped or repeated phase")
        cuts.append(dict(phase=phase, checkpoint=resume, signal=-child.exitcode))
        print(phase, resume, file=op.sys.stderr, flush=True)
    result = op.capture(**args, resume=resume)
    with op.archive._directory(directory) as fd:
        initial = op.digest(op.archive._read(fd, "started.json", compact=True))
        op.archive._read(fd, "done.json", op.digest(dict(checkpoint=resume, recording=result["sha256"])),
                         compact=True)
    trace = dict(schema="tomo.ledger-drill.v1", initial=initial, cuts=cuts, recording=result["sha256"], final=resume)
    op.publish(directory, "drill.json", trace)
    return verify(directory, op.digest(trace))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    for name in ("live-disposable", "replay"):
        sub = modes.add_parser(name)
        sub.add_argument("directory", type=Path)
        sub.add_argument("pin")
        if name == "live-disposable":
            for option in ("--root", "--binary", "--scanner"):
                sub.add_argument(option, type=Path, required=True)
    args = vars(parser.parse_args())
    command = drill if args.pop("mode") == "live-disposable" else verify
    print(op.archive.canonical(command(**args)).decode())
