"""Render each verified interval, in milliseconds, without network or GUI dependencies."""
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from infra.test_seeded_grade import summarize, windows


def chart(runs):
    summary = summarize(runs)
    groups = [windows(r["elapsed_us"]) for r in runs]
    disks = [r["elapsed_us"]["graded"] for r in runs]
    imports = [[(t[j]-t[i])/1e6 for t in disks] for i,j in ((1,3),(8,10))]
    ceiling = max(row["max"] for row in summary.values())
    step = next(n*10**exp for exp in range(16) for n in (1, 2, 5) if 5*n*10**exp >= ceiling)
    def x(us):
        return 225 + 490 * us / (5*step)
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 520" width="960" height="520" role="img" aria-labelledby="title desc">',
           '<title id="title">Virtax grading intervals in milliseconds</title>',
           '<desc id="desc">Each dot is a recorded interval. Vertical bars mark medians. The table below lists ranges.</desc>',
           '<rect width="960" height="520" rx="12" fill="#101c2c"/>',
           '<g font-family="system-ui,sans-serif" fill="#f1f6fa">',
           '<text x="30" y="42" font-weight="700" font-size="23">Checkpoint and grading timings</text>',
           '<text x="30" y="71" fill="#bfd0df" font-size="15">Virtax 0.1.21  ·  Three jobs on one host  ·  Disk setup in seconds  ·  Driver intervals in milliseconds</text>',
           '<text x="920" y="230" text-anchor="end" font-size="13" fill="#bfd0df">MEDIAN</text>']
    for index, (label, values) in enumerate(zip(("First grader disk", "Second grader disk"), imports)):
        y = 94 + 34*index
        median = statistics.median(values)
        width = 490 * median / max(map(statistics.median, imports))
        out.append(f'<text x="30" y="{y+15}" font-size="16">{label}</text>')
        out.append(f'<rect x="225" y="{y}" width="{width:.2f}" height="18" rx="3" fill="#72b7ff"/>')
        out.append(f'<text x="920" y="{y+15}" text-anchor="end" font-size="17" fill="#72b7ff">{median:.3f} s</text>')
    out.append('<text x="30" y="175" font-size="13" fill="#bfd0df">Median time from image import request to disk ready, three samples each.</text>')
    out.append('<path d="M30 197 H930" stroke="#354459"/>')
    out.append('<text x="30" y="230" font-size="16" font-weight="600">Driver intervals</text>')
    for i in range(6):
        pos = x(step*i)
        out.append(f'<path d="M{pos} 240 V472" stroke="#354459"/>')
        out.append(f'<text x="{pos}" y="230" text-anchor="middle" font-size="13" fill="#bfd0df">{step*i/1000:g}</text>')
    for index, (key, name) in enumerate([("capture", "Capture"), ("inspection", "Inspect disk pair"),
                                         ("grade", "Run nine cases"), ("cleanup", "Clean up")]):
        y = 268 + 58*index
        samples = sorted(t for group in groups for t in group[key])
        median = statistics.median(samples)
        out.append(f'<text x="30" y="{y+6}" font-size="17">{name}</text>')
        out.append(f'<path d="M{x(samples[0]):.2f} {y} H{x(samples[-1]):.2f}" stroke="#598994" stroke-width="2"/>')
        lanes = [-100]*7
        for t in samples:
            lane = min(range(7), key=lambda j: (lanes[j]+8 > x(t), abs(j-3), lanes[j]))
            lanes[lane] = x(t)
            out.append(f'<circle cx="{x(t):.2f}" cy="{y+(lane-3)*7}" r="3.4" fill="#67e7cd"><title>{t/1000:.3f} ms</title></circle>')
        out.append(f'<path d="M{x(median):.2f} {y-24} v48" stroke="#ffc16a" stroke-width="2"/>')
        out.append(f'<text x="920" y="{y+6}" text-anchor="end" font-size="17" fill="#ffc16a">{median/1000:,.1f} ms</text>')
    out.append('<text x="30" y="500" font-size="13" fill="#bfd0df">Dots show individual journal intervals. Gold bars mark medians. Intervals are measured separately.</text></g></svg>')
    return "\n".join(out)+"\n"


if __name__ == "__main__":
    folder = ROOT/"docs/runs/grading"
    runs = json.loads((folder/"seeded-021.json").read_bytes())["runs"]
    (folder/"intervals.svg").write_text(chart(runs))
