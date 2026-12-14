#!/bin/sh
# The standing checks, each with its exit code, into runs/verifiers.log.
# verify_shared_ext.py is run on both trees: its reference file predates safe
# mode, so it reports mismatches on the revision too, and the point is that
# the two trees report the same ones.
cd "$(dirname "$0")"
{
  python3 test_verify.py;        echo "test_verify rc=$?"
  python3 test_safe_drain.py;    echo "test_safe_drain rc=$?"
  python3 verify_architecture.py; echo "verify_architecture rc=$?"
  echo "== verify_shared_ext --quick, v2 tree"
  python3 verify_shared_ext.py --quick; echo "verify_shared_ext (v2) rc=$?"
  echo "== verify_shared_ext --quick, revision tree (../../code)"
  (cd ../../code && python3 verify_shared_ext.py --quick); echo "verify_shared_ext (revision) rc=$?"
} > runs/verifiers.log 2>&1
