"""Use-soon list, recipe ranking and shopping list. Deterministic, offline, free."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from importlib import resources
from urllib.parse import quote_plus

from .reconcile import Item

USE_SOON_DAYS = 2.0


def days_left(item: Item, now: datetime) -> float:
    return round((item.expires_at - now).total_seconds() / 86400, 1)


def freshness(item: Item, now: datetime) -> str:
    d = days_left(item, now)
    if item.stage == "spoiled" or d <= 0:
        return "expired"
    if d <= USE_SOON_DAYS:
        return "use soon"
    return "fresh"


def in_stock(items: list[Item]) -> dict[str, list[Item]]:
    """Active items with quantity, grouped by food across locations."""
    out: dict[str, list[Item]] = {}
    for i in items:
        if i.status == "active" and i.quantity > 0:
            out.setdefault(i.key, []).append(i)
    return out


def use_soon(items: list[Item], now: datetime) -> list[Item]:
    return sorted(
        (i for i in items if i.status == "active" and i.quantity > 0 and freshness(i, now) != "fresh"),
        key=lambda i: i.expires_at,
    )


@dataclass
class Recipe:
    name: str
    needs: list[str]
    optional: list[str]
    minutes: int
    steps: str
    min_optional: int = 0


@lru_cache
def recipes() -> list[Recipe]:
    raw = json.loads(resources.files("frudge").joinpath("data/recipes.json").read_text(encoding="utf-8"))
    return [Recipe(**r) for r in raw["recipes"]]


def suggest(items: list[Item], now: datetime, limit: int = 6) -> list[dict]:
    """Recipes you can make now (or with one thing missing), ranked so food that
    expires soonest gets used first. Expired food is never suggested."""
    stock: dict[str, float] = {}
    for k, group in in_stock(items).items():
        usable = [days_left(i, now) for i in group if freshness(i, now) != "expired"]
        if usable:
            stock[k] = min(usable)
    ranked = []
    for r in recipes():
        have = [n for n in r.needs if n in stock]
        missing = [n for n in r.needs if n not in stock]
        extras = [n for n in r.optional if n in stock]
        if len(missing) > 1 or (not have and not extras):
            continue
        if len(extras) < r.min_optional:
            continue
        used = have + extras
        # Urgency: items with fewer days left weigh more. 1 / (days + 1), clipped at 0 days.
        urgency = sum(1 / (max(stock[n], 0) + 1) for n in used)
        ranked.append(
            {
                "name": r.name,
                "minutes": r.minutes,
                "steps": r.steps,
                "uses": used,
                "missing": missing,
                "uses_soon": [n for n in used if stock[n] <= USE_SOON_DAYS],
                "score": round(urgency + len(used) * 0.1 - len(missing) * 1.0, 3),
            }
        )
    ranked.sort(key=lambda x: (len(x["missing"]), -x["score"], x["minutes"]))
    return ranked[:limit]


def shopping_list(items: list[Item], par: dict[str, float], now: datetime, search_url: str) -> list[dict]:
    """Below-par items, plus anything already expired that you normally keep."""
    stock = in_stock(items)
    out = []
    for key, target in sorted(par.items()):
        group = stock.get(key, [])
        fresh_qty = sum(i.quantity for i in group if freshness(i, now) != "expired")
        if fresh_qty < target:
            out.append(
                {
                    "key": key,
                    "have": fresh_qty,
                    "par": target,
                    "buy": round(target - fresh_qty, 2),
                    "reason": "out of stock" if not group else ("expired" if fresh_qty == 0 else "below par"),
                    "url": search_url.replace("{query}", quote_plus(key)) if search_url else None,
                }
            )
    return out
