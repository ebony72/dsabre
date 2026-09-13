"""Regression tests for `_safe_drain`, safe mode's escape hatch.

`_safe_drain` is the least-exercised path in the router by construction:
nothing reaches it until an instance is budget-starved enough that ordinary
routing and deadlock recovery have both run out, so no benchmark suite covered
it.  Two bugs have been found in it.

1. `random_100` (36 109 CX at 67% fill) was the first instance that did, and
   it exposed a bug that turned into an `ITERATION_LIMIT` abort -- in safe
   mode, where aborts are supposed to be impossible.  The drain stopped as
   soon as `_front_2q` came back empty.  Retiring the front layer's 1-qubit
   gates can expose MORE 1-qubit gates, so the front is briefly free of
   2-qubit gates while the DAG is far from empty; the drain reported failure
   on a circuit it had merely not finished draining.
   `test_safe_drain_retires_everything` stacks three 1-qubit layers between
   each 2-qubit layer so that state is hit repeatedly.

2. The drain's readiness test was `arch.Gr.has_edge(p1, p2)` alone.  `Gr` is
   the whole-chip graph and contains the inter-core links, so a front gate
   whose operands sat on the two ends of a link was retired as a local CX: no
   teleport, no EPR pair, a program no chip can execute, and a GATE trace
   record with its operands in two cores.  The main loop has always required
   `core_of(p1) == core_of(p2)` as well.  It surfaced on dqcbench's 80-qubit
   `random` routed with `max_iterations=20000`, which reaches the drain
   through the ITERATION_LIMIT path.  `test_safe_drain_never_executes_across_a_link`
   hands the drain a front layer sitting on every link of the chip;
   `test_safe_drain_replays_after_ordinary_routing` hands it a route that
   parked teleported qubits on both ends of a link by itself.

Run directly or under pytest.
"""
import copy
import os
import random
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

from qiskit import QuantumCircuit
from qiskit.converters import circuit_to_dag
from qiskit.dagcircuit import DAGOpNode

from architecture import build_h_grid_architecture
from config import HardwareConfig
from dsabre_ext import dSABRE_BFSExt
from router import _RetiringDAG


def replay_trace(dag, arch, initial_layout, final_layout, metrics):
    """Replay a route's trace against its input DAG, strictly.

    Every 2q gate must be retired by its own GATE record, at a moment when it
    is in the front layer and its operands are coupled inside the core the
    record names.  Every SWAP must be a coupling of its core, and every TELE
    must leave from the link's source port, or a free neighbour of it, onto a
    free destination port.  Untraced 1q gates retire as soon as they reach the
    front.  These are the trace rules `verify.verify_routing` checks; this
    replay also returns the link-crossing GATE records on their own, which
    is what the tests below assert on.

    Returns (cross_core, failures): the GATE records whose operands were not
    in one core, and every other violation.
    """
    l2p = dict(initial_layout)
    p2l = {p: None for p in arch.Gr.nodes}
    for q, p in l2p.items():
        p2l[p] = q
    nodes = {n._node_id: n for n in dag.op_nodes()}
    indeg = {nid: sum(isinstance(p, DAGOpNode) for p in dag.predecessors(n))
             for nid, n in nodes.items()}
    front_2q, front_1q, done = {}, [], set()

    def admit(nid):
        if len(nodes[nid].qargs) == 2:
            front_2q[tuple(nodes[nid].qargs)] = nid
        else:
            front_1q.append(nid)

    def retire(nid):
        done.add(nid)
        for succ in dag.successors(nodes[nid]):
            if isinstance(succ, DAGOpNode):
                indeg[succ._node_id] -= 1
                if indeg[succ._node_id] == 0:
                    admit(succ._node_id)

    for nid, d in indeg.items():
        if d == 0:
            admit(nid)

    cross_core, fails = [], []
    n_swap = n_tele = 0
    for k, rec in enumerate(metrics["trace"]):
        while front_1q:
            retire(front_1q.pop())
        if rec[0] == "SWAP":
            _, a, b, c = rec
            if not (arch.core_of(a) == arch.core_of(b) == c
                    and arch.intra[c].has_edge(a, b)):
                fails.append(f"[{k}] SWAP {a}-{b} is not a coupling of core {c}")
            qa, qb = p2l[a], p2l[b]
            p2l[a], p2l[b] = qb, qa
            if qa is not None:
                l2p[qa] = b
            if qb is not None:
                l2p[qb] = a
            n_swap += 1
        elif rec[0] == "TELE":
            _, q, p_src, p_dst, cs, cd = rec
            p = l2p[q]
            ports = [u for u, v in arch.inter_links_between(cs, cd) if v == p_dst]
            if (p != p_src or arch.core_of(p) != cs or p2l[p_dst] is not None
                    or not any(p == u or (p2l[u] is None
                                          and arch.intra[cs].has_edge(p, u))
                               for u in ports)):
                fails.append(f"[{k}] TELE of {q} from {p} to {p_dst} "
                             f"(core {cs} -> {cd}) is not a legal teleport")
            p2l[p] = None
            p2l[p_dst] = q
            l2p[q] = p_dst
            n_tele += 1
        elif rec[0] == "GATE":
            _, q1, q2, c = rec
            p1, p2 = l2p[q1], l2p[q2]
            if not arch.core_of(p1) == arch.core_of(p2) == c:
                cross_core.append(
                    f"[{k}] GATE on {p1} (core {arch.core_of(p1)}) and {p2} "
                    f"(core {arch.core_of(p2)}), recorded as core {c}")
            elif not arch.intra[c].has_edge(p1, p2):
                fails.append(f"[{k}] GATE on {p1}-{p2}: not coupled in core {c}")
            nid = front_2q.pop((q1, q2), None)
            if nid is None:
                fails.append(f"[{k}] GATE on {p1}-{p2} is not in the front layer")
            else:
                retire(nid)
        else:
            fails.append(f"[{k}] unknown trace record {rec!r}")
    while front_1q:
        retire(front_1q.pop())

    if len(done) != len(nodes):
        fails.append(f"{len(nodes) - len(done)} of {len(nodes)} gates never executed")
    if l2p != dict(final_layout):
        fails.append("replayed final layout differs from the router's")
    if not n_tele == metrics["teles"] == metrics["eprs"]:
        fails.append(f"{n_tele} TELE records, but teles={metrics['teles']} "
                     f"eprs={metrics['eprs']}")
    if n_swap != metrics["ls"]:
        fails.append(f"{n_swap} SWAP records, but ls={metrics['ls']}")
    return cross_core, fails


