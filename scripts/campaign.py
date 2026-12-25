"""Render a verified set of native summaries into an offline, script-free explorer."""
import argparse
import json
from html import escape
from pathlib import Path
from statistics import median

if __package__:
    from .live_report import decode_witness, marked_fixture, plausible_times, render, unique_object
else:
    from live_report import decode_witness, marked_fixture, plausible_times, render, unique_object


STYLE = """
*{box-sizing:border-box}
:root{--ink:#142f37;--light:#dae4df;--accent:#086d5c;--muted:#54696c;--gold:#96500f}
body{background:#f3f5f0;color:var(--ink);font:15px/1.48 system-ui,sans-serif;margin:0}
main{width:min(1140px,94%);margin:26px auto 48px}
header,.line,.origin,.cap{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
header{margin-bottom:22px;font-size:18px;font-weight:750;letter-spacing:-.5px}
code,small,.pill,.num,.tag,td{font:13px/1.45 ui-monospace,monospace;font-variant-numeric:tabular-nums}
small,.tag{letter-spacing:1.4px;text-transform:uppercase;font-size:11px;font-weight:700}
code{overflow-wrap:anywhere;color:var(--muted)}
h1,h2,h3,p{margin:0}
h1{font-size:clamp(30px,4vw,47px);letter-spacing:-.055em;line-height:1.1;margin:8px 0}
h2{font-size:22px;letter-spacing:-.7px}h3{font-size:15px}
p,footer{color:var(--muted);font-size:14px}
.hero{background:#12333e;color:#fff;border-radius:20px;padding:26px 30px}
.hero small,.hero .pill{color:#b7f3da}.hero p{color:#c8dcdc}
.pill{border:1px solid #497076;border-radius:50px;padding:5px 12px}
.metrics,.children,.choices{display:grid;gap:12px;grid-template-columns:repeat(4,minmax(0,1fr))}
.metrics{margin-top:22px}.metrics div{border-top:1px solid #456069;padding-top:13px}
.metrics b{display:block;font-size:29px;letter-spacing:-1px}.metrics span{color:#c8dcdc;font-size:13px}
section,details{background:white;border:1px solid var(--light);border-radius:18px;padding:23px;margin-top:16px}
.choices{grid-template-columns:repeat(auto-fit,minmax(120px,1fr));margin:15px 0 20px;gap:8px}
label,summary{cursor:pointer}
label{display:block;padding:9px 15px;border:1px solid #c8d5d1;border-radius:10px;font-size:14px;font-weight:650}
label small{display:block;opacity:.85}
label:hover,summary:hover{background:#e0f3ea}
input{position:absolute;opacity:0;width:1px;height:1px}
input:checked+label{background:var(--accent);color:white;border-color:var(--accent)}
input:focus-visible+label{outline:3px solid #e3903f;outline-offset:2px}
.panel{display:none}
.origin{background:#edf5f1;border-radius:10px;padding:13px 17px}
.origin b,.child b,.dot{color:var(--accent)}
.num{font-size:14px}
.children{position:relative;margin-top:36px}
.children:before,.origin:after,.child:before{content:"";position:absolute;border-color:#96b1ae;border-width:0;border-style:solid}
.children:before{top:-18px;left:calc(12.5% - 4.5px);right:calc(12.5% - 4.5px);border-top-width:1px}
.origin{position:relative}.origin:after{bottom:-18px;height:18px;left:50%;border-left-width:1px}
.child{position:relative;border:1px solid var(--light);border-radius:12px;padding:15px;min-width:0}
.child:before{height:18px;left:50%;top:-19px;border-left-width:1px}
.child b{font-size:21px;display:block;letter-spacing:-.6px;margin:10px 0 2px}
.child p{font-size:13px}.child .num{font-size:12px}.child .tag{color:var(--accent)}
.cold{background:#fff9ee;border-color:#f0ddb9}.cold b,.cold .tag{color:var(--gold)}
.child .cap{margin-top:14px;padding-top:10px;border-top:1px solid var(--light)}
.note{margin-top:16px;padding-top:14px;border-top:1px solid var(--light)}
summary{font-size:18px;font-weight:690;border-radius:5px}details[open] summary{margin-bottom:12px}
.scroll{overflow:auto}
table{border-collapse:collapse;width:100%;font-size:14px;margin:10px 0}
td,th{border-bottom:1px solid var(--light);text-align:right;padding:10px 7px;white-space:nowrap}
td:first-child,th:first-child{text-align:left}th{font-size:12px;color:var(--muted)}
.distribution{width:48%}
.track{margin:0 10px;position:relative;height:32px;background:linear-gradient(#cbd9d5,#cbd9d5) center/100% 1px no-repeat}
.dot{position:absolute;width:9px;height:9px;border-radius:50%;background:currentColor;transform:translateX(-50%)}
.dot.coldDot{color:var(--gold)}
footer{padding:20px 4px}footer p{margin-top:7px}
@media(max-width:780px){
.metrics,.children{grid-template-columns:repeat(2,minmax(0,1fr))}
.children:before,.origin:after,.child:before{display:none}.children{margin-top:12px}
.hero,section,details{padding:16px}.metrics b{font-size:24px}.child{padding:11px}
.distribution{min-width:185px}.choices{grid-template-columns:repeat(3,minmax(0,1fr))}
label{padding:8px;font-size:12px}.child b{font-size:17px}
}
@media(max-width:430px){.choices{grid-template-columns:repeat(2,minmax(0,1fr))}.child b{font-size:15px}}
@media print{body{print-color-adjust:exact}.hero,section,details{break-inside:avoid}.scroll{overflow:visible}}
"""


