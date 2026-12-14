"""dSABRE_Search -- dSABRE with lookahead by simulation at teleport decisions.

The static score of `_generate_candidates` looks ahead through one extended
set of `lookahead_size` gates shared by every qubit, weighted 0.25.  On a
64-qubit circuit that window is narrower than one layer, so the score is
nearly blind to what a move does to the *mover's own* later gates: measured,
its typical mistake is to teleport a qubit whose next gates are mostly with
partners in the core it is leaving (the accumulator lines of a multiplier).

This router keeps the score as the proposal mechanism and adds a second
opinion where it matters.  At each inter-core decision the `k` best-scored
candidates are each applied to a copy of the layout, and the plain router
then routes the next `window` two-qubit gates from there.  The candidate
whose simulated continuation spends strictly fewer EPR pairs is promoted to
the head of the list; on a tie the static order stands.

What it does not change.  The promoted candidate is one of the router's own
legal Tier-1 candidates and `route()` applies it exactly as it would its own
first choice, so every emitted teleport still satisfies the legality rule
and the hypotheses of the completion theorem are untouched.  Deadlock
recovery, the guaranteed transaction and intra-core routing are inherited
unchanged.

The simulations run in score-only mode: a safe-mode sub-route opens with
`_make_layout_safe`, which charges a relay teleport to any candidate that
leaves a core one slot under the reserve -- a cost the real route never
pays, and a bias that made the search worse when it was left in.
"""
import dataclasses

from dsabre_ext import dSABRE_BFSExt
from router import _GateTemplate


