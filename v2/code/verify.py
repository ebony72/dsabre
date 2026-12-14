"""
Structural / invariant-based equivalence checker for dSABRE output.

A dSABRE run with `HardwareConfig.trace_routing=True` records every physical
operation it commits, in order, in `metrics["trace"]`:

    ("SWAP", a, b, core)                  swap slots a and b, an edge of core
    ("TELE", virt, p_src, p_dst, cs, cd)  teleport virt from p_src in core cs
                                          onto the link endpoint p_dst in cd
    ("GATE", q1, q2, core)                execute the front-layer 2q gate on
                                          (q1, q2) as a local gate in core

1q gates are not recorded: they need no coupling, so the replay retires each
one as soon as it reaches the front layer.  Together with the input DAG and
the initial layout, the trace therefore fully determines the output circuit on
physical qubits.  This module replays it against the DAG and verifies six
invariants whose conjunction implies that the output implements the same
unitary as the input, up to the final qubit permutation:

  (I1) Gate preservation: every 2q gate in the input is executed exactly
       once, in an order consistent with the DAG's partial order.  No gate
       is dropped, duplicated, or invented.  1q gates are also accounted for.
  (I2) Connectivity legality: each executed 2q gate acts on two physical
       qubits of the core its GATE record names, adjacent in that core's
       coupling graph `arch.intra[core]`.  Adjacency in `arch.Gr` is not
       enough: `Gr` also holds the inter-core links, and a gate on the two
       ends of a link is a remote gate, executable only after a teleport.
       Every SWAP is along an intra-core edge of the declared core.  Every
       TELE endpoint pair is an inter-core link of the declared core pair.
  (I3) Permutation tracking: the logical-to-physical map v2p is updated
       atomically and consistently with each SWAP / TELE, and a TELE moves
       the qubit that sits on its recorded source slot.  The final v2p
       matches the layout returned by the router.
  (I4) Execution points: a 2q gate executes only at its own GATE record, and
       only if it is in the front layer there.  The replay never executes a
       gate on its own initiative, so what is verified is the gate schedule
       the router emitted, not merely the existence of some legal one.
  (I5) Teleport port legality: at each TELE, the source-side comm port of
       the link must be free (or hold the moving qubit itself) and the
       moving qubit must sit at or adjacent to that port; the destination
       port must be free.  Both ports carry EPR halves during the protocol,
       so an occupied port makes the teleport physically unexecutable.
  (I6) Counter consistency, when `metrics` is given: the route did not
       abort, `ls` counts the SWAP records, `teles` and `eprs` the TELE
       records, and `1q_gates` the 1q gates retired.

Telegate traces (TGATE records, `telegate_router.py`) are out of scope here;
`investigations/verify_telegate.py` replays those.

Usage
-----
    cfg = HardwareConfig(..., trace_routing=True)
    router = dSABRE_BFSExt(arch, cfg)
    metrics, final_layout = router.route(dag, initial_layout)
    report = verify_routing(dag, arch, initial_layout, final_layout,
                            metrics["trace"], metrics)
    assert report.ok, report.failures
"""

from dataclasses import dataclass, field
from typing import Dict, List, Any

from qiskit.dagcircuit import DAGOpNode


@dataclass
class VerifyReport:
    ok: bool
    n_gates_1q: int = 0
    n_gates_2q: int = 0
    n_swaps: int = 0
    n_teles: int = 0
    failures: List[str] = field(default_factory=list)

    def __bool__(self):
        return self.ok


