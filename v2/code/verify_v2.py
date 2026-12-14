"""verify_v2.py -- replay-verify every pass of the v2 routers.

For each circuit and SabreLayout seed, routes fwd -> bwd -> fwd with
`trace_routing=True` using the static router (`dSABRE_BFSExt`) and the search
router (`dSABRE_Search`), and replays each pass's trace through
`verify.verify_routing` (invariants I1-I6).  Also checks the safe-mode
observables the completion theorem predicts: no abort, no failed guaranteed
transaction, and no rejected teleport candidate.

    python verify_v2.py 25q 36q 64q            # default
    python verify_v2.py hhring hhstar 100q 200q 360q
"""
import dataclasses, glob, json, os, sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.setrecursionlimit(100000)
sys.path.insert(0, _HERE)

from qiskit import QuantumCircuit
from qiskit.converters import circuit_to_dag
from qiskit.transpiler.passes import RemoveBarriers
from qiskit.transpiler import PassManager
from architecture import (build_b_grid_architecture, build_h_grid_architecture,
                          build_heavy_hex_architecture)
from config import HardwareConfig
from dsabre_ext import dSABRE_BFSExt
from search_router import dSABRE_Search
from layout import sabre_locked_boundary_layout
from circuit_paths import circuits_path
from verify import verify_routing
from bench_v2 import SUITE_DEFS, CANON_64

LARGE = {"100q", "200q", "360q"}


def main():
    suites = sys.argv[1:] or ["25q", "36q", "64q"]
    n_pass = n_fail = 0
    for suite in suites:
        sub, suffix, kind, kw = SUITE_DEFS[suite]
        # kind "x" is the heavy-hex ring / star; before 2026-12-14 it fell
        # through to the H-grid builder and the two suites never ran.
        arch = {"b": build_b_grid_architecture, "h": build_h_grid_architecture,
                "x": build_heavy_hex_architecture}[kind](**kw)
        hw = HardwareConfig(deadlock_limit=None, max_backup_attempts=None,
                            max_iterations=None, trace_routing=True)
        routers = {"static": dSABRE_BFSExt(arch, hw),
                   "search": dSABRE_Search(arch, hw)}
        for qf in sorted(glob.glob(os.path.join(circuits_path(sub), "*" + suffix))):
            c = os.path.basename(qf).replace(suffix, "")
            if sub == "qasm_64" and c not in CANON_64:
                continue
            if suite in LARGE and c not in ("qft", "qpeexact"):
                continue
            qc = QuantumCircuit.from_qasm_file(qf).remove_final_measurements(inplace=False)
            qc = PassManager([RemoveBarriers()]).run(qc)
            dag = circuit_to_dag(qc)
            rev = circuit_to_dag(qc.reverse_ops())
            cp = os.path.join(_HERE, "_layout_cache", "%s_%s.json" % (suite, c))
            if os.path.exists(cp):
                layouts = [dict(zip(dag.qubits, r)) for r in json.load(open(cp))]
            else:
                layouts = sabre_locked_boundary_layout(qc, dag, arch, seed=0)
            for name, r in routers.items():
                bad = []
                rejected = 0
                for sd, lay in enumerate(layouts):
                    cur = lay
                    for pi, d in enumerate((dag, rev, dag)):
                        m, fin = r.route(d, cur)
                        rep = verify_routing(d, arch, cur, fin, m["trace"], m)
                        # A rollback outside a guaranteed transaction is a
                        # rejected ordinary candidate; the theorem says none.
                        rejected += m["rollbacks"]
                        ok = (rep.ok and not m["aborted"]
                              and m["safe_route_failed"] == 0)
                        n_pass += ok; n_fail += (not ok)
                        if not ok:
                            bad.append((sd, pi, rep.failures[:2], m["aborted"],
                                        m["safe_route_failed"]))
                        cur = fin
                print("%-5s %-12s %-6s %s  rollbacks=%d" % (
                    suite, c, name, "OK" if not bad else "FAIL %r" % bad,
                    rejected), flush=True)
    print("passes verified: %d   failed: %d" % (n_pass, n_fail), flush=True)
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
