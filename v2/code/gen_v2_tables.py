"""gen_v2_tables.py -- every v2 number the paper quotes, from runs/final_*.jsonl.

Reads the three arms `run_final.sh` writes (frozen revision, v2 static, v2
search), `runs/layout_time.json`, the held-out pair
(`runs/held_{static,search}.jsonl`) and the stored TeleSABRE counts in
`results/`, and writes

    tables/v2_search.tex      per-suite static vs search (appendix)
    tables/v2_search64.tex    per-circuit, 64-qubit suite (appendix)
    tables/v2_timing.tex      compile-time table body (appendix)
    runs/v2_summary.json      the same numbers, machine-readable

and prints a plain-text summary.  Nothing is routed here.
"""
import json, os
from collections import defaultdict
from math import prod

_HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(_HERE, "runs")
TABLES = os.path.join(_HERE, "tables")
RESULTS = os.path.join(_HERE, "results")

SUITES = ["25q", "36q", "64q", "hhring", "hhstar", "100q", "200q", "360q"]
LABEL = {"25q": "25q, B-grid", "36q": "36q, B-grid", "64q": "64q, H-grid",
         "hhring": "64q, heavy-hex ring", "hhstar": "64q, heavy-hex star",
         "100q": "100q", "200q": "200q", "360q": "360q"}
TS_FILE = {"25q": "results_25q.json", "36q": "results_36q.json",
           "64q": "results_64q.json", "hhring": "results_heavyhex.json",
           "hhstar": "results_heavyhex_star.json", "100q": "results_100q.json",
           "200q": "results_200q.json", "360q": "results_360q.json"}
NAME = {"ae": "AE", "ghz": "GHZ", "graphstate": "Graphstate", "qft": "QFT",
        "qnn": "QNN", "random": "Random", "qpeexact": "QPEexact",
        "qaoa": "QAOA", "multiplier": "Multiplier", "bv": "BV", "dj": "DJ",
        "vqe_su2": "VQE-SU2", "wstate": "W-state"}
ORDER64 = ["ae", "ghz", "graphstate", "qft", "qnn", "random", "qpeexact",
           "qaoa", "multiplier"]


def gm(xs):
    xs = [x for x in xs if x is not None and x > 0]
    return prod(xs) ** (1.0 / len(xs)) if xs else float("nan")


def load(path):
    d = defaultdict(dict)
    if not os.path.exists(path):
        return d
    for line in open(path):
        r = json.loads(line)
        d[r["circuit"]][r["seed"]] = r
    return d


def ts_counts(suite):
    d = json.load(open(os.path.join(RESULTS, TS_FILE[suite])))
    recs = d.get("records") or d.get("results")
    return {r["circuit"]: (r["ts"]["eprs"] if r.get("ts") else None)
            for r in recs}


def stats(arm, c):
    e = [arm[c][s]["eprs"] for s in sorted(arm[c])]
    return min(e), sum(e) / len(e), sum(arm[c][s]["wall"] for s in arm[c])


def pct(a, b):
    return 100.0 * (a / b - 1.0)


