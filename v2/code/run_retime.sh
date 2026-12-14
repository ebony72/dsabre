#!/bin/sh
# One-session timing: frozen revision, v2 static and v2 search (run_final.sh),
# then TeleSABRE (time_telesabre.py), back to back on a quiet machine, so
# every compile time in the paper's timing table comes from the same session.
# Trace verification runs afterwards: it does not time anything.
cd "$(dirname "$0")"
./run_final.sh > runs/run_final.log 2>&1
python3 time_telesabre.py > runs/ts_time.log 2>&1
python3 gen_v2_tables.py > runs/gen_v2_tables.log 2>&1
python3 verify_v2.py 25q 36q 64q hhring hhstar 100q 200q 360q > runs/verify_v2.log 2>&1
echo "RETIME DONE" >> runs/run_final.log
