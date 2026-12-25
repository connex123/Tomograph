"""Build a standalone, event-stepped replay from the published redacted trace."""
import json
from pathlib import Path

if __package__:
    from .control_room import PAGE
else:
    from control_room import PAGE


def render(data):
    events = data["events"]
    if not events or len(events) != data["viewer"]["records"]:
        raise ValueError("Incomplete trace")
    if (events[-1][1:] != ["Inventory", "Final inventory", "observed"]
            or data["viewer"]["statuses"][-1] != "Final inventory empty"
            or data["viewer"]["pending"] or data["viewer"]["driver_exit"]):
        raise ValueError("Missing final inventory evidence")
    source = PAGE.decode().split("async function update()")[0]
    source = source.replace("Control room · Read only", "Recorded run · Batch 37")
    source = source.replace("Connecting", "Recorded lifecycle")
    source = source.replace('<div class="metrics"', '''
<div class="box">
<article><b id="position"></b><button id="play">Play</button></article>
<input style="width:100%;accent-color:#80e2b8;margin-top:18px" type="range"
 id="cursor" min="1" value="1" aria-label="Recorded event">
<p>Drag to inspect the recorded lifecycle. Playback advances one event per step.</p>
</div>
<div class="metrics"''').replace('<button id="toggle">Pause updates</button>', '')
    payload = json.dumps(events, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    return source + "const trace=" + payload + ";\n" + """
const cursor=get('cursor'), play=get('play');
cursor.max=trace.length;
let timer;
function step(){
 const count=Number(cursor.value), events=trace.slice(0,count);
 const nodes=Object.fromEntries(['Parent','Point','Fork A','Fork B','Cold C','Restore D'].map(k=>[k,'Waiting']));
 const seen=[];
 let receipts=0, pending=0;
 for(const [ms,role,action,stage] of events){
   if(stage==='intent') pending++;
   if(stage==='receipt'){pending--;receipts++}
   if(Object.hasOwn(nodes,role)&&action!=='Remove disk')
     nodes[role]=action+(stage==='observed'?'':' · '+stage);
   if(action==='Running'||action==='Point ready') seen.push(role);
 }
 const final=count===trace.length;
 draw({status:final?'Final inventory empty':'Recorded lifecycle',nodes,seen,events:events.reverse(),
       count,receipts,pending,failures:0,elapsed_ms:trace[count-1][0],final});
 get('position').textContent='Event '+count+' of '+trace.length;
 get('note').textContent=final?'Two empty inventory reads recorded':'Offline replay · Original event timestamps';
 if(final)stop();
}
function stop(){clearInterval(timer);timer=null;play.textContent='Play'}
cursor.oninput=()=>{stop();step()};
play.onclick=()=>{
 if(timer){stop();return}
 if(+cursor.value===trace.length){cursor.value=1;step()}
 play.textContent='Pause';
 timer=setInterval(()=>{cursor.stepUp();step()},200)
};
step();
</script></body></html>"""


if __name__ == "__main__":
    folder = Path(__file__).resolve().parents[1] / "docs/runs/forks"
    data = json.loads((folder / "observations.json").read_text())
    (folder / "replay.html").write_text(render(data), encoding="utf-8")
