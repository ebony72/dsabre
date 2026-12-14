# dSABRE v2 — working copy (2026-11-17, re-timed and re-verified 2026-12-14)

The paper is under review (TCAD-2026-0901), so nothing outside this folder was
changed. `v2/code` and `v2/paper` started as copies of `../code` and
`../paper` and carry two changes:

1. **A faster router with identical output.** Same EPR count, SWAP count,
   iteration count and final layout on every pass of every published
   instance, at 2.7–4.4× less routing time.
2. **An optional search mode** (`search_router.py`, `dSABRE_Search`) that
   lowers EPR consumption by a further 6.8–16.6% from 64 qubits up, at 1.4–2.7×
   the fast router's time — still less than the revision's router takes.

The default router, and therefore every number in the paper's main table, is
unchanged.

## What changed in the code

| File | Change |
|---|---|
| `router.py` | Native working DAG (`_Gate`, `_GateTemplate`, `_FastDAG`) replaces the Qiskit DAG proxy; teleport scorer indexes the extended set by qubit; intra-core scorer uses direct tables; staging paths memoised. Decisions are unchanged. |
| `dsabre_ext.py` | `_bfs_ext` walks the native successor lists. Same set, same order. |
| `search_router.py` | **New.** `dSABRE_Search`: core-level replay (default) and a routed-replay mode kept for comparison. |
| `telegate_router.py`, `dsabre_local_bfs.py`, `test_safe_drain.py` | Adapted to the native DAG (they hooked the removed `_RetiringDAG`). |
| `circuit_paths.py` | Also looks in `../../benchmark_circuits`. |
| `bench_v2.py`, `cmp_v2.py`, `summ_v2.py`, `verify_v2.py`, `time_layout.py`, `gen_v2_tables.py`, `prof_v2.py`, `run_identity.sh`, `run_final.sh` | **New** drivers; see below. |
| `time_telesabre.py`, `run_retime.sh`, `check_dag.py`, `run_verifiers.sh` | **New** (2026-12-14): TeleSABRE timing in the same session, the one-session timing run, the logged DAG cross-check, and the standing checks. |

Why the router is faster: about a third of routing time went to asking Qiskit
for `front_layer()` and `successors()` on every call. Both are functions of
data that is fixed during a route (a surviving node's successor list never
changes; the front layer is the zero-in-degree set, listed by highest wire
index), so they are now read once per circuit and maintained.

## Reproducing

All commands run from `v2/code`.

```bash
./run_retime.sh           # one session: run_final.sh (revision, v2, search on all 8 suites),
                          # time_telesabre.py, gen_v2_tables.py, then verify_v2.py on all 8 suites
python3 check_dag.py > runs/check_dag.log   # maintained DAG vs live Qiskit DAG
./run_verifiers.sh        # test_verify, test_safe_drain, verify_architecture, verify_shared_ext
```

`run_final.sh` writes `runs/final_*.jsonl`; `gen_v2_tables.py` writes
`tables/v2_*.tex` and `runs/v2_summary.json` (every v2 number the paper quotes,
including the TeleSABRE times, the compile-time fits, recovery counts and the
search-mode SWAP change). The 2026-11-17 runs are kept in
`runs/archive_2026-11-17/`.

`bench_v2.py` is the A/B driver: `--code-dir ../../code` routes with the
frozen revision, the default with v2, `--router search` with search mode.
Layouts are cached in `_layout_cache/` so all arms start from the same ones.
`DSABRE_CHECK_DAG=1` makes the router cross-check every front layer and
successor list against a live Qiskit DAG.

## Results (Apple M2, single-threaded, one session, 2026-12-14)

Routing time is the sum over three seeds × three passes; EPR is the
geometric mean of the best-of-three count; "mean" is the per-seed mean,
which does not benefit from best-of-N selection.

| Suite | Circuits | Identical to revision | Revision (s) | v2 (s) | Speed-up | Search ΔEPR best | Search ΔEPR mean | Search time vs v2 |
|---|---|---|---|---|---|---|---|---|
| 25q B-grid | 6 | yes | 2.76 | 0.90 | 3.1× | −2.6% | −3.5% | 1.95× |
| 36q B-grid | 6 | yes | 1.62 | 0.59 | 2.7× | +11.5% | +7.3% | 1.82× |
| 64q H-grid | 9 | yes | 35.39 | 10.19 | 3.5× | −7.9% | −10.8% | 1.95× |
| 64q heavy-hex ring | 9 | yes | 35.67 | 10.92 | 3.3× | −6.8% | −10.1% | 1.36× |
| 64q heavy-hex star | 9 | yes | 38.12 | 11.57 | 3.3× | −16.6% | −15.4% | 1.36× |
| 100q | 2 | yes | 7.09 | 2.20 | 3.2× | −13.1% | −20.1% | 1.39× |
| 200q | 2 | yes | 25.64 | 7.36 | 3.5× | −13.6% | −10.5% | 2.73× |
| 360q | 2 | yes | 136.02 | 31.11 | 4.4× | −12.6% | −12.0% | 2.59× |
| Held-out (MQT v2.x, 64q H-grid)¹ | 68 | — | — | 31.51 | — | −8.6% | −11.9% | 1.98× |

