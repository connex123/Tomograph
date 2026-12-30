// The Python packager pins the source bytes. Only the ledger semantics run here.
function simulateLedger(version, scenario) {
  "use strict";
  const scopedWrite = version === "writer_only" || version === "after";
  const scopedRead = version === "reader_only" || version === "after";
  if (!scopedWrite && !scopedRead && version !== "before") throw new Error("Unknown repair version");

  const {postings, read} = scenario;
  if (!Array.isArray(postings) || !Array.isArray(read) || read.length !== 2
      || typeof read[0] !== "string" || typeof read[1] !== "string") {
    throw new Error("Invalid ledger scenario");
  }
  const accepted = new Map();
  const inserted = [], conflicts = [], included = [];
  let balance = 0;
  for (const [index, row] of postings.entries()) {
    if (!Array.isArray(row) || row.length !== 4 || typeof row[0] !== "string"
        || typeof row[1] !== "string" || typeof row[2] !== "string" || !Number.isSafeInteger(row[3])) {
      throw new Error("Invalid posting");
    }
    const [ledger, account, request, cents] = row;
    const key = scopedWrite ? JSON.stringify([ledger, request]) : request;
    const original = accepted.get(key);
    conflicts.push(original ?? null);
    inserted.push(original === undefined ? 1 : 0);
    if (original !== undefined) continue;
    accepted.set(key, index);
    if (account === read[1] && (!scopedRead || ledger === read[0])) {
      included.push(index);
      balance += cents;
      if (!Number.isSafeInteger(balance)) throw new Error("Balance exceeds exact integer range");
    }
  }

  let pass = null;
  if (Object.hasOwn(scenario, "inserted") || Object.hasOwn(scenario, "balance")) {
    if (!Array.isArray(scenario.inserted) || scenario.inserted.length !== inserted.length
        || !scenario.inserted.every(bit => bit === 0 || bit === 1)
        || !Number.isSafeInteger(scenario.balance)) throw new Error("Invalid expected outcome");
    pass = balance === scenario.balance && inserted.every((bit, i) => bit === scenario.inserted[i]);
  }
  return {inserted, balance, pass, included, conflicts};
}

function evaluateRepairs(data) {
  "use strict";
  const {evidence, cases} = data;
  const scenarios = Object.entries(cases);
  if (data.schema !== "tomo.repairs.v1" || scenarios.length !== 8 || evidence.cases !== scenarios.length
      || !Array.isArray(evidence.pairs) || evidence.pairs.length !== 2) {
    throw new Error("Invalid repair recording");
  }
  const summaries = {};
  for (const version of ["before", "writer_only", "reader_only", "after"]) {
    const mode = version === "before" || version === "after" ? "complete" : "partials";
    const pair = evidence.pairs.find(item => item.mode === mode);
    const record = pair?.results?.[version];
    if (!record || Object.keys(pair.results).length !== 2 || !record.failed
        || typeof record.failed !== "object" || Array.isArray(record.failed)) {
      throw new Error("Invalid repair observations");
    }
    let passed = 0;
    const results = Object.fromEntries(scenarios.map(([name, scenario]) => {
      const result = simulateLedger(version, scenario);
      const failed = Object.hasOwn(record.failed, name);
      const observed = record.failed[name];
      if (result.pass !== !failed || (failed && (!observed || Object.keys(observed).length !== 2
          || observed.balance !== result.balance || !Array.isArray(observed.inserted)
          || observed.inserted.length !== result.inserted.length
          || !result.inserted.every((bit, i) => bit === observed.inserted[i])))) {
        throw new Error("Repair outcome mismatch for " + version + " / " + name);
      }
      if (result.pass) passed++;
      return [name, result];
    }));
    if (record.passed !== passed || Object.keys(record.failed).length !== scenarios.length - passed) {
      throw new Error("Repair score mismatch for " + version);
    }
    summaries[version] = {passed, results};
  }
  return summaries;
}
