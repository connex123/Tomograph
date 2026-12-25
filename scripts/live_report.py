"""Render a single tomo.live.v1 report as a self-contained, script-free HTML file."""

import argparse
import json
import math
from html import escape
from pathlib import Path

PHASES = {
    "parent": "Start parent", "capture": "Capture Point", "A": "Fork A",
    "B": "Fork B", "cold": "Cold boot C", "D": "Restore D", "cleanup": "Cleanup",
}
STYLES = """
:root{--ink:#152d36;--dim:#50646c;--line:#d5e0dd;--green:#046950;--warn:#924414}
*{box-sizing:border-box}
body{margin:0;background:#f1f5f2;color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1120px;margin:auto;padding:32px 4%}
header,.strip,.metric{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
header{padding-bottom:20px}header b{font-size:19px;letter-spacing:-.6px}
code,.eyebrow,.tag,.num,td:nth-child(n+2){font-family:ui-monospace,monospace}
code{font-size:13px;overflow-wrap:anywhere}
.eyebrow,.tag{font-size:12px;text-transform:uppercase;letter-spacing:1.4px;font-weight:bold}
.hero{background:#12333e;color:white;border-radius:20px;padding:clamp(22px,4vw,42px)}
.hero p{color:#c0d5d9;max-width:65ch;margin-bottom:0}
h1{font-size:clamp(30px,5vw,54px);letter-spacing:-.055em;line-height:1.1;margin:18px 0}
.tag{display:inline-block;padding:6px 12px;border-radius:5px;color:#41220e;background:#ffd89f}
.tag.good{background:#9af1c8;color:#003d2c}
.metrics,.grid{display:grid;gap:16px;margin:16px 0}
.metrics{grid-template-columns:repeat(3,1fr)}.grid{grid-template-columns:1.35fr 1fr}
article,section{min-width:0;background:white;border:1px solid var(--line);border-radius:16px;padding:22px}
article span,p,footer,th{color:var(--dim);font-size:14px}
article b{display:block;font-size:24px;letter-spacing:-.8px}
h2{font-size:21px;margin:0;letter-spacing:-.6px}
h3{font-size:15px;margin:22px 0 0}
p{margin:6px 0 12px}p:last-child{margin-bottom:0}
table{width:100%;border-collapse:collapse;margin-top:18px;text-align:left;font-size:14px}
td,th{padding:12px 5px;border-bottom:1px solid var(--line)}
td:first-child{font-weight:650}th{font-size:12px}
td:nth-child(n+2){font-size:13px;overflow-wrap:anywhere}
.good{color:var(--green)}.warn{color:var(--warn)}
.metric{font-size:14px;margin-top:15px}.num{font-weight:600}
.track{background:#edf2f2;border-radius:3px;height:7px;margin-top:5px}
.track i{display:block;height:100%;border-radius:3px;background:#13745e}
.track i.cold{background:#ba6d27}.track i.setup{background:#547d92}
footer{padding:6px 0 16px;overflow-wrap:anywhere}
@media(max-width:860px){.grid{grid-template-columns:1fr}}
@media(max-width:590px){.metrics{grid-template-columns:1fr;gap:8px}
article{display:flex;justify-content:space-between;align-items:center;padding:12px 16px}
article b{font-size:18px}section{padding:15px}td,th{padding:10px 3px}main{padding:16px 3%}}
@media print{body{background:white}main{padding:0}.hero{background:white;color:var(--ink);border:1px solid var(--line)}
.hero p{color:var(--dim)}section{break-inside:avoid}.track{print-color-adjust:exact}}
"""


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON key")
    return result


def decode_witness(witness):
    """Check the arithmetic independently. The five experiment flags come from the driver."""
    batch, expected = witness.get("batch_size"), witness.get("expected_sum")
    if type(batch) is not int or not 2 <= batch <= 10_000 or type(expected) is not int:
        return None
    checks = ("shared_origin", "volatile_continuity", "cold_distinct",
              "branch_isolation", "late_restore")
    matched = all(witness.get(key) is True for key in checks)
    matched &= expected == batch * (batch + 1) // 2
    grades = witness.get("grades")
    if not isinstance(grades, dict):
        return None
    for role, delta in (("A", 1), ("B", 0)):
        grade = grades.get(role)
        if not isinstance(grade, dict) or type(grade.get("observed")) is not int or type(grade.get("reward")) is not int:
            return None
        matched &= grade["observed"] == expected + delta and grade["reward"] == 1 - delta
    return expected, matched


def format_ms(number):
    return f"{number:,} ms"


def marked_fixture(value):
    if isinstance(value, dict):
        return (any(key in value for key in ("synthetic", "simulated"))
                or value.get("source") in ("synthetic", "simulated")
                or any(marked_fixture(v) for v in value.values()))
    return isinstance(value, list) and any(marked_fixture(v) for v in value)


def plausible_times(data):
    times = data["timings_ms"]
    return times["total"] >= sum(times[k] for k in PHASES) and all(times[k] > 0 for k in PHASES)


