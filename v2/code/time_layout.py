"""time_layout.py -- wall time of layout generation (SabreLayout, 3 seeds).

Router-independent, so it is measured once and added to every arm's routing
time when the paper reports end-to-end compile time.  Writes
runs/layout_time.json: {"<suite>/<circuit>": seconds}.
"""
import glob, json, os, sys, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.setrecursionlimit(100000)
sys.path.insert(0, _HERE)
from qiskit import QuantumCircuit
from qiskit.converters import circuit_to_dag
from qiskit.transpiler.passes import RemoveBarriers
from qiskit.transpiler import PassManager
from architecture import (build_b_grid_architecture, build_h_grid_architecture,
                          build_heavy_hex_architecture)
from layout import sabre_locked_boundary_layout
from circuit_paths import circuits_path
from bench_v2 import SUITE_DEFS, CANON_64

out_path = os.path.join(_HERE, "runs", "layout_time.json")
out = json.load(open(out_path)) if os.path.exists(out_path) else {}
for suite in sys.argv[1:] or ["25q", "36q", "64q", "100q", "200q", "360q"]:
    sub, suffix, kind, kw = SUITE_DEFS[suite]
    arch = {"b": build_b_grid_architecture, "h": build_h_grid_architecture,
            "x": build_heavy_hex_architecture}[kind](**kw)
    for qf in sorted(glob.glob(os.path.join(circuits_path(sub), "*" + suffix))):
        c = os.path.basename(qf).replace(suffix, "")
        if sub == "qasm_64" and c not in CANON_64:
            continue
        if suite in ("100q", "200q", "360q") and c not in ("qft", "qpeexact"):
            continue
        qc = QuantumCircuit.from_qasm_file(qf).remove_final_measurements(inplace=False)
        qc = PassManager([RemoveBarriers()]).run(qc)
        dag = circuit_to_dag(qc)
        t0 = time.perf_counter()
        sabre_locked_boundary_layout(qc, dag, arch, seed=0)
        out["%s/%s" % (suite, c)] = round(time.perf_counter() - t0, 3)
        print(suite, c, out["%s/%s" % (suite, c)], flush=True)
        json.dump(out, open(out_path, "w"), indent=1)
