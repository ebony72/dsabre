"""
Distributed quantum processor architecture definitions.

A DistributedArchitecture consists of multiple cores, each a 2-D grid of
physical qubits.  Cores are connected by a small number of inter-core links
whose endpoints are the communication (comm) qubits.  All precomputed distance
tables are built at construction time for O(1) lookup during routing.
"""

import networkx as nx
from typing import Dict, List, Tuple


_MISS = object()


class _PhysDistRow:
    """The `phys_dist[p]` row, so `.get(p, {}).get(q, 999)` keeps working."""

    __slots__ = ("_pd", "_p")

    def __init__(self, pd, p):
        self._pd = pd
        self._p = p

    def get(self, q, default=None):
        d = self._pd.distance(self._p, q)
        return default if d is None else d

    def __getitem__(self, q):
        d = self._pd.distance(self._p, q)
        if d is None:
            raise KeyError(q)
        return d

    def __contains__(self, q):
        return self._pd.distance(self._p, q) is not None


class HierarchicalPhysDist:
    """d_phys composed from d_intra and a port-to-port table, then memoised.

    Any p->q path leaves p's core through some port and enters q's through
    another, so

        d_phys(p,q) = min over ports pi of core(p), pi' of core(q) of
                        d_intra(p,pi) + d_port(pi,pi') + d_intra(pi',q)

    and the port graph carries exactly those two edge kinds.  For p and q in
    one core the direct d_intra(p,q) is admitted too, so a route that leaves
    and re-enters is never missed.  The identity is exact: it is checked
    against a dense all-pairs table over every pair of every architecture in
    the paper by verify_architecture.py.
    """

    def __init__(self, arch, port_dist):
        self.arch = arch
        self._dport = port_dist
        self._cache = {}

    def get(self, p, default=None):
        return _PhysDistRow(self, p) if p in self.arch.qubit_to_core else default

    def __getitem__(self, p):
        if p not in self.arch.qubit_to_core:
            raise KeyError(p)
        return _PhysDistRow(self, p)

    def __contains__(self, p):
        return p in self.arch.qubit_to_core

    def distance(self, p, q):
        """Weighted shortest-path distance, or None if unreachable."""
        key = (p, q) if p <= q else (q, p)
        hit = self._cache.get(key, _MISS)
        if hit is not _MISS:
            return hit
        d = self._compute(p, q)
        self._cache[key] = d
        return d

    def _compute(self, p, q):
        arch = self.arch
        qc = arch.qubit_to_core
        if p not in qc or q not in qc:
            return None
        cp, cq = qc[p], qc[q]
        best = None
        if cp == cq:
            best = arch.intra_dist[cp].get(p, {}).get(q)
        di_p = arch.intra_dist[cp].get(p, {})
        di_q = arch.intra_dist[cq].get(q, {})
        for pi in arch._core_comm_ports[cp]:
            a = di_p.get(pi)
            if a is None:
                continue
            row = self._dport.get(pi)
            if row is None:
                continue
            for pj in arch._core_comm_ports[cq]:
                mid = row.get(pj)
                if mid is None:
                    continue
                b = di_q.get(pj)
                if b is None:
                    continue
                tot = a + mid + b
                if best is None or tot < best:
                    best = tot
        return best

    def cache_size(self):
        return len(self._cache)


