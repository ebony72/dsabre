"""summ_v2.py BASE.jsonl ARM.jsonl [ARM2.jsonl ...] -- EPR / time summary.

Per circuit: best-of-seeds (the paper's protocol) and per-seed mean, for the
base and each arm; then geometric means and each arm's change against base.
Best-of-3 is noisy, so the per-seed mean is the column to trust.
"""
import json, sys
from math import prod
from collections import defaultdict

def load(p):
    d = defaultdict(dict)
    for l in open(p):
        r = json.loads(l)
        if r["eprs"] is not None:
            d[(r["suite"], r["circuit"])][r["seed"]] = r
    return d

def gm(xs):
    xs = [max(x, 1e-9) for x in xs]
    return prod(xs) ** (1 / len(xs)) if xs else float("nan")

arms = [load(p) for p in sys.argv[1:]]
names = [p.split("/")[-1].replace(".jsonl", "") for p in sys.argv[1:]]
keys = sorted(set.intersection(*[set(a) for a in arms]))
hdr = "%-18s" % "circuit" + "".join("  %22s" % n[:22] for n in names)
print(hdr); print("%-18s" % "" + "".join("  %6s %7s %7s" % ("best", "mean", "t(s)") for _ in names))
cols = [[], [], []]
rows = []
for k in keys:
    seeds = sorted(set.intersection(*[set(a[k]) for a in arms]))
    line = "%-18s" % ("%s/%s" % k)
    row = []
    for a in arms:
        e = [a[k][s]["eprs"] for s in seeds]
        t = sum(a[k][s]["wall"] for s in seeds)
        row.append((min(e), sum(e) / len(e), t))
        line += "  %6d %7.1f %7.2f" % row[-1]
    rows.append(row); print(line)
print("-" * len(hdr))
base = [r[0] for r in rows]
for j, n in enumerate(names):
    b = gm([r[j][0] for r in rows]); m = gm([r[j][1] for r in rows]); t = sum(r[j][2] for r in rows)
    b0 = gm([x[0] for x in base]); m0 = gm([x[1] for x in base]); t0 = sum(x[2] for x in base)
    worse = sum(1 for r in rows if r[j][1] > r[0][1] * 1.02)
    print("%-24s gmean best %7.1f (%+5.1f%%)  gmean mean %7.1f (%+5.1f%%)  time %7.2fs (%.2fx)  worse>2%%: %d/%d" % (
        n[:24], b, 100 * (b / b0 - 1), m, 100 * (m / m0 - 1), t, t / t0, worse, len(rows)))