def render(data):
    if not isinstance(data, dict) or data.get("schema") != "tomo.live.v1":
        raise ValueError("Expected tomo.live.v1")
    for key in ("build", "sdk"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f"Missing {key}")
    for key in ("verified", "inventory_empty"):
        if type(data.get(key)) is not bool:
            raise ValueError(f"Expected boolean {key}")
    times = data.get("timings_ms")
    if not isinstance(times, dict):
        raise ValueError("Missing timing data")
    for key in (*PHASES, "total"):
        value = times.get(key)
        if type(value) not in (int, float) or not 0 <= value <= 2**63 - 1 or not math.isfinite(value):
            raise ValueError(f"Invalid duration for {key}")
    witness = data.get("witness")
    if not isinstance(witness, dict):
        raise ValueError("Expected witness object")
    decoded = decode_witness(witness)
    synthetic = marked_fixture(data)
    matched = decoded and decoded[1]
    verified = matched and data["verified"] and data["inventory_empty"] and not synthetic and plausible_times(data)
    status = "Synthetic fixture" if synthetic else "Reported verified" if verified else "Review required"
    if matched:
        original = decoded[0]
        rows = [
            ("Parent", "parent", f"{original + 2:,}", "—"),
            ("A · Fork", "A", f"{original + 1:,}", "0"),
            ("B · Fork", "B", f"{original:,}", "1"),
            ("C · Cold boot", "base", "Empty", "—"),
            ("D · Late restore", "D", f"{original + 3:,}", "—"),
        ]
        table = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
        details = f"""
        <table aria-label="Process continuity and graded branch outputs">
        <thead><tr><th>Machine</th><th>Marker</th><th>Sum</th><th>Reward</th></tr></thead>
        <tbody>{table}</tbody></table>
        <h3>Process continuity</h3>
        <p>The parent and its forks started with the same sum of {original:,} across {witness["batch_size"]:,} items. C retained the durable batch but started with an empty worker and a new challenge.</p>
        <h3>Independent writes</h3>
        <p>The driver checked separate disk markers and memory values. A exceeded the expected sum by one. B matched it. Only A and B received rewards.</p>
        <h3>Late restore</h3>
        <p>D resumed from the original Point after the other writes. Its initial sum and marker still matched the captured state.</p>"""
    else:
        reason = "Witness values disagree with the expected branch outcomes." if decoded else "No supported complete witness was supplied."
        details = f"""<p class="warn">{reason}</p>
        <h3>Checks awaiting review</h3><p>Process continuity, independent writes, the cold boot control and the late restore require a complete, consistent transcript.</p>"""

    bars = []
    largest = max(times[k] for k in PHASES) or 1
    for key, label in PHASES.items():
        css = "cold" if key == "cold" else "setup" if key in ("parent", "capture", "cleanup") else ""
        width = 100 * times[key] / largest
        bars.append(f"""<div class="metric"><span>{label}</span><span class="num">{format_ms(times[key])}</span></div>
        <div class="track" aria-hidden="true"><i class="{css}" style="width:{width:.4f}%"></i></div>""")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tomograph · Fork evidence</title><style>{STYLES}</style></head>
<body><main>
<header><b>◉ Tomograph</b><code>Virtax {escape(data['build'])} · SDK {escape(data['sdk'])}</code></header>
<div class="hero">
<div class="strip"><span class="eyebrow">Machine state experiment</span>
<span class="tag {'good' if verified else ''}">{status}</span></div>
<h1>What survives a fork?</h1>
<p>Compare a running worker restored from a Virtax Point with a cold boot from the same disk contents.</p>
</div>
<div class="metrics">
<article><span>Total elapsed</span><b>{format_ms(times['total'])}</b></article>
<article><span>Driver verification</span><b>{'Passed' if data['verified'] else 'Unverified'}</b></article>
<article><span>Final inventory</span><b>{'Empty' if data['inventory_empty'] else 'Not confirmed empty'}</b></article>
</div>
<div class="grid">
<section><h2>Branch observations</h2><p>Last marker and sum implied by each passing check</p>{details}</section>
<section><h2>Phase durations</h2><p>One run · CLI wall time in milliseconds</p>
{''.join(bars)}
<h3>Reading the measurements</h3>
<p>Bars scale to the longest phase. The CLI times SDK operations including waits. Total elapsed also includes connection setup and guest commands. One sample cannot establish a speedup or tail latency.</p></section>
</div>
<footer>Offline summary · tomo.live.v1<br>
Verification and inventory flags come from the driver. This view checks the sums and rewards against the batch size. It cannot authenticate the run or independently observe guest memory.</footer>
</main></body></html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        if args.output.exists() and args.output.samefile(args.input):
            raise ValueError("Use a separate output file")
        raw = args.input.read_text(encoding="utf-8")
        page = render(json.loads(raw, object_pairs_hook=unique_object))
        args.output.write_text(page, encoding="utf-8")
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
