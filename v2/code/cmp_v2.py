"""cmp_v2.py A.jsonl B.jsonl -- diff two bench_v2 runs.

Reports whether B's output is identical to A's (EPR, SWAP, iteration count and
final-layout digest of every pass) and the wall-time ratio.
"""
import json, sys
from math import prod

def load(p):
    d = {}
    for l in open(p):
        r = json.loads(l)
        d[(r["suite"], r["circuit"], r["seed"])] = r
    return d

a, b = load(sys.argv[1]), load(sys.argv[2])
keys = sorted(set(a) & set(b))
ndiff = 0
ta = tb = 0.0
ratios = []
for k in keys:
    pa = [(p["eprs"], p["ls"], p["it"], p["layout"], p["aborted"]) for p in a[k]["passes"]]
    pb = [(p["eprs"], p["ls"], p["it"], p["layout"], p["aborted"]) for p in b[k]["passes"]]
    if pa != pb:
        ndiff += 1
        print("DIFF", k, pa, pb)
    ta += a[k]["wall"]; tb += b[k]["wall"]
    if a[k]["wall"] > 0.05:
        ratios.append(a[k]["wall"] / max(b[k]["wall"], 1e-9))
print("%d runs compared, %d differ" % (len(keys), ndiff))
print("total wall  A=%.2fs  B=%.2fs  speedup %.2fx  (gmean per-run %.2fx)" % (
    ta, tb, ta / max(tb, 1e-9), prod(ratios) ** (1 / len(ratios)) if ratios else float("nan")))
