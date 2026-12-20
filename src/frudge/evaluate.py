"""Offline eval: does reconciliation beat trusting the latest scan?

Simulated households (seeded, reproducible). Each has a true inventory that
changes over time: food gets eaten, runs out, gets restocked. Every scan is a
noisy observation of the truth, with noise rates chosen to resemble a vision
model on a cluttered shelf:

  * an item is missed (hidden behind something)     12% per item per scan
  * a count is off by one (if 2 or more)            25%
  * the name comes back as a variant ("Bananas")    30%
  * a low-confidence phantom item appears           10% per scan
  * a confident phantom item appears                 2% per scan

No model is involved, so this measures the bookkeeping, not recognition.
The noise rates are assumptions, not measurements of Gemini.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from statistics import mean

from .foods import lookup
from .reconcile import Item, naive, reconcile
from .vision import Detection

FOODS = ["banana", "apple", "orange", "tomato", "egg", "milk", "cheese", "yogurt", "spinach", "onion", "potato", "lemon"]
VARIANTS = {
    "banana": ["bananas", "Banana", "ripe banana"], "apple": ["apples", "red apple", "Apple (green)"],
    "orange": ["oranges", "mandarin"], "tomato": ["tomatoes", "cherry tomatoes"], "egg": ["eggs", "Eggs"],
    "milk": ["milk carton", "Milk"], "cheese": ["cheese slices", "cheddar"], "yogurt": ["curd", "yoghurt"],
    "spinach": ["baby spinach", "palak"], "onion": ["onions", "red onion"], "potato": ["potatoes"],
    "lemon": ["lemons", "lime"],
}

P_MISS, P_COUNT, P_VARIANT, P_PHANTOM_LOW, P_PHANTOM_HIGH = 0.12, 0.25, 0.30, 0.10, 0.02


def observe(truth: dict[str, int], rng: random.Random) -> list[Detection]:
    out = []
    for key, q in truth.items():
        if q <= 0 or rng.random() < P_MISS:
            continue
        if q >= 2 and rng.random() < P_COUNT:
            q += rng.choice((-1, 1))
        name = rng.choice(VARIANTS[key]) if rng.random() < P_VARIANT else key
        out.append(Detection(name=name, quantity=q, confidence=round(rng.uniform(0.8, 0.98), 2)))
    absent = [f for f in FOODS if truth.get(f, 0) <= 0]
    if absent and rng.random() < P_PHANTOM_LOW:
        out.append(Detection(name=rng.choice(absent), quantity=1, confidence=round(rng.uniform(0.3, 0.65), 2)))
    if absent and rng.random() < P_PHANTOM_HIGH:
        out.append(Detection(name=rng.choice(absent), quantity=1, confidence=0.85))
    return out


def step_truth(truth: dict[str, int], rng: random.Random) -> int:
    """Between scans: eat some things, finish some, restock some."""
    changes = 0
    for key in list(truth):
        if truth[key] > 0 and rng.random() < 0.25:
            truth[key] = max(0, truth[key] - rng.randint(1, 2))
            changes += 1
    if rng.random() < 0.2:
        key = rng.choice(FOODS)
        truth[key] = truth.get(key, 0) + rng.randint(2, 6)
        changes += 1
    return changes


def score(truth: dict[str, int], inv: dict[str, float]) -> dict[str, float]:
    t = {k for k, q in truth.items() if q > 0}
    p = {k for k, q in inv.items() if q > 0}
    tp = len(t & p)
    precision = tp / len(p) if p else 1.0
    recall = tp / len(t) if t else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    mae = mean(abs(inv.get(k, 0) - truth[k]) for k in t) if t else 0.0
    exact = mean(1.0 if inv.get(k, 0) == truth[k] else 0.0 for k in t) if t else 1.0
    return {"f1": f1, "mae": mae, "exact": exact, "phantoms": len(p - t), "dropped": len(t - p)}


def run(households: int = 30, scans: int = 30, seed: int = 7) -> dict:
    agg: dict[str, dict[str, list[float]]] = {"naive": {}, "reconciled": {}}
    flips = {"naive": 0, "reconciled": 0}
    true_flips = 0
    for h in range(households):
        rng = random.Random(seed * 1000 + h)
        truth = {k: rng.randint(1, 6) for k in rng.sample(FOODS, 6)}
        items: list[Item] = []
        prev = {"naive": set(), "reconciled": set()}
        prev_truth: set[str] = set()
        at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for s in range(scans):
            if s:
                step_truth(truth, rng)
            now_truth = {k for k, q in truth.items() if q > 0}
            true_flips += len(now_truth ^ prev_truth)
            prev_truth = now_truth
            dets = observe(truth, rng)
            at += timedelta(hours=12)
            items, _ = reconcile(items, dets, "fridge", at)
            inventories = {
                "naive": naive(dets),
                "reconciled": {i.key: i.quantity for i in items if i.status == "active"},
            }
            for name, inv in inventories.items():
                for metric, value in score(truth, inv).items():
                    agg[name].setdefault(metric, []).append(value)
                present = {k for k, q in inv.items() if q > 0}
                flips[name] += len(present ^ prev[name])
                prev[name] = present
    return {
        name: {**{m: round(mean(v), 3) for m, v in metrics.items()}, "presence_flips": flips[name]}
        for name, metrics in agg.items()
    } | {"_true_flips": true_flips, "_scans": households * scans}


ALIAS_CASES = [(v, k) for k, vs in VARIANTS.items() for v in vs] + [
    ("Cheese Slices (2)", "cheese"), ("some fresh coriander", "coriander"), ("Capsicum", "bell pepper"),
    ("green chillies", "green chilli"), ("Dahi", "yogurt"), ("hummus", "hummus"), ("kiwis", "kiwi"),
]


def main() -> int:
    alias_ok = sum(lookup(v).name == k for v, k in ALIAS_CASES)
    print(f"Name normalisation: {alias_ok}/{len(ALIAS_CASES)} variants map to the right food")
    r = run()
    print(f"\nSimulated: {r['_scans']} scans over 30 households, noisy observations (see module docstring)\n")
    print(f"{'metric':<34}{'latest scan':>12}{'reconciled':>12}")
    rows = [
        ("item F1 (is it there?)", "f1", "{:.3f}"),
        ("items with exact count", "exact", "{:.1%}"),
        ("count error (mean abs)", "mae", "{:.2f}"),
        ("phantom items per scan", "phantoms", "{:.2f}"),
        ("real items missing per scan", "dropped", "{:.2f}"),
        ("presence flips (total)", "presence_flips", "{}"),
    ]
    for label, key, f in rows:
        print(f"{label:<34}{f.format(r['naive'][key]):>12}{f.format(r['reconciled'][key]):>12}")
    print(f"{'presence flips in the truth':<34}{r['_true_flips']:>12}")
    better = r["reconciled"]["f1"] > r["naive"]["f1"] and alias_ok == len(ALIAS_CASES)
    return 0 if better else 1


if __name__ == "__main__":
    raise SystemExit(main())
