"""check_dag.py -- cross-check the maintained DAG tables against Qiskit.

Sets DSABRE_CHECK_DAG, under which every front layer the router computes is
compared, in order, with `front_layer()` of a live Qiskit DAG kept in step
with the retirements, and every successor list the router reads with
`successors()` of that DAG (see `_FastDAG`).  Any difference raises.

Coverage: the 25-qubit suite and the four 64-qubit circuits whose routes hit
deadlock rollbacks under the default router (AE, QFT, QPEexact, Random), with
both extended-set constructions -- BFS (`dSABRE_BFSExt`, the default) and
topological (`General_dSABRE_Router`) -- over the paper's protocol (three
cached SabreLayout seeds, fwd -> bwd -> fwd).  Writes the counts to stdout;
`run_retime.sh`-style use: `python3 check_dag.py > runs/check_dag.log`.
"""
import json, os, sys
os.environ["DSABRE_CHECK_DAG"] = "1"
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.setrecursionlimit(100000)
sys.path.insert(0, _HERE)

from qiskit import QuantumCircuit
from qiskit.converters import circuit_to_dag
from qiskit.transpiler.passes import RemoveBarriers
from qiskit.transpiler import PassManager
from architecture import build_b_grid_architecture, build_h_grid_architecture
from config import HardwareConfig
from router import General_dSABRE_Router, _FastDAG
from dsabre_ext import dSABRE_BFSExt
from circuit_paths import circuits_path
from bench_v2 import SUITE_DEFS

JOBS = [("25q", c) for c in ("ae", "ghz", "graphstate", "qft", "qnn", "random")]
JOBS += [("64q", c) for c in ("ae", "qft", "qpeexact", "random")]


def main():
    hw = HardwareConfig(deadlock_limit=None, max_backup_attempts=None,
                        max_iterations=None)
    total_rb = 0
    for suite, c in JOBS:
        sub, suffix, kind, kw = SUITE_DEFS[suite]
        arch = (build_b_grid_architecture if kind == "b"
                else build_h_grid_architecture)(**kw)
        qc = QuantumCircuit.from_qasm_file(
            os.path.join(circuits_path(sub), c + suffix)).remove_final_measurements(inplace=False)
        qc = PassManager([RemoveBarriers()]).run(qc)
        dag, rev = circuit_to_dag(qc), circuit_to_dag(qc.reverse_ops())
        raw = json.load(open(os.path.join(_HERE, "_layout_cache", "%s_%s.json" % (suite, c))))
        layouts = [dict(zip(dag.qubits, r)) for r in raw[:3]]
        for name, cls in (("BFS", dSABRE_BFSExt), ("topological", General_dSABRE_Router)):
            r = cls(arch, hw)
            n0, rb = _FastDAG.n_checked, 0
            for lay in layouts:
                cur = lay
                for d in (dag, rev, dag):
                    m, cur = r.route(d, cur)
                    rb += m["backup_activations"]
            total_rb += rb
            print("%-4s %-11s %-12s front-layer checks=%-7d rollbacks=%d" % (
                suite, c, name, _FastDAG.n_checked - n0, rb), flush=True)
    print("TOTAL front-layer checks=%d, deadlock rollbacks=%d, differences=0"
          % (_FastDAG.n_checked, total_rb), flush=True)


if __name__ == "__main__":
    main()
