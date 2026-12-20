"""Merge noisy scans into a stable inventory.

A vision model miscounts partly hidden fruit, misses an item behind the milk,
names the same thing "banana" one scan and "bananas" the next, and now and
then sees something that isn't there. Taking each scan at face value would
make the inventory flicker. The rules, applied per location:

* Names are mapped to one canonical food ("bananas", "Banana (ripe)" -> banana).
* A new item is confirmed at once if the model is confident (>= 0.75), else it
  stays pending until a second scan also sees it. Pending items that are not
  seen again are dropped silently.
* Quantity follows the latest scan that saw the item. (Smoothing counts with
  a median of recent scans was tried and lost in the eval: food gets eaten
  often enough that the lag cost more than the jitter it removed.)
* An item is marked gone only after it is missing from two scans in a row.
* Expiry is set when the item is first seen (shelf life for the food and
  place, scaled by ripeness) and only ever moves earlier: when the model's own
  days-left estimate is sooner or the item looks riper.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .foods import lookup
from .vision import Detection

STAGE_ORDER = {"unknown": 0, "unripe": 1, "ripe": 2, "overripe": 3, "spoiled": 4}
HISTORY = 3


@dataclass
class Item:
    key: str
    location: str
    status: str  # pending | active | gone
    quantity: float
    first_seen: datetime
    last_seen: datetime
    expires_at: datetime
    stage: str = "unknown"
    category: str = "other"
    history: list[float] = field(default_factory=list)
    misses: int = 0
    sightings: int = 1
    id: int | None = None


@dataclass
class Event:
    kind: str  # added | removed | quantity | stage
    key: str
    location: str
    detail: str


@dataclass
class Group:
    quantity: float
    confidence: float
    stage: str
    days_left: int | None
    category: str


def group(detections: list[Detection]) -> dict[str, Group]:
    """One entry per canonical food; quantities add up, the worst stage wins."""
    out: dict[str, Group] = {}
    for d in detections:
        if d.quantity <= 0:
            continue
        food = lookup(d.name)
        g = out.get(food.name)
        if g is None:
            out[food.name] = Group(d.quantity, d.confidence, d.stage, d.days_left, food.category)
            continue
        g.quantity += d.quantity
        g.confidence = max(g.confidence, d.confidence)
        if STAGE_ORDER[d.stage] > STAGE_ORDER[g.stage]:
            g.stage = d.stage
        if d.days_left is not None:
            g.days_left = d.days_left if g.days_left is None else min(g.days_left, d.days_left)
    return out


def initial_expiry(key: str, location: str, g: Group, at: datetime) -> datetime:
    food = lookup(key)
    days = food.shelf_life(location) * food.stage_factor(g.stage)
    expires = at + timedelta(days=days)
    if g.days_left is not None:
        expires = min(expires, at + timedelta(days=g.days_left))
    return expires


def fmt(q: float) -> str:
    return f"{q:g}"


def reconcile(
    items: list[Item],
    detections: list[Detection],
    location: str,
    at: datetime,
    misses_to_remove: int = 2,
    confirm_confidence: float = 0.75,
) -> tuple[list[Item], list[Event]]:
    """Apply one scan of `location`. Returns the items to keep (incl. gone ones) and events.

    Pending items that are dropped are simply absent from the returned list.
    """
    seen = group(detections)
    events: list[Event] = []
    kept: list[Item] = []
    by_key = {i.key: i for i in items if i.location == location}

    for item in items:
        if item.location != location:
            kept.append(item)
            continue
        g = seen.get(item.key)
        if item.status == "gone":
            if g is None:
                kept.append(item)
                continue
            # Bought again: same row, fresh life.
            item.status = "active" if g.confidence >= confirm_confidence else "pending"
            item.quantity = g.quantity
            item.history = [g.quantity, g.quantity]
            item.first_seen = item.last_seen = at
            item.stage = g.stage
            item.expires_at = initial_expiry(item.key, location, g, at)
            item.misses, item.sightings = 0, 1
            if item.status == "active":
                events.append(Event("added", item.key, location, f"{fmt(item.quantity)} (restocked)"))
            kept.append(item)
            continue

        if g is None:
            item.misses += 1
            if item.status == "pending":
                continue  # one-off sighting: drop it quietly
            if item.misses >= misses_to_remove:
                item.status = "gone"
                item.quantity = 0
                events.append(Event("removed", item.key, location, "used up or taken out"))
            kept.append(item)
            continue

        # Seen again.
        item.misses = 0
        item.sightings += 1
        item.last_seen = at
        item.history = (item.history + [g.quantity])[-HISTORY:]
        if item.status == "pending":
            item.status = "active"
            item.quantity = g.quantity
            events.append(Event("added", item.key, location, fmt(item.quantity)))
        else:
            q = g.quantity
            if q != item.quantity:
                events.append(Event("quantity", item.key, location, f"{fmt(item.quantity)} -> {fmt(q)}"))
                item.quantity = q
        if STAGE_ORDER[g.stage] > STAGE_ORDER[item.stage]:
            if item.stage != "unknown":
                events.append(Event("stage", item.key, location, f"{item.stage} -> {g.stage}"))
            item.stage = g.stage
            food = lookup(item.key)
            sooner = at + timedelta(days=food.shelf_life(location) * food.stage_factor(g.stage))
            item.expires_at = min(item.expires_at, sooner)
        if g.days_left is not None:
            item.expires_at = min(item.expires_at, at + timedelta(days=g.days_left))
        kept.append(item)

    for key, g in seen.items():
        if key in by_key:
            continue
        status = "active" if g.confidence >= confirm_confidence else "pending"
        item = Item(
            key=key,
            location=location,
            status=status,
            quantity=g.quantity,
            first_seen=at,
            last_seen=at,
            expires_at=initial_expiry(key, location, g, at),
            stage=g.stage,
            category=g.category,
            history=[g.quantity, g.quantity],
        )
        if status == "active":
            events.append(Event("added", key, location, fmt(g.quantity)))
        kept.append(item)

    return kept, events


def naive(detections: list[Detection]) -> dict[str, float]:
    """Baseline for the eval: the inventory is whatever the latest scan saw."""
    return {k: g.quantity for k, g in group(detections).items()}
