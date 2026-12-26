"""Read-only, loopback-only viewer for the native driver's private lab.jsonl."""

import argparse
import json
import os
import stat
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if __package__:
    from .verify_showcase import trace_shape
else:
    from verify_showcase import trace_shape

# Qualified live builds only. The offline showcase pins its historical evidence
# independently. A compatible rule level alone cannot identify a release.
LIVE_RULES = {
    "d9ad17fef3331ffd": 9,   # Virtax 0.1.20
    "8c7846ee18fee6db": 10,  # Virtax 0.1.21
}


def compatible(build, rules):
    return type(build) is str and type(rules) is int and LIVE_RULES.get(build) == rules


ROLES = {"parent": "Parent", "a": "Fork A", "b": "Fork B", "cold": "Cold C", "d": "Restore D"}
CREATES = {"import_image": "disk", "copy_disk": "disk", "boot": "machine",
           "restore": "machine", "capture": "point"}
CLEANUP = {"stop": "machine", "remove_machine": "machine", "remove_disk": "id", "remove_point": "id"}
OBSERVED = {"inventory", "disk_ready", "point_ready", "running", "final_inventory"}
PROOF_OBSERVATIONS = {"prepared", "query", "write_a", "write_b", "reset_a", "cold_final"}
LIMIT = 2 * 1024 * 1024


def unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError
    return record


def summarize(raw, age=0, *, submission=False, proof=False):
    """Only constants, counters and elapsed times leave this boundary."""
    nodes = {name: "Waiting" for name in [ROLES["parent"], "Point", *list(ROLES.values())[1:]]}
    if submission:
        nodes = {key: nodes[key] for key in ("Parent", "Point", "Fork A", "Fork B")}
    owners, pending, events, seen, removed = {}, {}, [], set(), set()
    bindings = {}
    frozen = build = rules = schedule = None
    failures = receipts = elapsed = 0
    final = invalid = baseline = False
    tail = bool(raw and not raw.endswith(b"\n"))
    lines = raw.split(b"\n")[:-1]
    lifecycle = []
    for line in lines:
        try:
            record = json.loads(line, object_pairs_hook=unique)
            action, stage, d = record["action"], record["stage"], record["details"]
            stamp = record["elapsed_us"]
            if type(stamp) is not int or not 0 <= stamp <= 2**53 or not isinstance(d, dict):
                raise ValueError
            if stamp < elapsed or final:
                invalid = True
            elapsed = stamp
            if stage == "observed":
                if action not in OBSERVED and not (proof and action in PROOF_OBSERVATIONS):
                    raise ValueError
            elif stage not in ("intent", "receipt", "failed", "unknown", "error") or action not in CREATES | CLEANUP:
                raise ValueError

            target = None
            if action in ("inventory", "final_inventory"):
                role = "Inventory"
                if (type(d["empty_reads"]) is not int or d["empty_reads"] != 2
                        or not compatible(d["build"], d["rules"])):
                    raise ValueError
                if action == "inventory":
                    if events:
                        raise ValueError
                    baseline = True
                    build, rules = d["build"], d["rules"]
                else:
                    if (build, rules) != (d["build"], d["rules"]):
                        raise ValueError
                    final = True
            elif proof and action in PROOF_OBSERVATIONS:
                role = owners[d["machine"]]
                if bindings[role, "machine"] != d["machine"] or d["machine"] in removed:
                    raise ValueError
            elif action in CLEANUP:
                target = d[CLEANUP[action]]
                role = owners[target]
                kind = "machine" if action == "stop" else action.removeprefix("remove_")
                if target != bindings[role, kind]:
                    raise ValueError
            elif action in ("capture", "point_ready"):
                role = "Point"
                if action == "capture" and d["parent"] != bindings["Parent", "machine"]:
                    raise ValueError
            else:
                role = ROLES[d["role"]]

            if action == "copy_disk" and stage == "intent":
                if not frozen or d["source"] != frozen:
                    raise ValueError
            if action in ("boot", "restore"):
                if d["disk"] != bindings[role, "disk"]:
                    raise ValueError
                if stage == "intent":
                    expected = None if role == "Parent" else bindings["Point", "point"]
                    if d["restore"] is not (action == "restore") or d["point"] != expected:
                        raise ValueError
            key = (action, role)
            if stage == "intent":
                if key in pending:
                    raise ValueError
                pending[key] = target
            elif stage == "receipt":
                if key not in pending or pending[key] != target:
                    raise ValueError
                if action in CREATES:
                    rid = d[CREATES[action]]
                    if not isinstance(rid, str) or not rid or rid in owners:
                        raise ValueError
                    if rid == frozen or (role, CREATES[action]) in bindings:
                        raise ValueError
                    bindings[role, CREATES[action]] = rid
                    owners[rid] = role
                elif action != "stop":
                    removed.add(target)
                del pending[key]
                receipts += 1
            elif stage in ("failed", "unknown", "error"):
                failures += 1
            elif action in ("disk_ready", "point_ready", "running"):
                field = {"disk_ready": "disk", "point_ready": "point", "running": "machine"}[action]
                if bindings[role, field] != d[field]:
                    raise ValueError
                if action == "running":
                    if (bindings[role, "disk"] != d["disk"] or type(d["nics"]) is not int
                            or d["nics"] != 0):
                        raise ValueError
                    seen.add(role)
                elif action == "point_ready":
                    frozen = d["frozen_boot"]
                    if not isinstance(frozen, str) or not frozen or frozen in owners:
                        raise ValueError
                    seen.add(role)
            label = action.replace("_", " ").capitalize()
            if role in nodes and action != "remove_disk":
                nodes[role] = label if stage == "observed" else f"{label} · {stage}"
            events.append([round(stamp / 1000, 2), role, label, stage])
            # Only the proof verifier can accept the worker answers. The
            # progress view projects fixed labels and checks resource order.
            if action not in PROOF_OBSERVATIONS:
                lifecycle.append([role, label, stage])
        except (KeyError, ValueError, TypeError, RecursionError):
            invalid = True

    if invalid or failures:
        status = "Review required"
    elif final and (tail or pending or not baseline or removed != set(owners) or seen != set(nodes)):
        status = "Incomplete lifecycle"
    elif final:
        transitions = lifecycle
        stopped = {role for role, action, _ in transitions if action == "Stop"}
        modes = ("serial", "parallel") if submission else ("continuity",)
        for mode in modes:
            for first in (("Fork A", "Fork B") if mode == "parallel" else ("Fork A",)):
                if transitions == trace_shape(mode, first=first, stopped=stopped):
                    schedule = mode
        status = "Final inventory empty" if schedule else "Incomplete lifecycle"
    elif raw and age >= 15:
        status = "Quiet · outcome unknown"
    elif not events:
        status = "Waiting for journal"
    else:
        status = "Observing"
    return dict(status=status, schedule=schedule, build=build, rules=rules,
                nodes=nodes, seen=sorted(seen), events=events[-80:][::-1],
                count=len(events), receipts=receipts, pending=len(pending), failures=failures,
                invalid=invalid, final=final, partial=tail, elapsed_ms=round(elapsed/1000, 2))