def fmt(value):
    return f"{value:,}".removesuffix(".0")


def panel(i, report):
    timing = report["timings_ms"]
    w = report["witness"]
    n = w["expected_sum"]
    children = [
        ("A", "Fork A", n + 1, "Counted the first item twice.", "Reward 0"),
        ("B", "Fork B", n, "Ignored the duplicate item.", "Reward 1"),
        ("cold", "Cold boot C", 0, "Same batch on disk, fresh process.", "Disk only"),
        ("D", "Late restore D", n + 3, "Recovered the original sum, then added three.", "Point"),
    ]
    cards = ""
    for key, title, value, explanation, verdict in children:
        cards += f"""
        <div class="child {'cold' if key == 'cold' else ''}">
        <h3>{title}</h3><b>{'0' if key == 'cold' else fmt(n)} → {fmt(value)}</b>
        <p>{explanation}</p>
        <div class="cap"><span class="tag">{verdict}</span><span class="num">{fmt(timing[key])} ms</span></div></div>"""
    return f"""
    <div class="panel" id="run{i}" aria-labelledby="label{i}">
    <div class="origin"><div><b>Parent → Point</b> · {fmt(w['batch_size'])} items
    <div class="num">Sum at capture {fmt(n)} · Parent after capture {fmt(n + 2)}</div></div>
    <div class="num">Capture {fmt(timing['capture'])} ms</div></div>
    <div class="children">{cards}</div>
    <p class="note"><b>Run {i:02d}</b> · Parent setup {fmt(timing['parent'])} ms · Cleanup {fmt(timing['cleanup'])} ms · Total {fmt(timing['total'])} ms</p>
    </div>"""


def distribution(label, samples):
    low, high = min(samples), max(samples)
    marks = ""
    for i, value in enumerate(samples):
        x = 50 if high == low else (value - low) * 100 / (high - low)
        marks += (f'<span class="dot {"coldDot" if label == "Cold C" else ""}" '
                  f'title="Run {i + 1} · {fmt(value)} ms" style="left:{x:.3f}%;top:{i % 3 * 10}px"></span>')
    return f"""<tr><th scope="row">{label}</th><td>{fmt(low)}</td>
    <td class="distribution"><div class="track">{marks}</div></td>
    <td>{fmt(high)}</td><td><b>{fmt(median(samples))}</b></td></tr>"""


