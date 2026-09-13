"""Regression tests for `verify.py`, the trace replayer.

`verify_routing` had two faults, and nothing called it, so neither showed.

1. It retired a front-layer 2-qubit gate whenever its operands were adjacent
   in `arch.Gr`.  `Gr` is the whole-chip graph and contains the inter-core
   links, so a trace that executed a gate on the two ends of a link as a
   local CX -- no teleport, no EPR pair -- verified OK.  That is exactly what
   `_safe_drain` emitted until 2026-09-13.
2. It had no branch for the GATE records router.py emits, so every current
   trace failed as an "unknown trace event".

It now executes a 2-qubit gate only at its own GATE record, and only on
operands adjacent inside the core the record names.  Run directly or under
pytest.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

from qiskit import QuantumCircuit
from qiskit.converters import circuit_to_dag

from architecture import build_h_grid_architecture
from config import HardwareConfig
from dsabre_ext import dSABRE_BFSExt
from verify import verify_routing


def _route_link_pairs(rounds=3):
    """Route a qubit on each end of every inter-core link, CX'd across it.

    Round r pairs the qubits from offset r % 2, so the first layer straddles
    every link of the chip in the initial layout and the router has to
    teleport for each of those gates.
    """
    arch = build_h_grid_architecture(2, 3, 4)
    links = arch.inter_core_links
    qc = QuantumCircuit(2 * len(links))
    for r in range(rounds):
        for q in range(qc.num_qubits):
            qc.h(q)
        for q in range(r % 2, qc.num_qubits - 1, 2):
            qc.cx(q, q + 1)
    layout = {}
    for i, (u, v) in enumerate(links):
        layout[qc.qubits[2 * i]] = u
        layout[qc.qubits[2 * i + 1]] = v
    dag = circuit_to_dag(qc)
    metrics, final = dSABRE_BFSExt(arch, HardwareConfig(trace_routing=True)).route(
        dag, layout)
    assert not metrics["aborted"] and not metrics["failure_log"], \
        metrics["failure_log"]
    return arch, qc, dag, layout, final, metrics


def test_router_trace_verifies():
    _router_trace_verifies()


def _router_trace_verifies():
    arch, qc, dag, layout, final, metrics = _route_link_pairs()
    report = verify_routing(dag, arch, layout, final, metrics["trace"], metrics)
    assert report.ok, report.failures[:3]
    return report


def test_gate_across_a_link_is_rejected():
    _gate_across_a_link_is_rejected()


def _gate_across_a_link_is_rejected():
    arch, qc, dag, layout, final, metrics = _route_link_pairs()
    trace = metrics["trace"]
    links = arch.inter_core_links
    # Execute every first-layer CX where the initial layout left it, on the
    # two ends of a link: its GATE record (the first on its pair) moves to the
    # front, labelled with the first operand's core as `_safe_drain`'s was.
    # Nothing else changes, so each moved record is the only violation.
    moved, early = set(), []
    for i, (u, v) in enumerate(links):
        a, b = qc.qubits[2 * i], qc.qubits[2 * i + 1]
        assert arch.Gr.has_edge(u, v) and arch.core_of(u) != arch.core_of(v)
        moved.add(next(k for k, e in enumerate(trace)
                       if e[0] == "GATE" and e[1:3] == (a, b)))
        early.append(("GATE", a, b, arch.core_of(u)))
    bad = early + [e for k, e in enumerate(trace) if k not in moved]

    report = verify_routing(dag, arch, layout, final, bad, metrics)
    assert not report.ok
    assert len(report.failures) == len(links), report.failures
    assert all("inter-core link" in f for f in report.failures), report.failures
    return report


def test_replay_executes_only_recorded_gates():
    """A trace without GATE records, the old format, executes nothing."""
    arch, qc, dag, layout, final, metrics = _route_link_pairs()
    bare = [e for e in metrics["trace"] if e[0] != "GATE"]
    report = verify_routing(dag, arch, layout, final, bare)
    assert not report.ok
    assert any("never executed" in f for f in report.failures), report.failures


if __name__ == "__main__":
    r = _router_trace_verifies()
    print(f"router trace verifies: 2q={r.n_gates_2q} swaps={r.n_swaps} "
          f"teles={r.n_teles}")
    r = _gate_across_a_link_is_rejected()
    print(f"link-crossing GATE records rejected: {len(r.failures)}, e.g. "
          f"{r.failures[0]}")
    test_replay_executes_only_recorded_gates()
    print("PASS")