class dSABRE_Search(dSABRE_BFSExt):

    def __init__(self, arch, config, k=3, window=100, gap=float("inf"),
                 prune=True, mode="core", horizon=16, hdecay=1.0,
                 margin=1):
        super().__init__(arch, config)
        self.mode = mode
        self.horizon = horizon
        self.hdecay = hdecay
        self.margin = margin
        self._win_key = None
        self._win = None
        self._fut_cache = {}
        self.k = k
        self.window = window
        self.gap = gap
        self.prune = prune
        self.sub = dSABRE_BFSExt(arch, dataclasses.replace(
            config, safe_mode=False, trace_routing=False,
            profile_transactions=False))
        self.n_decisions = self.n_rollouts = self.n_changed = 0

    def route(self, dag, initial_layout):
        self.n_decisions = self.n_rollouts = self.n_changed = 0
        metrics, final = super().route(dag, initial_layout)
        metrics["search_decisions"] = self.n_decisions
        metrics["search_rollouts"] = self.n_rollouts
        metrics["search_changed"] = self.n_changed
        return metrics, final

    # -- simulation -----------------------------------------------------------

    def _window_template(self):
        wdag = self._wdag
        front = wdag.front_2q()
        gates = list(front)
        gates.extend(g for g, _d in self._bfs_ext(wdag, front, self.window))
        return _GateTemplate.window(self._tmpl, gates)

    def _simulate(self, cand, l2p, p2l, tmpl, budget):
        """EPR pairs spent by `cand` plus the window routed after it."""
        sub = self.sub
        sub._n_snapshots = sub._n_rollbacks = 0
        sub._t_snapshot = sub._t_rollback = 0.0
        L, P = dict(l2p), dict(p2l)
        m = {"ls": 0, "teles": 0, "eprs": 0, "cost": 0, "force_make_room": 0,
             "relay_hops": 0, "trace": None}
        if not sub._apply_teleport(cand, L, P, m):
            return None
        own = m["eprs"]
        sub._epr_budget = None if budget is None else budget - own
        try:
            sm, _ = sub.route(tmpl, L)
        finally:
            sub._epr_budget = None
        if sm["aborted"]:
            return None
        return own + sm["eprs"]

    # -- core-level simulation -------------------------------------------------
    #
    # The routed simulation above spends nearly all its time on intra-core
    # SWAP search, which decides *where in a core* a qubit sits -- and has no
    # bearing on how many EPR pairs the window costs.  That number is fixed by
    # which core each qubit is in when each gate comes up.  So the window is
    # replayed on the core assignment alone: a gate whose operands share a
    # core is free; otherwise one operand walks to the other's core, paying
    # one pair per core-graph hop.  The mover is the operand whose own next
    # `horizon` gates lose least by the move.

    def _wire_future(self):
        """gate id -> (partners of operand 0, partners of operand 1) over that
        operand's next `horizon` two-qubit gates on its own wire.

        A static property of the circuit, built once per template: it follows
        each wire as far as `horizon` reaches, so it sees past the window.
        """
        tmpl = self._tmpl
        fut = self._fut_cache.get(id(tmpl))
        if fut is not None and fut[0] is tmpl:
            return fut[1]
        h = self.horizon
        wire = {}
        for g in tmpl.gates:                 # circuit order = wire order
            if g.nq == 2:
                a, b = g.qargs
                wire.setdefault(a, []).append((g._node_id, b))
                wire.setdefault(b, []).append((g._node_id, a))
        out = {}
        for q, seq in wire.items():
            partners = [p for _nid, p in seq]
            for i, (nid, _p) in enumerate(seq):
                out.setdefault(nid, {})[q] = partners[i + 1:i + 1 + h]
        res = {}
        for g in tmpl.gates:
            if g.nq == 2:
                d = out[g._node_id]
                res[g._node_id] = (d[g.qargs[0]], d[g.qargs[1]])
        if len(self._fut_cache) >= 8:
            self._fut_cache.clear()
        self._fut_cache[id(tmpl)] = (tmpl, res)
        return res

    def _core_window(self):
        """(pairs, nxt) for the current window, memoised on the DAG generation.

        pairs[i] = (qa, qb); nxt[i] = the two operands' future partners.
        """
        key = self._dag_gen
        if key == self._win_key:
            return self._win
        wdag = self._wdag
        front = wdag.front_2q()
        gates = list(front)
        gates.extend(g for g, _d in self._bfs_ext(wdag, front, self.window))
        fut = self._wire_future()
        self._win_key = key
        self._win = ([g.qargs for g in gates],
                     [fut[g._node_id] for g in gates])
        return self._win

    def _core_cost(self, qcore, free, pairs, nxt, budget):
        """EPR pairs the window costs from core assignment `qcore`.

        Mutates `qcore` and `free` (callers pass copies).
        """
        cdist = self.arch.core_dist
        floor = self._floor
        hd = self.hdecay
        cost = 0
        for i, (a, b) in enumerate(pairs):
            ca, cb = qcore[a], qcore[b]
            if ca == cb:
                continue
            # gain of moving a -> cb, and of moving b -> ca
            ga = gb = 0.0
            w = 1.0
            for p in nxt[i][0]:
                c = qcore[p]
                if c == cb: ga += w
                elif c == ca: ga -= w
                w *= hd
            w = 1.0
            for p in nxt[i][1]:
                c = qcore[p]
                if c == ca: gb += w
                elif c == cb: gb -= w
                w *= hd
            a_ok = free[cb] >= floor
            b_ok = free[ca] >= floor
            if a_ok and (ga >= gb or not b_ok):
                qcore[a] = cb; free[ca] += 1; free[cb] -= 1
            elif b_ok:
                qcore[b] = ca; free[cb] += 1; free[ca] -= 1
            else:
                cost += 1                     # a relief hop, somewhere
                if ga >= gb:
                    qcore[a] = cb; free[ca] += 1; free[cb] -= 1
                else:
                    qcore[b] = ca; free[cb] += 1; free[ca] -= 1
            cost += cdist[ca][cb]
            if budget is not None and cost >= budget:
                return None
        return cost

    def _rerank_core(self, cands, top, l2p, p2l):
        core = self._core
        self._floor = self._tier1_floor() if self.config.safe_mode else 1
        pairs, nxt = self._core_window()
        qcore0 = {q: core[p] for q, p in l2p.items()}
        free0 = self._free_by_core(p2l)
        best_i, best_v = 0, None
        for i, c in enumerate(top):
            qcore = dict(qcore0)
            free = list(free0)
            qcore[c.virt] = c.next_core
            free[c.src_core] += 1
            free[c.next_core] -= 1
            v = self._core_cost(qcore, free, pairs, nxt, best_v)
            self.n_rollouts += 1
            if v is None:
                continue
            if best_v is None:
                best_i, best_v = i, v
                v0 = v
            elif v < best_v and v <= v0 - self.margin:
                best_i, best_v = i, v
        return best_i

    # -- decision -------------------------------------------------------------

    def _generate_candidates(self, front_inter, extended, l2p, p2l,
                             committed_nid=None):
        cands = super()._generate_candidates(front_inter, extended, l2p, p2l,
                                             committed_nid)
        if self.k <= 1 or len(cands) < 2:
            return cands
        lim = cands[0].score + self.gap
        top = [c for c in cands[:self.k] if c.score <= lim]
        if len(top) < 2:
            return cands
        self.n_decisions += 1
        if self.mode == "core":
            best_i = self._rerank_core(cands, top, l2p, p2l)
        else:
            tmpl = self._window_template()
            best_i, best_v = 0, None
            for i, c in enumerate(top):
                v = self._simulate(c, l2p, p2l, tmpl,
                                   best_v if self.prune else None)
                self.n_rollouts += 1
                if v is not None and (best_v is None or v < best_v):
                    best_i, best_v = i, v
        if best_i:
            self.n_changed += 1
            cands = [cands[best_i]] + cands[:best_i] + cands[best_i + 1:]
        return cands
