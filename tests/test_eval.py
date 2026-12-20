from frudge.evaluate import ALIAS_CASES, run
from frudge.foods import lookup


def test_reconciliation_beats_latest_scan_on_presence_and_counts():
    r = run(households=10, scans=20)
    n, rec = r["naive"], r["reconciled"]
    assert rec["f1"] > n["f1"]
    assert rec["dropped"] < n["dropped"] / 2
    assert rec["presence_flips"] < n["presence_flips"]
    assert rec["mae"] < n["mae"]


def test_all_alias_cases():
    assert [(v, lookup(v).name) for v, k in ALIAS_CASES if lookup(v).name != k] == []
