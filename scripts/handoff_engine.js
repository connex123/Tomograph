// The packager validates the full recording, including the nested VM evidence.
// Replay the ownership and command checks on each in-memory schedule edit.
function evaluateHandoff(original, caseName) {
  "use strict";
  const report = JSON.parse(JSON.stringify(original));

  function requireFact(ok, message) {
    if (!ok) throw new Error(message);
  }

  function fields(obj, names) {
    return obj && typeof obj === "object" && !Array.isArray(obj)
      && Object.keys(obj).length === names.length
      && names.every(key => Object.prototype.hasOwnProperty.call(obj, key));
  }

  function ordered(...times) {
    return times.every((t, i) => Number.isSafeInteger(t) && t >= 0 && (!i || times[i - 1] < t));
  }

  function checkOwners({owners, reply, attempts}) {
    const parents = reply.supervisors;
    const writers = reply.epoch.supervisor.writers;
    const steps = reply.epoch.identity.steps;
    requireFact(owners.length === 3 && writers.length === 3 && parents.length === 3, "expected three witnesses");
    requireFact(attempts.length === 2, "expected two mutation attempts");
    let previous = steps.resumed.host.end_ns;
    for (const [i, mode] of ["hibernate", "wake", "recover"].entries()) {
      const o = owners[i], p = parents[i], w = writers[i];
      requireFact(o.mode === mode && p.mode === mode && w.mode === mode
        && o.source === (i ? "reopened" : "inherited")
        && o.status === (i === 2 ? 0 : -9) && o.status === p.status && o.status === w.status,
        "unexpected witness outcome");
      if (i === 2) {
        requireFact(ordered(owners[0].exit_ns, o.launch_ns, owners[1].launch_ns), "wrong delayed launch");
      } else {
        requireFact(ordered(previous, o.launch_ns), "overlapping witness or late lock acquisition");
      }
      requireFact(ordered(previous, o.locked_ns, p.launch_ns) && ordered(o.launch_ns, o.locked_ns),
        "overlapping witness or late lock acquisition");
      requireFact(ordered(p.launch_ns, w.launch_ns, w.marker_ns, w.exit_ns), "invalid writer sequence");
      if (i) {
        const phase = i === 1 ? "hibernated" : "running";
        const check = p.confirmed;
        requireFact(check && check.phase === phase, "incorrect provider confirmation");
        requireFact(ordered(p.launch_ns, check.start_ns, check.end_ns, w.launch_ns), "confirmation outside recovery window");
      }
      if (i < 2) {
        const a = attempts[i];
        requireFact(a.action === mode && a.machine === 1, "wrong mutation target");
        const after = i ? steps.hibernated.host.end_ns : w.launch_ns;
        requireFact(ordered(after, a.at_ns, p.cli.done_ns), "mutation outside dispatch window");
        requireFact(ordered(w.marker_ns, p.cli.done_ns, p.exit_ns, w.exit_ns, p.cli.reaped_ns), "invalid reply order");
      } else {
        requireFact(p.cli === null && ordered(w.exit_ns, p.exit_ns), "invalid final recovery");
      }
      requireFact(ordered(p.cli ? p.cli.reaped_ns : p.exit_ns, o.blocked_ns, o.exit_ns), "invalid contention window");
      previous = o.exit_ns;
    }
    requireFact(ordered(previous, steps.stopped.host.start_ns), "stop preceded final witness exit");
  }

  function checkCalls(calls, index) {
    const {reply, owners, attempts} = report.witness;
    const parent = reply.supervisors[index], owner = owners[index];
    let previous = parent.launch_ns;
    const wakes = [];
    for (const call of calls) {
      requireFact(fields(call, ["action", "at_ns"]) && ["wait", "get", "exec", "list", "wake"].includes(call.action),
        "unexpected CLI call");
      requireFact(ordered(previous, call.at_ns, owner.blocked_ns), "CLI call outside ownership or out of order");
      if (call.action === "wake") wakes.push(call.at_ns);
      previous = call.at_ns;
    }
    const check = parent.confirmed;
    requireFact(calls.length >= 2 && calls[0].action === "wait" && calls[1].action === "get"
      && ordered(check.start_ns, calls[0].at_ns, calls[1].at_ns, check.end_ns), "missing fresh provider reads");
    if (owner.mode === "wake") {
      requireFact(wakes.length === 1 && ordered(attempts[1].at_ns, wakes[0], parent.cli.done_ns),
        "wake does not match mutation counter");
    } else {
      requireFact(!wakes.length, "unexpected wake during recovery");
    }
  }

  function validate() {
    requireFact(fields(report, ["schema", "witness", "schedule"]) && report.schema === "tomo.delayed.v1",
      "invalid delayed recording");
    checkOwners(report.witness);
    const s = report.schedule;
    const [, wake, recover] = report.witness.owners;
    requireFact(fields(s, ["release_ns", "loser_exit_ns", "resume_ns", "contenders"])
      && Array.isArray(s.contenders) && s.contenders.length === 3, "expected three contenders");
    for (const c of s.contenders) {
      requireFact(fields(c, ["launch_ns", "ready_ns", "try_ns", "status", "calls"])
        && Number.isSafeInteger(c.status) && Array.isArray(c.calls), "invalid contender");
      requireFact(ordered(c.launch_ns, c.ready_ns, s.release_ns, c.try_ns), "invalid release order");
    }
    const [winner, loser] = s.contenders.slice(0, 2).sort((a, b) => a.status - b.status);
    const delayed = s.contenders[2];
    requireFact(winner.status === wake.status && loser.status === 75
      && winner.launch_ns === wake.launch_ns && loser.launch_ns !== wake.launch_ns
      && winner.try_ns < wake.locked_ns, "invalid wake owner");
    requireFact(ordered(Math.max(winner.try_ns, loser.try_ns), s.loser_exit_ns, wake.exit_ns)
      && !loser.calls.length, "invalid busy exit or loser called CLI");
    requireFact(delayed.status === recover.status && delayed.launch_ns === recover.launch_ns
      && delayed.launch_ns < loser.launch_ns && ordered(wake.exit_ns, s.resume_ns, delayed.try_ns, recover.locked_ns),
      "invalid delayed handoff");
    checkCalls(winner.calls, 1);
    checkCalls(delayed.calls, 2);
  }

  if (caseName !== "original") {
    // A broken baseline must never be mistaken for detection of an edit.
    validate();
    const schedule = report.schedule;
    const [first, second, delayed] = schedule.contenders;
    if (caseName === "duplicate-wake") {
      delayed.calls[delayed.calls.length - 1].action = "wake";
    } else if (caseName === "busy-read") {
      const loser = first.status === 75 ? first : second;
      loser.calls.push({action: "get", at_ns: loser.try_ns + 1});
    } else if (caseName === "early-release") {
      schedule.resume_ns = report.witness.owners[1].exit_ns - 1;
    } else {
      throw new Error("unknown challenge");
    }
  }
  try {
    validate();
    return {report, accepted: true, reason: null};
  } catch (error) {
    return {report, accepted: false, reason: error.message};
  }
}