class DistributedArchitecture:
    """Multi-core quantum processor topology with precomputed routing tables."""

    def __init__(self,
                 intra_graphs: Dict[int, nx.Graph],
                 inter_links: List[Tuple[int, int]]):
        """
        Parameters
        ----------
        intra_graphs : {core_id: nx.Graph}
            Per-core connectivity graphs.  Node IDs must be globally unique
            across all cores.
        inter_links : [(p_src, p_dst), ...]
            Physical inter-core link endpoints.  Each pair (u, v) means u and v
            are in different cores and share one EPR-pair communication channel.
        """
        self.intra = intra_graphs
        self.num_cores = len(self.intra)
        self.inter_core_links = inter_links

        # Combined full-chip graph (intra edges weight=1, inter edges weight=10).
        self.Gr = nx.Graph()
        self.data_qubits: List[int] = []
        self.comm_qubits: set = set()
        self.qubit_to_core: Dict[int, int] = {}

        for core_id, graph in self.intra.items():
            self.Gr.add_edges_from(graph.edges(data=True))
            for node in graph.nodes():
                self.data_qubits.append(node)
                self.qubit_to_core[node] = core_id

        self.core_graph = nx.Graph()
        self.core_graph.add_nodes_from(self.intra.keys())
        for u, v in self.inter_core_links:
            self.Gr.add_edge(u, v, weight=10)
            self.comm_qubits.update([u, v])
            c_u, c_v = self.core_of(u), self.core_of(v)
            if c_u != c_v:
                self.core_graph.add_edge(c_u, c_v)

        # Precomputed tables — all O(1) at routing time.
        self.core_dist = dict(nx.all_pairs_shortest_path_length(self.core_graph))
        self.core_path = dict(nx.all_pairs_shortest_path(self.core_graph))

        self.intra_dist: Dict[int, Dict[int, Dict[int, int]]] = {}
        self.intra_path: Dict[int, Dict[int, Dict[int, list]]] = {}
        for core_id, g in self.intra.items():
            self.intra_dist[core_id] = dict(nx.all_pairs_shortest_path_length(g))
            self.intra_path[core_id] = dict(nx.all_pairs_shortest_path(g))

        self._core_comm_ports: Dict[int, List[int]] = {c: [] for c in self.intra}
        for p in self.comm_qubits:
            self._core_comm_ports[self.core_of(p)].append(p)

        self._core_qubits_list: Dict[int, List[int]] = {
            core_id: list(g.nodes()) for core_id, g in self.intra.items()
        }

        self._inter_links_between: Dict[Tuple[int, int], List[Tuple[int, int]]] = {}
        for c0 in range(self.num_cores):
            for c1 in range(self.num_cores):
                self._inter_links_between[(c0, c1)] = []
        for u, v in self.inter_core_links:
            cu, cv = self.core_of(u), self.core_of(v)
            self._inter_links_between[(cu, cv)].append((u, v))
            self._inter_links_between[(cv, cu)].append((v, u))

        # d_phys, composed hierarchically rather than materialised.  A dense
        # all-pairs Dijkstra over the whole chip costs O(P^2 log P) time and
        # Theta(P^2) space -- 86-97% of construction time, and the very cost
        # the two-level decomposition exists to avoid.  Instead a port-to-port
        # table over the O(K) communication ports is built in O(K^2 log K) and
        # d_phys is composed on demand (see HierarchicalPhysDist), which is
        # exact and O(1) after memoisation.  Resident space drops from
        # Theta(P^2) to O(KM^2 + K^2), a factor of roughly K.
        #
        # The composition mixes `intra_dist` (unweighted BFS above) with
        # weighted link costs, so it is only sound when intra-core edges carry
        # unit weight.  Every architecture in this repo satisfies that; one
        # that does not falls back to the dense table rather than serving
        # distances that disagree with it.
        if self._intra_edges_are_unit_weight():
            self._port_graph = self._build_port_graph()
            self._port_dist = dict(nx.all_pairs_dijkstra_path_length(self._port_graph))
            self.phys_dist = HierarchicalPhysDist(self, self._port_dist)
        else:
            self._port_dist = None
            self.phys_dist: Dict[int, Dict[int, int]] = dict(
                nx.all_pairs_dijkstra_path_length(self.Gr)
            )

    def _intra_edges_are_unit_weight(self) -> bool:
        return all(data.get("weight", 1) == 1
                   for g in self.intra.values()
                   for _a, _b, data in g.edges(data=True))

    def _build_port_graph(self) -> nx.Graph:
        """Ports as nodes; intra-core port pairs and inter-core links as edges."""
        pg = nx.Graph()
        pg.add_nodes_from(self.comm_qubits)
        for core_id, ports in self._core_comm_ports.items():
            d = self.intra_dist[core_id]
            for i, a in enumerate(ports):
                for b in ports[i + 1:]:
                    w = d.get(a, {}).get(b)
                    if w is not None:
                        pg.add_edge(a, b, weight=w)
        for u, v in self.inter_core_links:
            w = self.Gr[u][v].get("weight", 1)
            if not pg.has_edge(u, v) or pg[u][v]["weight"] > w:
                pg.add_edge(u, v, weight=w)
        return pg

    def core_of(self, p: int) -> int:
        return self.qubit_to_core[p]

    def core_qubits(self, core_id: int) -> List[int]:
        return self._core_qubits_list[core_id]

    def inter_links_between(self, c0: int, c1: int) -> List[Tuple[int, int]]:
        return self._inter_links_between.get((c0, c1), [])

    def memory_report(self) -> dict:
        """Estimate RAM footprint of the precomputed distance tables (bytes).

        Under the hierarchical d_phys the resident tables are the per-core,
        core-graph, and port ones; the composed d_phys cache is reported
        separately since it grows only with the pairs actually queried
        (6-41% of P^2 over a whole suite, falling as P grows).
        """
        _ENTRY = 56  # one Python (int, int) dict entry, conservative lower bound
        intra_n = sum(len(v) for d in self.intra_dist.values() for v in d.values())
        core_n  = sum(len(v) for v in self.core_dist.values())
        if self._port_dist is None:
            phys_n = sum(len(v) for v in self.phys_dist.values())
            cached = None
        else:
            phys_n = sum(len(v) for v in self._port_dist.values())
            cached = self.phys_dist.cache_size()
        return {
            "num_qubits":  len(self.data_qubits),
            "num_cores":   self.num_cores,
            "total_bytes": (phys_n + intra_n + core_n) * _ENTRY,
            "phys_dist_cached": cached,
        }