def verify_routing(dag, arch, initial_layout, final_layout, trace,
                   metrics=None) -> VerifyReport:
    """Verify a routed dSABRE output against its input DAG.

    Parameters
    ----------
    dag : DAGCircuit
        The input DAG passed to `router.route`.
    arch : DistributedArchitecture
    initial_layout : dict {virtual_qubit -> physical_qubit}
        Same layout passed to `router.route`.
    final_layout : dict {virtual_qubit -> physical_qubit}
        Returned by `router.route`.
    trace : list of tuples
        `metrics["trace"]`: SWAP, TELE and GATE records (module docstring).
    metrics : dict, optional
        The metrics dict returned by `router.route`; enables (I6).

    A failure does not stop the replay.  An offending record is still applied
    wherever that is possible, so one bad record is reported once rather than
    as a cascade of downstream mismatches.
    """
    if trace is None:
        return VerifyReport(ok=False, failures=[
            "no trace: route with HardwareConfig(trace_routing=True)"])
    fails: List[str] = []
    core_of = arch.qubit_to_core

    def q(v):
        """A logical qubit's name for failure messages."""
        try:
            return f"q{dag.find_bit(v).index}"
        except Exception:
            return repr(v)

    # ── State: virtual → physical (v2p) and inverse (p2v). ────────────────────
    v2p: Dict[Any, int] = dict(initial_layout)
    p2v: Dict[int, Any] = {p: None for p in arch.Gr.nodes}
    for v, p in v2p.items():
        if p not in p2v:
            fails.append(f"initial_layout: {q(v)} placed on {p}, not a physical qubit")
        elif p2v[p] is not None:
            fails.append(f"initial_layout: physical {p} occupied by two logicals")
        else:
            p2v[p] = v
    if fails:
        return VerifyReport(ok=False, failures=fails)

    # ── Index input DAG. ──────────────────────────────────────────────────────
    # A gate reaches the front layer when its last op predecessor retires.
    # Qiskit returns fresh DAGOpNode wrappers on each iteration, so identity
    # is by `_node_id` (the persistent rustworkx node id) — same convention as
    # router.py.
    nodes = {n._node_id: n for n in dag.topological_op_nodes()}
    expected_1q = sum(1 for n in nodes.values() if len(n.qargs) < 2)
    expected_2q = sum(1 for n in nodes.values() if len(n.qargs) == 2)
    indeg = {nid: sum(1 for p in dag.predecessors(n) if isinstance(p, DAGOpNode))
             for nid, n in nodes.items()}

    # Front-layer gates are qubit-disjoint, so each wire holds at most one.
    front_2q: Dict[Any, int] = {}   # logical qubit -> its front-layer 2q gate
    retired = set()

    def admit(nid, ready):
        """`nid` has just reached the front layer."""
        qargs = nodes[nid].qargs
        if len(qargs) < 2:
            ready.append(nid)          # untraced: retires on arrival
        elif len(qargs) == 2:
            front_2q[qargs[0]] = front_2q[qargs[1]] = nid
        # A gate on 3+ qubits can never execute; (I1) reports it below.

    def retire(ready):
        """Retire `ready`, and every 1q gate that reaches the front behind it."""
        while ready:
            nid = ready.pop()
            retired.add(nid)
            for succ in dag.successors(nodes[nid]):
                if isinstance(succ, DAGOpNode):
                    indeg[succ._node_id] -= 1
                    if indeg[succ._node_id] == 0:
                        admit(succ._node_id, ready)

    def front_desc(v):
        nid = front_2q.get(v)
        return "none" if nid is None else ",".join(q(x) for x in nodes[nid].qargs)

    ready: List[int] = []
    for nid, d in indeg.items():
        if d == 0:
            admit(nid, ready)
    retire(ready)

    n_swaps = 0
    n_teles = 0

    # ── Replay trace. ─────────────────────────────────────────────────────────
    for step_i, ev in enumerate(trace):
        kind = ev[0] if ev else None
        if kind == "SWAP" and len(ev) == 4:
            _, a, b, core_id = ev
            n_swaps += 1
            # (I2) intra-core edge of the declared core.
            g = arch.intra.get(core_id)
            if g is None or not g.has_edge(a, b):
                fails.append(f"[{step_i}] SWAP {a}<->{b}: not an intra-core edge in core {core_id}")
            if a not in p2v or b not in p2v:
                continue
            # (I3) atomic permutation update.
            va, vb = p2v[a], p2v[b]
            p2v[a], p2v[b] = vb, va
            if va is not None:
                v2p[va] = b
            if vb is not None:
                v2p[vb] = a

        elif kind == "TELE" and len(ev) == 6:
            _, virt, p_src, p_comm_dst, src_core, next_core = ev
            n_teles += 1
            p_now = v2p.get(virt)
            if p_now is None:
                fails.append(f"[{step_i}] TELE: {virt!r} is not a logical qubit of the layout")
                continue
            # (I3) the qubit leaves the slot the record names.  router.py
            # records where it actually teleports from: the staging slot
            # (`_apply_teleport`) or the full core's out-port (`_force_make_room`).
            if p_now != p_src:
                fails.append(
                    f"[{step_i}] TELE: virt {q(virt)} is on {p_now}, not on the "
                    f"recorded source {p_src}"
                )
            if core_of[p_now] != src_core:
                fails.append(
                    f"[{step_i}] TELE: virt {q(virt)} not in src_core {src_core} "
                    f"(currently at {p_now})"
                )
            # (I2) declared inter-core link must exist.  `inter_links_between`
            # lists (u in src_core, v in next_core), so a match also puts
            # p_comm_dst in next_core.
            src_ports = [u for u, v in arch.inter_links_between(src_core, next_core)
                         if v == p_comm_dst]
            if not src_ports:
                fails.append(
                    f"[{step_i}] TELE: no {src_core}->{next_core} link "
                    f"ends at {p_comm_dst}"
                )
            else:
                if p2v[p_comm_dst] is not None:
                    fails.append(
                        f"[{step_i}] TELE: destination {p_comm_dst} not free "
                        f"(holds {q(p2v[p_comm_dst])})"
                    )
                # (I5) source-side port legality: the qubit teleports off the
                # port itself, or from a neighbour of a free one.
                if not any(
                    p_now == u
                    or (p2v[u] is None and arch.intra[src_core].has_edge(p_now, u))
                    for u in src_ports
                ):
                    fails.append(
                        f"[{step_i}] TELE: source port(s) {src_ports} of link to "
                        f"{p_comm_dst} occupied or not adjacent to virt {q(virt)} "
                        f"at {p_now}"
                    )
            if p_comm_dst not in p2v:
                continue
            # (I3) permutation update: virt moves to p_comm_dst, old slot frees.
            p2v[p_now] = None
            v2p[virt] = p_comm_dst
            p2v[p_comm_dst] = virt

        elif kind == "GATE" and len(ev) == 4:
            _, q1, q2, core_id = ev
            p1, p2 = v2p.get(q1), v2p.get(q2)
            if p1 is None or p2 is None:
                fails.append(f"[{step_i}] GATE {q1!r},{q2!r}: not logical qubits of the layout")
                continue
            # (I4) the record retires a front-layer gate on exactly this pair.
            nid = front_2q.get(q1)
            if nid is None or front_2q.get(q2) != nid:
                fails.append(
                    f"[{step_i}] GATE {q(q1)},{q(q2)}: no front-layer gate on this "
                    f"pair (front gates on the wires: {front_desc(q1)} / "
                    f"{front_desc(q2)})"
                )
                continue
            if tuple(nodes[nid].qargs) != (q1, q2):
                fails.append(
                    f"[{step_i}] GATE {q(q1)},{q(q2)}: operands out of order for "
                    f"the front-layer gate on {front_desc(q1)}"
                )
            # (I2) same-core coupling, in the core the record names.
            c1, c2 = core_of[p1], core_of[p2]
            if c1 != c2:
                where = ("the two ends of an inter-core link"
                         if arch.Gr.has_edge(p1, p2) else "two different cores")
                fails.append(
                    f"[{step_i}] GATE {q(q1)},{q(q2)} on {p1} (core {c1}) and {p2} "
                    f"(core {c2}): {where}, a remote gate executed as a local one"
                )
            elif c1 != core_id:
                fails.append(
                    f"[{step_i}] GATE {q(q1)},{q(q2)} on {p1}-{p2} in core {c1}, "
                    f"recorded as core {core_id}"
                )
            elif not arch.intra[c1].has_edge(p1, p2):
                fails.append(
                    f"[{step_i}] GATE {q(q1)},{q(q2)} on {p1}-{p2}: not adjacent "
                    f"in core {c1}"
                )
            del front_2q[q1], front_2q[q2]
            retire([nid])

        else:
            fails.append(f"[{step_i}] unknown trace event: {ev!r}")

    # ── Final state checks. ───────────────────────────────────────────────────
    # (I1) every gate executed exactly once.
    remaining = [n for nid, n in nodes.items() if nid not in retired]
    if remaining:
        # Helpful diagnostic: show the first few unexecuted gates and why.
        diag = []
        for n in remaining[:5]:
            names = ",".join(q(x) for x in n.qargs)
            if len(n.qargs) > 2:
                diag.append(f"{n.name} on {names}: {len(n.qargs)} qubits, not routable")
            elif len(n.qargs) == 2:
                p1, p2 = v2p.get(n.qargs[0]), v2p.get(n.qargs[1])
                diag.append(
                    f"{n.name} {names} -> ({p1},{p2}) "
                    f"in_front={front_2q.get(n.qargs[0]) == n._node_id} "
                    f"preds_left={indeg[n._node_id]}"
                )
            else:
                diag.append(f"{n.name} on {names} preds_left={indeg[n._node_id]}")
        fails.append(
            f"{len(remaining)} input gate(s) never executed; first few: {diag}"
        )

    # (I3) final layout matches.
    final = dict(final_layout)
    mismatched = ([v for v in v2p if final.get(v) != v2p[v]]
                  + [v for v in final if v not in v2p])
    if mismatched:
        v = mismatched[0]
        fails.append(
            f"final_layout mismatch for {len(mismatched)} virt(s), first {q(v)}: "
            f"replay={v2p.get(v)}, router={final.get(v)}"
        )

    # (I6) the router's counters agree with its own trace.
    if metrics is not None:
        if metrics.get("aborted"):
            fails.append(
                f"router reports the route aborted: "
                f"{[e[0] for e in metrics.get('failure_log') or []]}"
            )
        n_1q_retired = sum(1 for nid in retired if len(nodes[nid].qargs) < 2)
        for key, n in (("ls", n_swaps), ("teles", n_teles), ("eprs", n_teles),
                       ("1q_gates", n_1q_retired)):
            if key in metrics and metrics[key] != n:
                fails.append(f"metrics[{key!r}] = {metrics[key]}, but the replay counts {n}")

    return VerifyReport(
        ok=(not fails),
        n_gates_1q=expected_1q,
        n_gates_2q=expected_2q,
        n_swaps=n_swaps,
        n_teles=n_teles,
        failures=fails,
    )
