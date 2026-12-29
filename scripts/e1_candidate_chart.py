"""Show candidate decisions and complete workflow costs from pinned recordings."""
import e1_candidates as candidates


def render(*, matched=False):
    report = candidates.published_matched() if matched else candidates.published()
    arms = report["arms"]
    if matched:
        grades = [g for run in arms[0]["runs"] for g in run["outcomes"]]
        scores = {"before": grades[0]["baseline"], "mask": grades[0]["passed"], "after": grades[1]["passed"]}
        title = "Same clean grades, different workflows"
        note = "Each patch gets a fresh baseline grader and a fresh candidate grader in both workflows."
    else:
        scores = {k: v["passed"] for arm in arms for run in arm["runs"] for k, v in run["outcomes"].items()}
        title = "Which patch fixed the bug?"
        note = "The exception mask still accepted a seven-byte index."
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 432" role="img" aria-labelledby="title desc">',
        '<title id="title">Two candidate patches for a SQLite index bug</title>',
        '<desc id="desc">Clean graders found a remaining failure in the exception mask. '
        'The full repair passed every case. Bars show elapsed time by workflow and phase.</desc>',
        '<rect width="900" height="432" fill="#f5f8fb" rx="12"/>',
        '<g font-family="system-ui,sans-serif" fill="#163247" font-size="15">',
        f'<text x="28" y="41" font-size="24" font-weight="650">{title}</text>',
        '<text x="872" y="40" text-anchor="end">SQLite   /   8 regression cases</text>']
    for i, (key, title, color) in enumerate([("before", "Original", "#50667c"),
                                             ("mask", "Exception mask", "#99520b"),
                                             ("after", "Full repair", "#087360")]):
        x = 28 + 287*i
        score = scores[key]
        parts.append(f'<text x="{x}" y="83" font-weight="600">{title}</text>')
        parts.append(f'<text x="{x+262}" y="83" text-anchor="end" fill="{color}" font-weight="700">{score}/8</text>')
        for n in range(8):
            fill = color if n < score else "#d5e0e8"
            parts.append(f'<rect x="{x+33*n}" y="98" width="30" height="12" rx="2" fill="{fill}"/>')
    parts.append(f'<text x="28" y="142">{note}</text>')
    parts.append('<path d="M28 167H872" stroke="#cfdae1"/>')
    colors = ("#2866ac", "#128374", "#754998", "#cd801d")
    for x, color, label in zip((28, 257, 478, 674), colors,
                               ("Prepare parent", "Fork and inspect", "Clean grading", "Other overhead")):
        parts.append(f'<rect x="{x}" y="191" width="14" height="14" rx="2" fill="{color}"/>')
        parts.append(f'<text x="{x+21}" y="204">{label}</text>')
    scale = 565 / max(a["elapsed_us"] for a in arms)
    for i, a in enumerate(arms):
        x, y = 224, 228 + i*41 + 13*(i//2)
        if i % 2 == 0:
            parts.append(f'<text x="28" y="{y+19}" font-weight="650">Block {i//2+1}</text>')
        label = "Separate" if a["workflow"] == "fresh" else "Shared"
        parts.append(f'<text x="205" y="{y+19}" text-anchor="end">{label}</text>')
        total, setup, fork, grade = (a[k] for k in ("elapsed_us", "preparation_us", "fork_us", "grade_us"))
        for duration, color in zip((setup, fork-setup, grade, total-fork-grade), colors):
            width = scale * duration
            parts.append(f'<rect x="{x:.3f}" y="{y}" width="{width:.3f}" height="28" fill="{color}"/>')
            x += width
        parts.append(f'<text x="{x+10:.3f}" y="{y+19}" font-weight="650">{total/1e6:.2f}s</text>')
    return "\n".join([*parts, '</g></svg>', ''])


if __name__ == "__main__":
    (candidates.ROOT/"comparison.svg").write_text(render())
    (candidates.MATCHED_ROOT/"comparison.svg").write_text(render(matched=True))
