"""bench_v2.py -- A/B driver for the v2 router work.

Routes a suite with the paper's protocol (SabreLayout seeds 0-2, corners
removed; fwd -> bwd -> fwd; best of pass 1 / pass 3) using the router found in
`--code-dir`, and appends one JSON line per (circuit, seed) to `--out`.

The same script drives the frozen revision (`--code-dir ../../code`) and the
v2 tree (default), so two arms differ only in the router they import.  Layouts
are cached on disk (`_layout_cache/`) so every arm starts from byte-identical
initial layouts regardless of SabreLayout's own determinism.

Each line carries the per-pass EPR / SWAP / iteration counts and a digest of
each pass's final layout, which is what `cmp_v2.py` diffs for the
"bit-identical output" claim.

    python bench_v2.py --suite 64q --out runs/v2_64q.jsonl
    python bench_v2.py --suite 64q --code-dir ../../code --out runs/rev_64q.jsonl
    python bench_v2.py --suite 64q --router search --out runs/search_64q.jsonl
"""
import argparse, glob, hashlib, json, os, sys, time

_HERE = os.path.dirname(os.path.abspath(__file__))

SUITE_DEFS = {
    #  name: (dir, suffix, builder, kwargs)
    "25q":  ("qasm_25",  "_nativegates_ibm_qiskit_opt3_25.qasm",  "b", dict(r=2, s=2, m=4)),
    "36q":  ("qasm_36",  "_nativegates_ibm_qiskit_opt3_36.qasm",  "b", dict(r=2, s=2, m=4)),
    "64q":  ("qasm_64",  "_nativegates_ibm_qiskit_opt3_64.qasm",  "h", dict(r=2, s=3, m=4)),
    "100q": ("qasm_100", "_nativegates_ibm_qiskit_opt3_100.qasm", "h", dict(r=2, s=3, m=5)),
    "200q": ("qasm_200", "_nativegates_ibm_qiskit_opt3_200.qasm", "h", dict(r=3, s=4, m=5)),
    "360q": ("qasm_360", "_nativegates_ibm_qiskit_opt3_360.qasm", "h", dict(r=4, s=5, m=5)),
    "hhring": ("qasm_64", "_nativegates_ibm_qiskit_opt3_64.qasm", "x", dict(num_cores=4, core_graph="ring")),
    "hhstar": ("qasm_64", "_nativegates_ibm_qiskit_opt3_64.qasm", "x", dict(num_cores=4, core_graph="star")),
}
CANON_64 = {"ae", "ghz", "graphstate", "qft", "qnn", "random", "qpeexact",
            "qaoa", "multiplier"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True, choices=sorted(SUITE_DEFS))
    ap.add_argument("--code-dir", default=_HERE)
    ap.add_argument("--circuits", default="")
    ap.add_argument("--skip", default="")
    ap.add_argument("--router", default="dSE",
                    help="dSE | search (v2 tree only)")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", default="")
    ap.add_argument("--dir", default="",
                    help="route every *.qasm in this directory on the "
                         "suite's architecture instead of the suite's circuits")
    ap.add_argument("--label", default="",
                    help="suite name to record (default: --suite)")
    ap.add_argument("--max-cx", type=int, default=0)
    ap.add_argument("--search", default="",
                    help='JSON kwargs for dSABRE_Search, e.g. {"k":3,"window":100}')
    ap.add_argument("--opt", action="append", default=[],
                    help="HardwareConfig override key=value (repeatable)")
    args = ap.parse_args()

    code_dir = os.path.abspath(args.code_dir)
    sys.setrecursionlimit(100000)
    sys.path.insert(0, code_dir)

    from qiskit import QuantumCircuit
    from qiskit.converters import circuit_to_dag
    from qiskit.transpiler.passes import RemoveBarriers
    from qiskit.transpiler import PassManager
    from architecture import build_b_grid_architecture, build_h_grid_architecture
    from config import HardwareConfig
    from dsabre_ext import dSABRE_BFSExt
    from layout import sabre_locked_boundary_layout
    from circuit_paths import circuits_path

    sub, suffix, kind, kw = SUITE_DEFS[args.suite]
    if kind == "x":
        from architecture import build_heavy_hex_architecture
        arch = build_heavy_hex_architecture(**kw)
    else:
        arch = (build_b_grid_architecture if kind == "b" else build_h_grid_architecture)(**kw)
    overrides = {}
    for o in args.opt:
        k, v = o.split("=", 1)
        try:
            v = json.loads(v)
        except ValueError:
            pass
        overrides[k] = v
    hw = HardwareConfig(deadlock_limit=None, max_backup_attempts=None,
                        max_iterations=None, **overrides)
    if args.router == "dSE":
        router = dSABRE_BFSExt(arch, hw)
    elif args.router == "search":
        from search_router import dSABRE_Search
        router = dSABRE_Search(arch, hw, **json.loads(args.search or "{}"))
    else:
        raise SystemExit("unknown router " + args.router)

    label = args.label or args.suite
    if args.dir:
        suffix = ".qasm"
        files = sorted(glob.glob(os.path.join(args.dir, "*.qasm")))
    else:
        files = sorted(glob.glob(os.path.join(circuits_path(sub), "*" + suffix)))
    want = set(filter(None, args.circuits.split(",")))
    skip = set(filter(None, args.skip.split(",")))
    seeds = [int(s) for s in args.seeds.split(",")]

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    cache_dir = os.path.join(_HERE, "_layout_cache")
    os.makedirs(cache_dir, exist_ok=True)

    def digest(layout, qidx):
        s = ",".join("%d:%d" % (qidx[q], p) for q, p in
                     sorted(layout.items(), key=lambda kv: qidx[kv[0]]))
        return hashlib.md5(s.encode()).hexdigest()[:12]

    for qf in files:
        cname = os.path.basename(qf).replace(suffix, "")
        if sub == "qasm_64" and not args.dir and cname not in CANON_64:
            continue
        if want and cname not in want:
            continue
        if cname in skip:
            continue
        qc = QuantumCircuit.from_qasm_file(qf)
        qc = qc.remove_final_measurements(inplace=False)
        qc = PassManager([RemoveBarriers()]).run(qc)
        dag = circuit_to_dag(qc)
        rev_dag = circuit_to_dag(qc.reverse_ops())
        qidx = {q: i for i, q in enumerate(dag.qubits)}
        n_cx = sum(1 for _ in dag.two_qubit_ops())
        if args.max_cx and n_cx > args.max_cx:
            continue

        cpath = os.path.join(cache_dir, "%s_%s.json" % (label, cname))
        raw = json.load(open(cpath)) if os.path.exists(cpath) else []
        # Layout seeds come in the protocol's batches of three: seeds 0-2 are
        # the paper's, 3-5 (and so on) are extra draws for variance studies.
        while len(raw) <= max(seeds):
            ls = sabre_locked_boundary_layout(qc, dag, arch, seed=len(raw))
            if not ls:
                break
            raw.extend([l[q] for q in dag.qubits] for l in ls)
            json.dump(raw, open(cpath, "w"))
        layouts = [dict(zip(dag.qubits, r)) for r in raw]

        for sd in seeds:
            if sd >= len(layouts):
                continue
            layout = layouts[sd]
            passes = []
            t0 = time.perf_counter()
            m1, f1 = router.route(dag, layout)
            m2, f2 = router.route(rev_dag, f1)
            m3, f3 = router.route(dag, f2 if not m2["aborted"] else f1)
            wall = time.perf_counter() - t0
            for m, f in ((m1, f1), (m2, f2), (m3, f3)):
                passes.append(dict(eprs=m["eprs"], ls=m["ls"],
                                   aborted=m["aborted"],
                                   it=m.get("iterations"),
                                   backups=m.get("backup_activations"),
                                   safe_routes=m.get("safe_routes"),
                                   t=round(m["compile_time"], 4),
                                   layout=digest(f, qidx)))
            ok = [m for m in (m1, m3) if not m["aborted"]]
            best = min(ok, key=lambda m: m["eprs"]) if ok else None
            rec = dict(suite=label, circuit=cname, cx=n_cx, seed=sd,
                       router=args.router, tag=args.tag,
                       eprs=best["eprs"] if best else None,
                       ls=best["ls"] if best else None,
                       wall=round(wall, 3), passes=passes,
                       extra={k: best[k] for k in ("search_decisions",
                                                   "search_rollouts",
                                                   "search_changed")
                              if best and k in best})
            with open(args.out, "a") as fh:
                fh.write(json.dumps(rec) + "\n")
            print("%-5s %-12s cx=%-6d seed=%d  epr=%-6s ls=%-7s wall=%.2fs  [%s]" % (
                label, cname, n_cx, sd, rec["eprs"], rec["ls"], wall,
                "/".join(str(p["eprs"]) for p in passes)), flush=True)


if __name__ == "__main__":
    main()