¹ Measured 2026-11-17, not re-run; its time ratio is within that session.

TeleSABRE, re-timed in the same session (`runs/ts_time.json`), reproduces its
published EPR count on every circuit. 64q geometric mean over the eight
circuits it completes: TeleSABRE 3.59 s (seed 0), dSABRE 0.51 s, search 0.81 s,
revision 1.59 s (all end to end, layout included). Multiplier: 109.9 / 5.03 /
7.24 / 13.9 s. 360q QFT: TeleSABRE 1070 s over three seeds without converging;
dSABRE 16.1 s, search 42.2 s, revision 53.1 s. pytket-dqc was not re-timed.

Things to know before quoting these:

- **36q gets worse on paper.** Four of its six circuits need fewer than ten
  pairs; the +11.5% is one extra pair on BV (1 → 2).
- **64q QFT gets worse** under search (per-seed mean 208.7 → 221.7).
- **Multiplier drives the 64q gain** (1285 → 794). Without it the 64q
  per-seed mean change is about −6%.
- **Held-out set**: the 97 circuits of `../autoopt/ruletest/circuits` (local
  only, not in the public repository), none
  used to choose the search parameters; 68 have a baseline mean ≥ 15 EPR, of
  which 52 improve and 5 worsen by more than 2%.
- **pytket-dqc was not re-timed.** Its column in the paper is the earlier
  measurement, and the paper says so.
- **Search mode stalls more often.** Recovery transactions on the reported
  routes (default → search): 64q 0 → 6, heavy-hex star 5 → 3, 100q 6 → 0,
  200q 10 → 32, 360q 66 → 105. Local SWAPs on the reported routes change by
  −4.8% to +7.9% per group.
- **The held-out set is not unseen.** `../autoopt/ruletest` was used on
  2026-10-12 to test the earlier routed-rollout rule. No parameter of the
  core-level replay was set on it; the paper discloses the earlier use.

## Verification

| Check | Result |
|---|---|
| v2 vs revision, all 8 suites (`cmp_v2.py`, `runs/run_final.log`) | 135 runs / 405 passes, 0 differ (re-run 2026-12-14) |
| Native DAG vs live Qiskit DAG (`check_dag.py`, `runs/check_dag.log`) | 25q suite + 4 64q circuits, BFS and topological extended sets: 439,790 front-layer checks through 51 deadlock rollbacks, 0 differ |
| Trace replay, static + search, all 8 suites (`verify_v2.py`, `runs/verify_v2.log`) | 810 passes (405 per router), 0 failed, 0 rejected candidates. Before 2026-12-14 the script could not build the heavy-hex architectures, so the earlier "486" covered 6 of the 8 groups |
| `test_verify.py`, `test_safe_drain.py`, `verify_architecture.py` (`runs/verifiers.log`) | PASS |
| `verify_shared_ext.py --quick` (`runs/verifiers.log`) | 10 of 21 mismatches on both trees, row for row identical (its reference file predates safe mode) |
| Telegate ablation router, 4 circuits | identical to revision |
| `verify_router.py` (frozen baseline, score-only/taint mode, `runs/verify_router.log`) | 25q (with full traces), 36q, 64q, 360q: ALL IDENTICAL |

## Paper

`v2/paper/dsabre.tex` builds to 12 pages. Everything added or changed is
wrapped in `\vtwo{...}` and typeset blue; set `\colorlet{vtwocolor}{black}`
for a clean copy.

- Abstract, contributions, conclusion: 360-qubit QFT compile time 48 s → 16 s.
  The abstract stays at 206 words (the ~200-word target); the search-mode
  claim sits in the contributions list instead.
- Section III-E: a "Search mode" paragraph.
- Section IV-C: Runtime rewritten with the new times — dSABRE and TeleSABRE
  from one session (2026-12-14), pytket-dqc from the earlier run, as the text
  says; a "Search mode" paragraph.
- To stay at 12 pages, three passages moved to the appendices: the
  interconnect discussion and one sentence on multi-objective scheduling
  (Section VI), the telegate scoring/amortisation detail (Section VI), and
  the fitted compile-time exponents (Section IV-C). One sentence of the
  conclusion that restated the recovery counts was dropped.
- Appendices: maintained-DAG validation, updated exponents and timing table,
  and a new "Search mode" subsection with the replay rule, per-suite and
  per-circuit tables, recovery and SWAP effects, sensitivity and the held-out
  test (with the disclosure that an earlier variant was tested on it).
- **For arXiv:** set `vtwocolor` to black, and ship the appendices in the same
  PDF (there is no TCAD online supplement yet). The paper's code link points
  at `ebony72/dsabre`; this folder is published there under `v2/`, with
  the paper's LaTeX sources kept local like `../paper`'s (only the PDFs are
  committed).

## Not done

- pytket-dqc timings were not re-measured.
- The search mode was not run through the ablation, cost-model or
  cross-model experiments; those all still describe the default router.
- `REPRODUCE.md`, the response letter and the cover letter are untouched.
