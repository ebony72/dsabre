"""time_telesabre.py -- TeleSABRE compile time, re-measured in the v2 session.

The appendix timing table compares TeleSABRE with dSABRE.  Its TeleSABRE
column was measured on 2026-07-31 (`probe_ts_time.py`) and 2026-08-10
(`bench_large.py`); the v2 dSABRE columns were measured later.  Machine state
drifts between sessions (the revision's own router re-measured 1.87 s ->
1.54 s), so this script re-times TeleSABRE with the same configuration and
the same per-seed boundary, to be run in one session with `run_final.sh`
(see `run_retime.sh`).

What is timed, matching the published columns:
  * 64q suite, seed 0 of each circuit (TeleSABRE is deterministic here: its
    three seeds return identical counts on every circuit, see
    `results/results_ts_time_64q.json`), timeout 300 s;
  * QFT at 100 and 200 qubits, seed 0, timeouts 300 / 600 s;
  * QFT at 360 qubits, seeds 0-2, timeout 600 s each, summed -- it does not
    converge, and the text reports the total spent.

EPR = teledata + telegate; local SWAPs are parsed too.  Each count is checked
against the published one and a mismatch is flagged, not hidden.

Output: runs/ts_time.json (written after every run).

    python3 time_telesabre.py
"""
import json, os, subprocess, sys, tempfile, time

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

from benchmark import TS_BIN, _ts_config
from circuit_paths import circuits_path

DEV = os.path.expanduser("~/Documents/telesabre/devices")
OUT = os.path.join(_HERE, "runs", "ts_time.json")

# (key, circuit dir, file suffix, device, seeds, timeout, published EPR)
SFX = "_nativegates_ibm_qiskit_opt3_%d.qasm"
JOBS = [("64q/" + c, "qasm_64", c + SFX % 64, "H_grid_2_3_4_4.json", [0], 300, e)
        for c, e in [("ghz", 16), ("graphstate", 62), ("qpeexact", 289),
                     ("ae", 353), ("qft", 312), ("random", None),
                     ("qaoa", 956), ("qnn", 889), ("multiplier", 1601)]]
JOBS += [("100q/qft", "qasm_100", "qft" + SFX % 100, "H_grid_2_3_5_5.json", [0], 300, 248),
         ("200q/qft", "qasm_200", "qft" + SFX % 200, "H_grid_3_4_5_5.json", [0], 600, 1232),
         ("360q/qft", "qasm_360", "qft" + SFX % 360, "H_grid_4_5_5_5.json", [0, 1, 2], 600, None)]


def run_one(qasm, dev, seed, timeout):
    rpt = tempfile.mktemp(suffix=".json")
    cfg = _ts_config(seed, rpt, "timing")
    t0 = time.perf_counter()
    try:
        proc = subprocess.run([TS_BIN, cfg, dev, qasm], capture_output=True,
                              text=True, timeout=timeout)
        out = proc.stdout + proc.stderr
        timed_out = False
    except subprocess.TimeoutExpired:
        out, timed_out = "", True
    elapsed = time.perf_counter() - t0
    for p in (cfg, rpt):
        if os.path.exists(p):
            os.unlink(p)
    td = tg = ls = 0
    ok = False
    for line in out.splitlines():
        s = line.strip()
        if "Teledata:" in s:
            td = int(s.split(":")[1])
        elif "Telegate:" in s:
            tg = int(s.split(":")[1])
        elif "Swaps:" in s:
            ls = int(s.split(":")[1])
        elif "Success: true" in s:
            ok = True
    return dict(seed=seed, t=round(elapsed, 2), ok=ok, timed_out=timed_out,
                eprs=td + tg if ok else None, ls=ls if ok else None)


def main():
    rows = {}
    for key, sub, fname, dev, seeds, timeout, pub in JOBS:
        qasm = os.path.join(circuits_path(sub), fname)
        runs = [run_one(qasm, os.path.join(DEV, dev), s, timeout) for s in seeds]
        eprs = runs[0]["eprs"]
        rows[key] = dict(runs=runs, total_s=round(sum(r["t"] for r in runs), 2),
                         seed0_s=runs[0]["t"], eprs=eprs, published=pub,
                         matches_published=(eprs == pub))
        print("%-16s %s  total=%.2fs  EPR=%s (published %s)%s" % (
            key, [r["t"] for r in runs], rows[key]["total_s"], eprs, pub,
            "" if eprs == pub else "  <-- MISMATCH"), flush=True)
        json.dump(dict(meta=dict(date=time.strftime("%Y-%m-%d"), binary=TS_BIN,
                                 note="isolated, sequential; see docstring"),
                       results=rows), open(OUT, "w"), indent=1)


if __name__ == "__main__":
    main()
