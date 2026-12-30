"""Run a bounded ledger workload in guest A, using only BusyBox tools."""
import hashlib
import secrets
import time

STAGES = ("before", "paused", "resumed")
READ = 'cd /tmp; cat tomo-balances'


def batch(guest, mid, stage, prior):
    if len(prior) >= len(STAGES) or stage != STAGES[len(prior)]:
        raise ValueError("out of order workload")
    start = time.monotonic_ns()
    nonce = secrets.token_hex(16)
    totals = prior[-1]["totals"].copy() if prior else [0] * 4
    rows = []
    for i in range(128):
        digest = hashlib.sha256(f"{nonce}:{i}".encode()).digest()
        account = digest[0] % 4
        amount = int.from_bytes(digest[1:3], "big") % 2001 - 1000
        totals[account] += amount
        rows.append(f"{account} {amount}")
    # The guest consumes its own prior balances. Never ship the oracle totals.
    init = ('test -f tomo-balances' if prior else
            'test ! -e tomo-balances; echo "initial 0 0 0 0" >tomo-balances')
    previous = prior[-1]["nonce"] if prior else "initial"
    command = f"""cd /tmp
{init}
awk -v prev={previous} -v token={nonce} '
NR == 1 {{
    if (NF != 5 || $1 != prev) exit 1
    for (i=0; i<4; i++) bal[i]=$(i+2)
    next
}}
{{ bal[$1]+=$2 }}
END {{
    if (NR != 129) exit 1
    print token,bal[0],bal[1],bal[2],bal[3]
}}' tomo-balances - >tomo-next <<'ROWS'
{chr(10).join(rows)}
ROWS
mv tomo-next tomo-balances
cat tomo-balances"""
    expected = " ".join(map(str, [nonce, *totals]))
    if guest(mid, command) != expected or guest(mid, READ) != expected:
        raise ValueError("guest transaction or readback mismatch")
    return dict(stage=stage, nonce=nonce, totals=totals, start_ns=start, end_ns=time.monotonic_ns())