def main():
    os.makedirs(TABLES, exist_ok=True)
    lay = json.load(open(os.path.join(RUNS, "layout_time.json"))) \
        if os.path.exists(os.path.join(RUNS, "layout_time.json")) else {}
    summary = {}
    rows_tex = []
    per = {}
    for s in SUITES:
        rev = load(os.path.join(RUNS, "final_rev_%s.jsonl" % s))
        v2 = load(os.path.join(RUNS, "final_v2_%s.jsonl" % s))
        se = load(os.path.join(RUNS, "final_search_%s.jsonl" % s))
        if not v2:
            continue
        circs = sorted(set(rev) & set(v2) & set(se))
        ts = ts_counts(s)
        ident = all(
            [(p["eprs"], p["ls"], p["it"], p["layout"]) for p in rev[c][k]["passes"]]
            == [(p["eprs"], p["ls"], p["it"], p["layout"]) for p in v2[c][k]["passes"]]
            for c in circs for k in rev[c])
        st = {c: stats(v2, c) for c in circs}
        ss = {c: stats(se, c) for c in circs}
        sr = {c: stats(rev, c) for c in circs}
        per[s] = dict(st=st, ss=ss, sr=sr, ts=ts, circs=circs)
        common = [c for c in circs if ts.get(c)]
        port = {c: min(st[c][0], ss[c][0]) for c in circs}
        t_rev = sum(sr[c][2] for c in circs)
        t_v2 = sum(st[c][2] for c in circs)
        t_se = sum(ss[c][2] for c in circs)
        summary[s] = dict(
            n=len(circs), identical=ident,
            gm_static_best=gm([st[c][0] for c in circs]),
            gm_search_best=gm([ss[c][0] for c in circs]),
            gm_port_best=gm([port[c] for c in circs]),
            d_best=pct(gm([ss[c][0] for c in circs]), gm([st[c][0] for c in circs])),
            d_mean=pct(gm([ss[c][1] for c in circs]), gm([st[c][1] for c in circs])),
            d_port=pct(gm([port[c] for c in circs]), gm([st[c][0] for c in circs])),
            tot_static=sum(st[c][0] for c in circs),
            tot_search=sum(ss[c][0] for c in circs),
            t_rev=t_rev, t_v2=t_v2, t_search=t_se,
            speedup=t_rev / t_v2, search_vs_v2=t_se / t_v2,
            search_vs_rev=t_se / t_rev,
            n_common=len(common),
            vs_ts_static=pct(gm([st[c][0] for c in common]), gm([ts[c] for c in common])) if common else None,
            vs_ts_search=pct(gm([ss[c][0] for c in common]), gm([ts[c] for c in common])) if common else None,
            vs_ts_port=pct(gm([port[c] for c in common]), gm([ts[c] for c in common])) if common else None,
            worse=[c for c in circs if ss[c][1] > st[c][1] * 1.02],
        )
        x = summary[s]
        rows_tex.append("%s & %d & %.1f & %.1f & $%+.1f$ & $%+.1f$ & %.2f & %.1f$\\times$ & %.2f$\\times$ \\\\" % (
            LABEL[s], x["n"], x["gm_static_best"], x["gm_search_best"],
            x["d_best"], x["d_mean"], x["t_v2"], x["speedup"], x["search_vs_v2"]))

    # held-out
    ha = load(os.path.join(RUNS, "held_static.jsonl"))
    hb = load(os.path.join(RUNS, "held_search.jsonl"))
    held = None
    if ha and hb:
        cs = [c for c in sorted(set(ha) & set(hb))]
        A = {c: stats(ha, c) for c in cs}
        B = {c: stats(hb, c) for c in cs}
        big = [c for c in cs if A[c][1] >= 15]
        held = dict(
            n=len(cs), n_big=len(big),
            gm_static_best=gm([A[c][0] for c in big]),
            gm_search_best=gm([B[c][0] for c in big]),
            d_best=pct(gm([B[c][0] for c in big]), gm([A[c][0] for c in big])),
            d_mean=pct(gm([B[c][1] for c in big]), gm([A[c][1] for c in big])),
            d_total=pct(sum(B[c][1] for c in big), sum(A[c][1] for c in big)),
            improved=sum(B[c][1] < A[c][1] * 0.98 for c in big),
            worse=sum(B[c][1] > A[c][1] * 1.02 for c in big),
            t_v2=sum(A[c][2] for c in cs), t_search=sum(B[c][2] for c in cs),
            search_vs_v2=sum(B[c][2] for c in cs) / sum(A[c][2] for c in cs))
        summary["held"] = held
        rows_tex.append("\\midrule")
        rows_tex.append("Held-out, 64q H-grid & %d & %.1f & %.1f & $%+.1f$ & $%+.1f$ & %.2f & --- & %.2f$\\times$ \\\\" % (
            held["n_big"], held["gm_static_best"], held["gm_search_best"],
            held["d_best"], held["d_mean"], held["t_v2"], held["search_vs_v2"]))

    open(os.path.join(TABLES, "v2_search.tex"), "w").write("\n".join(rows_tex) + "\n")

    # per-circuit 64q
    if "64q" in per:
        p = per["64q"]
        out = []
        for c in ORDER64:
            st, ss, ts = p["st"][c], p["ss"][c], p["ts"].get(c)
            out.append("%s & %s & %d & %.1f & %d & %.1f & $%+.1f$ \\\\" % (
                NAME[c], ts if ts else "---", st[0], st[1], ss[0], ss[1],
                pct(ss[1], st[1])))
        x = summary["64q"]
        out.append("\\cmidrule(lr){1-7}")
        out.append("\\textbf{Gmean} (9) & --- & %.1f & %.1f & %.1f & %.1f & $\\mathbf{%+.1f}$ \\\\" % (
            x["gm_static_best"], gm([p["st"][c][1] for c in ORDER64]),
            x["gm_search_best"], gm([p["ss"][c][1] for c in ORDER64]), x["d_mean"]))
        open(os.path.join(TABLES, "v2_search64.tex"), "w").write("\n".join(out) + "\n")

        # timing: end to end = layout generation + nine routes
        tl = []
        e2e = {}
        for c in ORDER64:
            L = lay.get("64q/%s" % c, 0.0)
            e2e[c] = (L + p["sr"][c][2], L + p["st"][c][2], L + p["ss"][c][2], L)
            tl.append("%-12s rev=%.2f v2=%.2f search=%.2f (layout %.2f)" % ((c,) + e2e[c]))
        common = [c for c in ORDER64 if p["ts"].get(c)]
        summary["timing64"] = dict(
            per={c: e2e[c] for c in ORDER64},
            gm8_rev=gm([e2e[c][0] for c in common]),
            gm8_v2=gm([e2e[c][1] for c in common]),
            gm8_search=gm([e2e[c][2] for c in common]))
        for s in ("100q", "200q", "360q"):
            if s in per:
                L = lay.get("%s/qft" % s, 0.0)
                q = per[s]
                summary["timing_qft_" + s] = (L + q["sr"]["qft"][2],
                                              L + q["st"]["qft"][2],
                                              L + q["ss"]["qft"][2], L)
        # TeleSABRE, re-timed in the same session by time_telesabre.py
        # (seed 0 on the 64q suite and at 100q/200q; three seeds at 360q).
        tsp = os.path.join(RUNS, "ts_time.json")
        tt = json.load(open(tsp))["results"] if os.path.exists(tsp) else {}
        ts64 = {c: tt["64q/" + c] for c in ORDER64 if "64q/" + c in tt}
        if ts64:
            summary["timing_ts"] = dict(
                per={c: ts64[c]["seed0_s"] for c in ts64},
                eprs={c: ts64[c]["eprs"] for c in ts64},
                all_match_published=all(r["matches_published"] for r in tt.values()),
                gm8=gm([ts64[c]["seed0_s"] for c in common if c in ts64]),
                qft100=tt.get("100q/qft", {}).get("seed0_s"),
                qft200=tt.get("200q/qft", {}).get("seed0_s"),
                qft360_total=tt.get("360q/qft", {}).get("total_s"),
                qft360_ok=tt.get("360q/qft", {}).get("eprs"))
        body = []
        for c in ORDER64:
            tsc = ("%.2f" % ts64[c]["seed0_s"]) if c in ts64 and ts64[c]["eprs"] else "---"
            body.append("%s & %s & %.2f & %.2f \\\\" % (NAME[c], tsc, e2e[c][1], e2e[c][2]))
        open(os.path.join(TABLES, "v2_timing.tex"), "w").write("\n".join(body) + "\n")
        print("\n".join(tl))

    # Recovery transactions on the reported (selected) routes, and the local
    # SWAP count of those routes.  Selection follows bench_v2: per seed the
    # better of pass 1 and pass 3 (pass 1 on a tie), then the best seed (the
    # lowest seed on a tie).
    def selected(arm, c):
        rec = min((arm[c][s] for s in sorted(arm[c])), key=lambda r: r["eprs"])
        ps = rec["passes"]
        return ps[0] if ps[0]["eprs"] == rec["eprs"] else ps[2]
    for s in SUITES:
        if s not in per:
            continue
        v2 = load(os.path.join(RUNS, "final_v2_%s.jsonl" % s))
        se = load(os.path.join(RUNS, "final_search_%s.jsonl" % s))
        cs = per[s]["circs"]
        summary[s]["recovery_static"] = sum(selected(v2, c)["backups"] or 0 for c in cs)
        summary[s]["recovery_search"] = sum(selected(se, c)["backups"] or 0 for c in cs)
        summary[s]["ls_change_best"] = pct(gm([selected(se, c)["ls"] for c in cs]),
                                           gm([selected(v2, c)["ls"] for c in cs]))

    # Compile-time exponents: OLS of log(per-seed routing time) on log(CX),
    # one point per (circuit, seed), default router.  Layout generation is
    # excluded: one SabreLayout call yields all three seeds' layouts.
    from math import log

    def fit(points):
        xs = [log(x) for x, _ in points]
        ys = [log(y) for _, y in points]
        n = len(xs)
        mx, my = sum(xs) / n, sum(ys) / n
        b = (sum((x - mx) * (y - my) for x, y in zip(xs, ys))
             / sum((x - mx) ** 2 for x in xs))
        a = my - b * mx
        ss = sum((y - a - b * x) ** 2 for x, y in zip(xs, ys))
        st = sum((y - my) ** 2 for y in ys)
        return dict(exponent=b, r2=1 - ss / st, n=n)

    def seed_points(suites):
        pts = []
        for s in suites:
            for c, seeds in load(os.path.join(RUNS, "final_v2_%s.jsonl" % s)).items():
                pts += [(r["cx"], r["wall"]) for r in seeds.values()]
        return pts
    summary["fits"] = {s: fit(seed_points([s])) for s in ("25q", "36q", "64q")}
    summary["fits"]["scalability"] = fit(seed_points(["100q", "200q", "360q"]))

    json.dump(summary, open(os.path.join(RUNS, "v2_summary.json"), "w"), indent=1,
              default=lambda o: list(o))
    for s, x in summary.items():
        if isinstance(x, dict):
            x = {k: (round(v, 2) if isinstance(v, float) else v)
                 for k, v in x.items() if k != "per"}
        else:
            x = [round(v, 2) for v in x]
        print(s, json.dumps(x))


if __name__ == "__main__":
    main()
