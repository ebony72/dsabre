#!/bin/sh
# Final measurement: frozen revision, v2 static, v2 search -- run one after
# another on a quiet machine so the wall times are comparable.
cd "$(dirname "$0")"
mkdir -p runs
for S in 25q 36q 64q hhring hhstar 100q 200q 360q; do
  case $S in 100q|200q|360q) C="--circuits qft,qpeexact";; *) C="";; esac
  rm -f runs/final_rev_$S.jsonl runs/final_v2_$S.jsonl runs/final_search_$S.jsonl
  python3 bench_v2.py --suite $S $C --code-dir ../../code --out runs/final_rev_$S.jsonl > /dev/null
  python3 bench_v2.py --suite $S $C --out runs/final_v2_$S.jsonl > /dev/null
  python3 bench_v2.py --suite $S $C --router search --out runs/final_search_$S.jsonl > /dev/null
  echo "== $S"; python3 cmp_v2.py runs/final_rev_$S.jsonl runs/final_v2_$S.jsonl
  python3 summ_v2.py runs/final_v2_$S.jsonl runs/final_search_$S.jsonl | tail -1
done
python3 time_layout.py 25q 36q 64q 100q 200q 360q > /dev/null
echo ALL DONE
