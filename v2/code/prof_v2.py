"""cProfile one forward pass.  python prof_v2.py <suite> <circuit> [code_dir] [router]"""
import sys, os, cProfile, pstats, json
_HERE = os.path.dirname(os.path.abspath(__file__))
suite, cname = sys.argv[1], sys.argv[2]
code_dir = os.path.abspath(sys.argv[3]) if len(sys.argv) > 3 else _HERE
rname = sys.argv[4] if len(sys.argv) > 4 else "dSE"
sys.setrecursionlimit(100000)
sys.path.insert(0, code_dir)
from bench_v2 import SUITE_DEFS
from qiskit import QuantumCircuit
from qiskit.converters import circuit_to_dag
from qiskit.transpiler.passes import RemoveBarriers
from qiskit.transpiler import PassManager
from architecture import build_b_grid_architecture, build_h_grid_architecture
from config import HardwareConfig
from dsabre_ext import dSABRE_BFSExt
from layout import sabre_locked_boundary_layout
from circuit_paths import circuits_path
sub, suffix, kind, kw = SUITE_DEFS[suite]
arch = (build_b_grid_architecture if kind == "b" else build_h_grid_architecture)(**kw)
hw = HardwareConfig(deadlock_limit=None, max_backup_attempts=None, max_iterations=None)
qc = QuantumCircuit.from_qasm_file(os.path.join(circuits_path(sub), cname + suffix))
qc = PassManager([RemoveBarriers()]).run(qc.remove_final_measurements(inplace=False))
dag = circuit_to_dag(qc)
cp = os.path.join(_HERE, "_layout_cache", "%s_%s.json" % (suite, cname))
if os.path.exists(cp):
    layout = dict(zip(dag.qubits, json.load(open(cp))[0]))
else:
    layout = sabre_locked_boundary_layout(qc, dag, arch, seed=0)[0]
if rname == "search":
    from search_router import dSABRE_Search
    router = dSABRE_Search(arch, hw)
else:
    router = dSABRE_BFSExt(arch, hw)
pr = cProfile.Profile(); pr.enable()
m, _ = router.route(dag, layout)
pr.disable()
print("eprs", m["eprs"], "ls", m["ls"], "iters", m["iterations"], "t", round(m["compile_time"], 2), flush=True)
pstats.Stats(pr).sort_stats("tottime").print_stats(28)