def generate(records):
    if not isinstance(records, list) or not records:
        raise ValueError("Expected a nonempty array of native reports")
    for i, report in enumerate(records, 1):
        render(report)  # Reuse the single-run schema, numeric and timing guards.
        w = report["witness"]
        if (not report["verified"] or not report["inventory_empty"]
                or marked_fixture(report) or not plausible_times(report)
                or not (decode_witness(w) or (0, False))[1]):
            raise ValueError(f"Run {i} is incomplete, synthetic or inconsistent")
        if any(report[k] != records[0][k] for k in ("sdk", "build")):
            raise ValueError("Mixed platform versions")
    count = len(records)
    columns = {"capture": "Capture", "A": "Fork A", "B": "Fork B", "cold": "Cold C",
               "D": "Restore D", "cleanup": "Cleanup", "parent": "Parent", "total": "Total"}
    timings = {k: [r["timings_ms"][k] for r in records] for k in columns}
    restores = timings["A"] + timings["B"] + timings["D"]
    metrics = "".join(
        f"<div><span>{label}</span><b>{fmt(median(sample))} ms</b></div>"
        for label, sample in [(f"Point restores · {3*count}", restores),
                              (f"Cold boots · {count}", timings["cold"]),
                              ("Point capture", timings["capture"]), ("Total elapsed", timings["total"])]
    )
    controls, panels, rules, raw = [], [], [], []
    for i, r in enumerate(records, 1):
        batch = fmt(r["witness"]["batch_size"])
        controls.append(f"""<div><input type="radio" name="run" id="select{i}" aria-controls="run{i}" {'checked' if i==1 else ''}>
        <label id="label{i}" for="select{i}"><small>Run {i:02d}</small>Batch {batch}</label></div>""")
        rules.append(f".explorer:has(#select{i}:checked) #run{i}{{display:block}}")
        panels.append(panel(i, r))
        raw.append(f'<tr><th scope="row">{i:02d}</th><td>{batch}</td>' +
                   "".join(f"<td>{fmt(timings[key][i-1])}</td>" for key in columns) + "</tr>")
    dist = "".join(distribution(label, timings[key]) for key, label in columns.items())
    headers = "".join(f"<th>{label}</th>" for label in columns.values())
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tomograph · Native fork explorer</title>
<style>{STYLE}{''.join(rules)} @supports not selector(:has(*)){{.panel{{display:block;margin:20px 0}}.choices{{display:none}}}}</style>
</head><body><main>
<header><span>◉ Tomograph</span><code>Virtax {escape(records[0]['build'])} · SDK {escape(records[0]['sdk'])}</code></header>
<div class="hero"><div class="line"><small>Native Virtax experiment</small>
<span class="pill">{count}/{count} verified · Final inventories empty</span></div>
<h1>One checkpoint, four outcomes</h1>
<p>Three branches resumed a pending calculation. The disk-only control started at zero.</p>
<div class="metrics">{metrics}</div>
<p style="margin-top:14px;font-size:13px">Medians across the supplied reports · Restore times pool A, B and D.</p></div>
<section class="explorer"><div class="line"><h2>Follow a batch</h2><small>Initial sum → final sum</small></div>
<p>Select a run to trace the parent and its children. Each child used a separate disk copy.</p>
<div class="choices" role="radiogroup" aria-label="Select a run">{''.join(controls)}</div>
{''.join(panels)}
<p class="note">The worker checked process continuity and separate disk markers. A and B are fixed retry paths. Only B matched the expected sum. The diagram reconstructs state transitions from reported checks and the known fixture.</p></section>
<section><h2>Timing distribution</h2>
<p>Milliseconds · Each row spans its own minimum to maximum. Hover a dot for the run and time. Equal values can overlap.</p>
<div class="scroll"><table><thead><tr><th>Phase</th><th>Min</th><th>Individual runs</th><th>Max</th><th>Median</th></tr></thead>
<tbody>{dist}</tbody></table></div>
<p>Child phases include copying the frozen boot disk, waiting for readiness, creating the guest and observing it running. Total elapsed also covers connection setup, guest commands and verification. Time to a guest response was not measured separately.</p></section>
<details><summary>All phase times in milliseconds</summary>
<div class="scroll"><table><thead><tr><th>Run</th><th>Batch</th>{headers}</tr></thead><tbody>{''.join(raw)}</tbody></table></div></details>
<footer><b>Scope of the evidence</b>
<p>The driver reports verification and final inventory. This page checks sums and rewards against the batch size. Private IDs and commitments are omitted. It cannot authenticate the reports or establish isolation against hostile guests.</p>
<p>Fixed phase order and shared caches can correlate runs. These observations support no production performance, tail latency or crash recovery claim.</p></footer>
</main></body></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        if args.output.exists() and args.output.samefile(args.input):
            raise ValueError("Use a separate output file")
        reports = json.loads(args.input.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        args.output.write_text(generate(reports), encoding="utf-8")
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