def snapshot(path, *, submission=False, proof=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as file:
            meta = os.fstat(file.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > LIMIT:
                raise ValueError
            raw = file.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise ValueError
            return summarize(raw, time.time() - meta.st_mtime, submission=submission, proof=proof)
    except FileNotFoundError:
        return summarize(b"", submission=submission, proof=proof)
    except (OSError, ValueError):
        return {**summarize(b"", submission=submission, proof=proof), "status": "Journal unavailable", "invalid": True}


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Tomograph · Control room</title>
<style>
*{box-sizing:border-box}body{background:#0c1922;color:#eff8fa;font:15px/1.5 system-ui,sans-serif;margin:0}
main{max-width:1060px;margin:auto;padding:26px 4%}header,section,article{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
h1,h2,p{margin:0}h1{font-size:clamp(25px,5vw,42px);letter-spacing:-.045em}h2{font-size:18px}
header{margin-bottom:28px}header b{font-size:19px;letter-spacing:-.5px}
small,code,button,.state,.time{font:13px/1.5 ui-monospace,monospace}
small{color:#9cbdc8;text-transform:uppercase;letter-spacing:1px;font-size:11px}
p,footer{color:#a4bdc8;font-size:14px}.ok{color:#7ce6bd}.warn{color:#ffc587}
section,.box{background:#142935;border:1px solid #264553;border-radius:16px;padding:20px;margin:16px 0}
.metrics,.children{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.metrics div,.node{padding:14px;border:1px solid #2e4c59;border-radius:11px;background:#10222d}
.metrics b{font-size:24px;display:block}
.node{display:flex;gap:5px;flex-direction:column;position:relative}.node.ok{border-color:#2c8e7e}
.state{color:#bad0d9;font-size:12px;overflow-wrap:anywhere}
.origin{display:flex;align-items:center;justify-content:center;gap:14px;margin:16px 0 26px}
.origin .node{width:220px}.children{position:relative;margin-top:36px}
.children:before,.children .node:after{content:"";position:absolute;border-top:1px solid #56828f}
.children:before{left:calc(12.5% - 4px);right:calc(12.5% - 4px);top:-18px}
.children .node:after{border-left:1px solid #56828f;height:17px;top:-19px;left:50%}
button{background:#1b3946;color:white;border:1px solid #4c717d;padding:6px 12px;border-radius:7px;cursor:pointer}
#feed{max-height:310px;overflow:auto;margin-top:12px}
.row{display:grid;grid-template-columns:1fr 1fr 1.5fr 1fr;gap:6px;border-top:1px solid #274351;padding:9px 0;font-size:14px}
.time{color:#a4bdc8}
footer{margin:20px 0}
@media(max-width:660px){.metrics,.children{grid-template-columns:1fr 1fr}.children:before,.children .node:after{display:none}
.children{margin-top:12px}.origin{margin-bottom:10px}.box,section{padding:12px}
.row,.time{font-size:11px}.row{overflow-wrap:anywhere}.node{padding:10px}}
</style></head><body><main>
<header><b>◉ Tomograph</b><small>Control room · Read only</small></header>
<section><div><small>Native lifecycle</small><h1 id="status" role="status">Connecting</h1>
<p id="note"></p></div><code id="clock"></code></section>
<div class="metrics" id="metrics"></div>
<div class="box"><article><h2>Checkpoint lineage</h2><small id="seen"></small></article>
<div class="origin" id="origin"></div><div class="children" id="children"></div>
<p style="margin-top:15px">A, B and D restore from the Point. C boots a disk copy. Green indicates a readiness observation in this journal.</p></div>
<div class="box"><article><h2>Recent events</h2><button id="toggle">Pause updates</button></article>
<div id="feed"></div></div>
<footer>Elapsed time starts at journal creation. An unmatched intent can be in flight or unresolved. Empty inventory reflects two driver reads. This view cannot verify the experiment verdict or authorize cleanup.</footer>
</main><script>
const get=id=>document.getElementById(id);
const node=(tag,txt,cls='')=>{let e=document.createElement(tag);e.textContent=txt;e.className=cls;return e};
let paused=false,busy=false;
function draw(s){
  const status=get('status');status.textContent=s.status;
  status.className=s.status==='Final inventory empty'?'ok':s.status==='Observing'?'':'warn';
  get('clock').textContent=(s.elapsed_ms/1000).toFixed(3)+' s · last event';
  get('note').textContent=s.invalid?'Unreadable or inconsistent evidence':s.partial?'Waiting for the next complete record':s.final?'Two empty inventory reads recorded':'Polling locally every 500 ms';
  const metrics=get('metrics');metrics.replaceChildren();
  for(const [k,v] of Object.entries({Records:s.count,Receipts:s.receipts,Unmatched:s.pending,Failures:s.failures})){
    const box=node('div','');box.append(node('small',k),node('b',v));metrics.append(box)
  }
  get('seen').textContent=s.seen.length+' / 6 ready milestones';
  const origin=get('origin');origin.replaceChildren();get('children').replaceChildren();
  for(const role of ['Parent','Point','Fork A','Fork B','Cold C','Restore D']){
    const item=node('div','','node'+(s.seen.includes(role)?' ok':''));
    item.append(node('b',role),node('span',s.nodes[role],'state'));
    if(role==='Point')origin.append(node('span','→'));
    (role==='Parent'||role==='Point'?origin:get('children')).append(item)
  }
  const feed=get('feed');feed.replaceChildren();
  for(const [ms,role,label,stage] of s.events){
    const row=node('div','','row');
    row.append(node('span',ms+' ms','time'),node('b',role),node('span',label),node('code',stage,stage==='receipt'||stage==='observed'?'ok':'warn'));
    feed.append(row)
  }
}
async function update(){
 if(paused||busy)return;
 busy=true;
 try{const r=await fetch('/events',{cache:'no-store'});if(!r.ok)throw Error();
 const state=await r.json();if(!paused)draw(state)}
 catch{get('status').textContent='Disconnected';get('note').textContent='Displayed observations may be stale.'}
 finally{busy=false}
}
get('toggle').onclick=()=>{paused=!paused;get('toggle').textContent=paused?'Resume updates':'Pause updates';update()};
update();setInterval(update,500);
</script></body></html>""".encode()


def server(path, port=8765):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_error(403)
                return
            if self.path == "/":
                payload, mime = PAGE, "text/html; charset=utf-8"
            elif self.path == "/events":
                payload, mime = json.dumps(snapshot(path)).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with server(args.journal, args.port) as app:
        print(f"http://127.0.0.1:{app.server_port}/", flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass
