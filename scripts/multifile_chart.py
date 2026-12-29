"""Render case outcomes from the pinned clean grades after verifying both forks."""
import json

import review_multifile as ledger

LABELS = {
    "empty": "Empty ledger",
    "signed_cents": "Signed amounts",
    "same_ledger_retry": "Retry in the same ledger",
    "different_accounts": "Separate accounts",
    "same_request_different_ledgers": "Same request ID across ledgers",
    "retry_after_ledger_switch": "Retry after switching ledgers",
    "shared_account_name": "Account name in two ledgers",
    "absent_ledger": "Missing ledger",
}
COLUMNS = {"before": "Original", "writer_only": "Writer only",
           "reader_only": "Reader only", "after": "Both files"}


def render():
    report = ledger.published()
    grades = {name: result for pair in report["pairs"] for name, result in pair["results"].items()}
    cases = json.loads((ledger.case.ROOT/"cases.json").read_bytes())
    ledger.require(cases.keys() == LABELS.keys() and grades.keys() == COLUMNS.keys(), "coverage changed")
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 920 496" role="img" aria-labelledby="title desc">',
        '<title id="title">Same score, different ledger bugs</title>',
        '<desc id="desc">Each partial fix passes six cases. Only the combined repair passes all eight. '
        'Failed cells show the balance the grader observed in cents.</desc>',
        '<rect width="920" height="496" rx="12" fill="#f5f8fb"/>',
        '<g font-family="system-ui,sans-serif" fill="#163247" font-size="15">',
        '<text x="28" y="42" font-size="25" font-weight="650">Same score, different ledger bugs</text>',
        '<text x="892" y="41" text-anchor="end">SQLite   /   Clean VM grades</text>',
        '<text x="28" y="102" font-weight="650">Protected test</text>']
    for i, (name, label) in enumerate(COLUMNS.items()):
        x = 389 + i*143
        parts.append(f'<text x="{x}" y="84" text-anchor="middle" font-weight="600">{label}</text>')
        parts.append(f'<text x="{x}" y="106" text-anchor="middle">{grades[name]["passed"]}/{len(cases)}</text>')
    for row, (test, label) in enumerate(LABELS.items()):
        y = 123+row*39
        parts.append(f'<text x="28" y="{y+22}">{label}</text>')
        for col, name in enumerate(COLUMNS):
            x = 322 + col*143
            failure = grades[name]["failed"].get(test)
            bg, fg, text = ("#d9efe8", "#0b584d", "Pass") if failure is None else (
                "#ffdfca", "#8a3417", f'Fail · {failure["balance"]}¢')
            parts.append(f'<rect x="{x}" y="{y}" width="134" height="33" rx="5" fill="{bg}"/>')
            parts.append(f'<text x="{x+67}" y="{y+22}" text-anchor="middle" fill="{fg}">{text}</text>')
    parts.append('<text x="28" y="470">Failed cells show the observed balance. Tests check both posting counts and balances.</text>')
    return "\n".join([*parts, '</g></svg>', ''])


if __name__ == "__main__":
    (ledger.ROOT/"grades.svg").write_text(render())
