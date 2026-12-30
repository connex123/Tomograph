"""Try one counterfactual edit to a verified public recovery journal."""
from copy import deepcopy
import re

import multifile_driver as driver

op = driver.op
ROOT = op.ROOT/"twice"


def parse(edit):
    if edit == "original":
        return "original", None
    field, _, raw = edit.partition("=")
    if field in ("target", "machine") and re.fullmatch(r"r[0-9]{2}", raw):
        return field, raw
    if field in ("absent_reads", "operation", "elapsed_us") and re.fullmatch(r"0|[1-9][0-9]{0,11}", raw):
        return field, int(raw)
    if field == "recovered" and raw in ("true", "false"):
        return field, raw == "true"
    raise ValueError("choose original, machine=rNN, target=rNN, recovered=true/false, "
                     "or a nonnegative integer for operation, absent_reads or elapsed_us (up to 12 digits)")


def load():
    plan = driver.read(ROOT, "plan.json")
    record = driver.read(ROOT, "driver.json")
    local = op.case.run()
    # A damaged source is a failed review, never a successful challenge.
    driver.verify_recording(plan, record, driver.TWICE_PIN, local)
    return plan, record, local


def challenge(source, event, edit):
    if event not in (19, 23):
        raise ValueError("choose receipt 19 or 23")
    field, value = parse(edit)
    plan, original, local = source
    grade = deepcopy(original["grade"])
    receipt = grade[event-1]
    details = receipt["details"]
    boot = 13 if event == 19 else 6
    expected = grade[boot-1]["details"]["machine"]
    operation = details["operation"]
    if field == "target":
        grade[operation-1]["details"]["machine"] = details["machine"] = value
    elif field == "elapsed_us":
        receipt[field] = value
    elif field != "original":
        details[field] = value

    # Give the edited copy consistent prefix hashes and its own new digest.
    # This separates contradictions in the history from changes to its identity.
    candidate = driver.evidence(original["rows"], grade, twice=True)
    digest = op.digest(dict(plan=op.digest(plan), recording=op.digest(candidate)))
    try:
        driver.verify_recording(plan, candidate, digest, local)
        valid = True
    except (ValueError, RuntimeError):
        valid = False
    matches = digest == driver.TWICE_PIN
    if matches and not valid:
        raise RuntimeError("verified baseline failed a second replay")
    if matches:
        reason = f"Receipt {event} closes request {operation} for {expected} after two absence checks."
    elif valid:
        reason = ("This edit respects the event order, but its fingerprint differs from the published run. "
                  "Each replacement starts its own clock.")
    elif field == "target":
        reason = (f"Boot receipt {boot} identifies {expected}. Changing both request {operation} and receipt "
                  f"{event} to {value} contradicts the VM stopped at event {operation-1}.")
    elif field == "machine":
        reason = f"Request {operation} removed {expected}. Receipt {event} names {value} instead."
    elif field == "operation":
        reason = f"Receipt {event} must close the pending request {operation}. It references {value} instead."
    elif field == "absent_reads":
        reason = f"Recovery requires exactly two absence checks for {expected}. Receipt {event} reports {value}."
    elif field == "recovered":
        reason = f"Writer {2 if event == 19 else 3} inherited request {operation} and must mark its receipt recovered."
    elif field == "elapsed_us":
        reason = f"Receipt {event} would come after event {event+1} on the same writer’s clock."
    else:
        raise RuntimeError("unexpected challenge result")
    return dict(schema="tomo.receipt-challenge.v1", event=event, edit=edit, accepted=valid and matches,
                protocol_valid=valid, pin_matches=matches, reason=reason,
                original_sha256=driver.TWICE_PIN, candidate_sha256=digest,
                boot_event=boot, expected_machine=expected, request_event=operation,
                before=original["grade"][operation-1:event], after=grade[operation-1:event])


def render(report):
    verdict = "ACCEPTED" if report["accepted"] else "REJECTED"
    status = "valid" if report["protocol_valid"] else "invalid"
    pin = "matches" if report["pin_matches"] else "changed"
    return "\n".join([f"{verdict}   Receipt {report['event']}   |   {report['edit']}",
                      report["reason"], f"Protocol {status}   |   Published fingerprint {pin}",
                      f"Original   {report['original_sha256']}", f"Candidate  {report['candidate_sha256']}",
                      "Offline replay on a copy. No VM started."])


def examples():
    source = load()
    data = {}
    for event, other, old_op in ((19, "r02", 22), (23, "r04", 18)):
        edits = ("original", f"machine={other}", f"target={other}", "absent_reads=1",
                 f"operation={old_op}", "recovered=false", "elapsed_us=0")
        results = [challenge(source, event, edit) for edit in edits]
        for result in results:
            op.require(result["accepted"] == (result["edit"] == "original")
                       and result["protocol_valid"] == (result["edit"] in ("original", "elapsed_us=0")),
                       "challenge no longer produces the expected evidence")
        data[event] = results
    return data


def page():
    from pathlib import Path
    import json
    template = Path(__file__).with_name("recovery_challenge.html").read_text(encoding="utf-8")
    data = json.dumps(examples(), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return template.replace("__EXAMPLES__", data.replace("<", r"\u003c"))


if __name__ == "__main__":
    (ROOT/"challenge.html").write_text(page(), encoding="utf-8")
