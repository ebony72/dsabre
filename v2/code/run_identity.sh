#!/bin/sh
# Frozen revision vs v2 on every published suite: identical output, wall time.
cd "$(dirname "$0")"
mkdir -p runs
for S in 25q 36q 64q; do
  rm -f runs/id_rev_$S.jsonl runs/id_v2_$S.jsonl
  python3 bench_v2.py --suite $S --code-dir ../../code --out runs/id_rev_$S.jsonl > /dev/null
  python3 bench_v2.py --suite $S --out runs/id_v2_$S.jsonl > /dev/null
  echo "== $S"; python3 cmp_v2.py runs/id_rev_$S.jsonl runs/id_v2_$S.jsonl
done
for S in 100q 200q 360q; do
  rm -f runs/id_rev_$S.jsonl runs/id_v2_$S.jsonl
  python3 bench_v2.py --suite $S --circuits qft,qpeexact --code-dir ../../code --out runs/id_rev_$S.jsonl > /dev/null
  python3 bench_v2.py --suite $S --circuits qft,qpeexact --out runs/id_v2_$S.jsonl > /dev/null
  echo "== $S"; python3 cmp_v2.py runs/id_rev_$S.jsonl runs/id_v2_$S.jsonl
done