def _route_into_drain(arch, qc, layout, max_iterations):
    """Route with a budget below `iterations_bound`, so the drain finishes it,
    and check the trace: every gate in one core, and the whole route replays."""
    dag = circuit_to_dag(qc)
    router = dSABRE_BFSExt(arch, HardwareConfig(
        trace_routing=True, deadlock_limit=100, max_backup_attempts=100,
        max_iterations=max_iterations))
    metrics, final = router.route(dag, layout)
    assert [e[0] for e in metrics["failure_log"]] == \
        ["ITERATION_LIMIT_SAFE_DRAIN"], metrics["failure_log"]
    assert not metrics["aborted"]

    cross_core, fails = replay_trace(dag, arch, layout, final, metrics)
    assert not cross_core, \
        f"{len(cross_core)} gates executed across cores: {cross_core[:3]}"
    assert not fails, f"route does not replay: {fails[:3]}"
    return metrics


def _alternating_circuit(n=12, blocks=6, singles=3):
    qc = QuantumCircuit(n)
    for _ in range(blocks):
        for _ in range(singles):
            for q in range(n):
                qc.h(q)
        for q in range(0, n - 1, 2):
            qc.cx(q, q + 1)
        for q in range(1, n - 1, 2):
            qc.cx(q, q + 1)
    return qc