# ── Architecture builders ──────────────────────────────────────────────────────

def build_b_grid_architecture(r: int, s: int, m: int) -> DistributedArchitecture:
    """B-grid: R×S array of M×M cores with staggered inter-core links.

    Inter-core links alternate between two rows (horizontal neighbours) and two
    columns (vertical neighbours) to balance communication port placement.
    Used for 25q and 36q benchmarks with r=s=2, m=4 (64 physical qubits).
    """
    qpc = m * m

    def _gid(cr, cs, lr, ls):
        return (cr * s + cs) * qpc + (lr * m + ls)

    intra_graphs, inter_links = {}, []
    for cr in range(r):
        for cs in range(s):
            sg = nx.Graph()
            for lr in range(m):
                for ls in range(m):
                    u = _gid(cr, cs, lr, ls)
                    sg.add_node(u)
                    if ls + 1 < m: sg.add_edge(u, _gid(cr, cs, lr, ls + 1), weight=1)
                    if lr + 1 < m: sg.add_edge(u, _gid(cr, cs, lr + 1, ls), weight=1)
            intra_graphs[cr * s + cs] = sg

            horiz_row = (m // 2 - 1) if cr % 2 == 0 else (m // 2)
            if cs + 1 < s:
                inter_links.append((_gid(cr, cs, horiz_row, m - 1),
                                    _gid(cr, cs + 1, horiz_row, 0)))

            vert_col = (m // 2 - 1) if cs % 2 == 0 else (m // 2)
            if cr + 1 < r:
                inter_links.append((_gid(cr, cs, m - 1, vert_col),
                                    _gid(cr + 1, cs, 0, vert_col)))

    return DistributedArchitecture(intra_graphs, inter_links)


# IBM Falcon r5.11 27-qubit heavy-hex coupling map (ibmq_montreal / ibm_hanoi
# family).  28 edges, six degree-1 leaves, diameter 12 — an irregular,
# non-grid core topology used to test architecture independence.
IBM_HEAVY_HEX_27 = [
    (0, 1), (1, 2), (1, 4), (2, 3), (3, 5), (4, 7), (5, 8), (6, 7), (7, 10),
    (8, 9), (8, 11), (10, 12), (11, 14), (12, 13), (12, 15), (13, 14),
    (14, 16), (15, 18), (16, 19), (17, 18), (18, 21), (19, 20), (19, 22),
    (21, 23), (22, 25), (23, 24), (24, 25), (25, 26),
]


def _heavy_hex_ports(tile: nx.Graph) -> Tuple[int, int]:
    """The two most distant non-leaf qubits of a heavy-hex tile.

    Comm ports must not be degree-1 leaves: a leaf port is a dead end, and the
    layout's corner reservation already claims leaves as escape slots.  Picking
    the farthest-apart pair spreads the two ports to opposite ends of the tile,
    mirroring the boundary-port placement of the grid architectures.
    """
    dist = dict(nx.all_pairs_shortest_path_length(tile))
    cands = sorted(n for n in tile if tile.degree(n) >= 2)
    return max(((u, v) for i, u in enumerate(cands) for v in cands[i + 1:]),
               key=lambda uv: (dist[uv[0]][uv[1]], -uv[0], -uv[1]))


def _spread_ports(tile: nx.Graph, k: int) -> Tuple[int, ...]:
    """The k mutually most distant non-leaf qubits of a tile.

    Seeded with the farthest-apart pair `_heavy_hex_ports` returns and grown by
    farthest-point insertion, so k=2 reproduces that pair exactly and a core
    needing more ports (a star hub takes one per spoke) still spreads them.
    """
    dist = dict(nx.all_pairs_shortest_path_length(tile))
    cands = sorted(n for n in tile if tile.degree(n) >= 2)
    chosen = list(_heavy_hex_ports(tile))[:max(k, 0)]
    while len(chosen) < k:
        chosen.append(max((n for n in cands if n not in chosen),
                          key=lambda n: (min(dist[n][c] for c in chosen), -n)))
    return tuple(chosen)


def build_heavy_hex_architecture(num_cores: int = 4,
                                 core_graph: str = "ring"
                                 ) -> DistributedArchitecture:
    """IBM 27-qubit heavy-hex cores on a ring or star core graph.

    Each core is a Falcon-family heavy-hex tile rather than a 2-D grid
    (4 cores = 108 physical qubits).  ``core_graph`` selects how the cores are
    wired together, the second axis of the architecture-independence check:

    ``ring``  a cycle with one inter-core link per adjacent pair (4 links at
              num_cores=4, matching the B-grid's link budget).  Every core has
              degree 2; core c reaches c-1 through its low port and c+1 through
              its high port.
    ``star``  core 0 is a hub holding one port per spoke, every other core a
              degree-1 leaf on its low port (3 links at num_cores=4).  All
              inter-core traffic funnels through the hub, so the core graph is
              irregular and its centre is a capacity bottleneck.
    """
    qpc = len(set(sum(map(list, IBM_HEAVY_HEX_27), [])))  # 27
    tile = nx.Graph(IBM_HEAVY_HEX_27)

    intra_graphs = {}
    for c in range(num_cores):
        sg = nx.Graph()
        sg.add_nodes_from(c * qpc + n for n in range(qpc))
        sg.add_edges_from((c * qpc + u, c * qpc + v, {"weight": 1})
                          for u, v in IBM_HEAVY_HEX_27)
        intra_graphs[c] = sg

    if core_graph == "ring":
        lo, hi = _heavy_hex_ports(tile)
        inter_links = [(c * qpc + hi, ((c + 1) % num_cores) * qpc + lo)
                       for c in range(num_cores)]
        if num_cores == 2:                  # a 2-cycle would duplicate the link
            inter_links = inter_links[:1]
    elif core_graph == "star":
        hub = _spread_ports(tile, num_cores - 1)
        leaf = _heavy_hex_ports(tile)[0]
        inter_links = [(0 * qpc + hub[i], (i + 1) * qpc + leaf)
                       for i in range(num_cores - 1)]
    else:
        raise ValueError(f"unknown core_graph {core_graph!r}; "
                         f"expected 'ring' or 'star'")

    return DistributedArchitecture(intra_graphs, inter_links)


def build_h_grid_architecture(r: int, s: int, m: int) -> DistributedArchitecture:
    """H-grid: R×S array of M×M cores with skewed vertical inter-core links.

    Horizontal links alternate rows (same as B-grid); vertical links use
    column offsets that differ at the top and bottom of each column pair,
    giving the 'H' cross-bar pattern.
    Used for 64q benchmarks with r=2, s=3, m=4 (96 physical qubits).
    """
    qpc = m * m

    def _gid(cr, cs, lr, ls):
        return (cr * s + cs) * qpc + (lr * m + ls)

    intra_graphs, inter_links = {}, []
    for cr in range(r):
        for cs in range(s):
            sg = nx.Graph()
            for lr in range(m):
                for ls in range(m):
                    u = _gid(cr, cs, lr, ls)
                    sg.add_node(u)
                    if ls + 1 < m: sg.add_edge(u, _gid(cr, cs, lr, ls + 1), weight=1)
                    if lr + 1 < m: sg.add_edge(u, _gid(cr, cs, lr + 1, ls), weight=1)
            intra_graphs[cr * s + cs] = sg

            if cs + 1 < s:
                horiz_row = (m // 2 - 1) if cr % 2 == 0 else (m // 2)
                inter_links.append((_gid(cr, cs, horiz_row, m - 1),
                                    _gid(cr, cs + 1, horiz_row, 0)))

            if cr + 1 < r:
                col_top    = (m // 2)     if cs > 0       else (m // 2 - 1)
                col_bottom = (m // 2 - 1) if cs < s - 1   else (m // 2)
                inter_links.append((_gid(cr, cs, m - 1, col_top),
                                    _gid(cr + 1, cs, 0, col_bottom)))

    return DistributedArchitecture(intra_graphs, inter_links)
