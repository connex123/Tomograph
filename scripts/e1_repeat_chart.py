"""Render the two observed blocks as proportional phase totals from pinned data."""
from e1_repeat import ROOT, REUSE, published


def render():
    arms = published()["arms"]
    colors = ("#2362aa", "#0a8977", "#de9129")
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 384" role="img" aria-labelledby="title desc">',
             '<title id="title">Preparing one parent versus three for six SQLite branches</title>',
             '<desc id="desc">Each block compares three pairs of branches. Reuse reduced setup time in both orders.</desc>',
             '<rect width="900" height="384" fill="#f6f9fb" rx="12"/>',
             '<g font-family="system-ui,sans-serif" fill="#132c40" font-size="15">',
             '<text x="28" y="40" font-size="24" font-weight="650">Three branch pairs per batch</text>',
             '<text x="872" y="39" text-anchor="end" font-size="14">100,000 SQLite postings</text>']
    for x, color, label in zip([28, 286, 544], colors,
                               ["Prepare and capture", "Copy through parent check", "Retirement and overhead"]):
        parts.append(f'<rect x="{x}" y="65" width="14" height="14" rx="2" fill="{color}"/>')
        parts.append(f'<text x="{x+21}" y="78">{label}</text>')
    for tick in range(0, 36, 5):
        x = 238 + 15*tick
        parts.append(f'<path d="M{x} 104v230" stroke="#cedae1"/>')
        parts.append(f'<text x="{x}" y="358" text-anchor="middle" font-size="13">{tick}s</text>')
    for i, arm in enumerate(arms):
        x, y = 238, 112 + i*53 + 18*(i//2)
        if i % 2 == 0:
            parts.append(f'<text x="28" y="{y+21}" font-weight="650">Block {arm["block"]}</text>')
        label = "One parent" if arm["strategy"] == REUSE else "Three parents"
        parts.append(f'<text x="218" y="{y+21}" text-anchor="end">{label}</text>')
        total, setup, work = arm["elapsed_us"], arm["preparation_us"], sum(arm["copy_to_check_us"])
        for duration, color in zip((setup, work, total-setup-work), colors):
            width = duration * 15 / 1e6
            parts.append(f'<rect x="{x:.3f}" y="{y}" width="{width:.3f}" height="32" fill="{color}"/>')
            x += width
        parts.append(f'<text x="{x+10:.3f}" y="{y+22}" font-weight="650">{total/1e6:.2f}s</text>')
    return "\n".join([*parts, '</g></svg>', ''])


if __name__ == "__main__":
    (ROOT/"comparison.svg").write_text(render())