def test_safe_drain_retires_everything():
    arch = build_h_grid_architecture(2, 3, 4)
    K, kap = arch.num_cores, len(arch.core_qubits(0))
    qc = _alternating_circuit()
    dag = circuit_to_dag(qc)

    # Two qubits per core, so most 2q gates are remote and the drain has to
    # use the guaranteed transaction rather than plain intra-core routing.
    phys = [arch.core_qubits(c)[i] for i in range(2) for c in range(K)]
    l2p = {q: p for q, p in zip(qc.qubits, phys)}
    p2l = {p: None for p in arch.Gr.nodes}
    for lq, p in l2p.items():
        p2l[p] = lq

    router = dSABRE_BFSExt(arch, HardwareConfig(
        safe_mode=True, tier1_floor=2, deadlock_limit=100,
        max_iterations=20000))
    real = copy.deepcopy(dag)
    router._init_dag_state(real)
    router._n_snapshots = router._n_rollbacks = router._n_wdag_rebuilds = 0
    router._t_snapshot = router._t_rollback = router._t_wdag_rebuild = 0.0
    wdag = _RetiringDAG(real, router)
    metrics = {"ls": 0, "teles": 0, "catcomms": 0, "eprs": 0, "cost": 0,
               "1q_gates": 0, "aborted": False, "backup_activations": 0,
               "force_make_room": 0, "relay_hops": 0, "safe_routes": 0,
               "safe_route_failed": 0, "trace": None}

    assert router._safe_drain(wdag, l2p, p2l, metrics), \
        "_safe_drain reported failure on a drainable circuit"
    assert router._remaining == 0, \
        f"{router._remaining} operations left after the drain"
    assert metrics["safe_route_failed"] == 0, \
        "a guaranteed transaction failed"

    occ = {c: 0 for c in range(K)}
    for p, lq in p2l.items():
        if lq is not None:
            occ[arch.core_of(p)] += 1
    free = [kap - occ[c] for c in range(K)]
    assert min(free) >= 2, f"capacity invariant broken on exit: {free}"
    return metrics, free


def _link_pair_circuit(arch, rounds=4):
    """A qubit on each end of every inter-core link, CX'd across it.

    The first 2q layer is exactly what the drain used to retire for free:
    every gate is an edge of `arch.Gr` and straddles two cores.  Later rounds
    shift the pairing by one, so each gate joins qubits that started on
    different links, and qubits the drain teleports land on ports beside
    further remote gates.
    """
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
    return qc, layout


def test_safe_drain_never_executes_across_a_link():
    _drain_link_pairs()


def _drain_link_pairs():
    arch = build_h_grid_architecture(2, 3, 4)
    qc, layout = _link_pair_circuit(arch)
    for i in range(len(arch.inter_core_links)):
        p1, p2 = layout[qc.qubits[2 * i]], layout[qc.qubits[2 * i + 1]]
        assert arch.Gr.has_edge(p1, p2) and arch.core_of(p1) != arch.core_of(p2)

    # max_iterations=0: route() hands the whole circuit to the drain before a
    # single ordinary iteration, so the drain meets that first layer as-is.
    metrics = _route_into_drain(arch, qc, layout, max_iterations=0)
    # Each first-layer gate straddles a link, and a teleport moves one qubit
    # of one gate, so no legal route pays fewer EPR pairs than there are links.
    assert metrics["eprs"] >= len(arch.inter_core_links), metrics["eprs"]
    return metrics


def test_safe_drain_replays_after_ordinary_routing():
    _drain_after_ordinary_routing()


def _drain_after_ordinary_routing():
    """The drain taking over a route that is 60 iterations in.

    Ordinary teleports leave qubits parked on comm ports, which is how the
    bug arose on the 80-qubit `random`.  Before the fix this route executed a
    CX across the core 3 <-> core 4 link (ports 59 and 72) and reported 805
    EPR pairs for a program no chip can run; the legal route costs 833.  Which
    routes reach that state depends on the heuristics, so this complements the
    link-pair test rather than replacing it.
    """
    arch = build_h_grid_architecture(2, 3, 4)
    rng = random.Random(3)
    qc = QuantumCircuit(64)
    for _ in range(600):
        qc.cx(*rng.sample(range(qc.num_qubits), 2))
    # Round-robin over the cores, so every core has room and most gates are
    # remote.
    kap = len(arch.core_qubits(0))
    phys = [arch.core_qubits(c)[j] for j in range(kap)
            for c in range(arch.num_cores)]
    layout = {q: p for q, p in zip(qc.qubits, phys)}
    return _route_into_drain(arch, qc, layout, max_iterations=60)


if __name__ == "__main__":
    m, free = test_safe_drain_retires_everything()
    print(f"drained to empty: eprs={m['eprs']} 1q={m['1q_gates']} "
          f"safe_routes={m['safe_routes']} failed={m['safe_route_failed']} "
          f"force_make_room={m['force_make_room']} exit_free={free}")
    m = _drain_link_pairs()
    print(f"link-straddling front layer: eprs={m['eprs']} ls={m['ls']} "
          f"safe_routes={m['safe_routes']} failure_log={m['failure_log']}")
    m = _drain_after_ordinary_routing()
    print(f"drain after 60 ordinary iterations: eprs={m['eprs']} ls={m['ls']} "
          f"safe_routes={m['safe_routes']}")
    print("PASS")
