"""Merge noisy scans into a stable inventory.

A vision model miscounts partly hidden fruit, misses an item behind the milk,
names the same thing "banana" one scan and "bananas" the next, and now and
then sees something that isn't there. Taking each scan at face value would
make the inventory flicker. The rules, applied per location:

* Names are mapped to one canonical food ("bananas", "Banana (ripe)" -> banana).
* Counts add up within a photo. Across the photos of one scan the highest count
  wins, because photos of the same shelf overlap.
* The model's confidence is only ever used to hold an item back: a new item it
  is unsure about stays pending until a second scan sees it, and is dropped if
  the next scan doesn't. A high confidence is not treated as proof of anything.
* An item is marked gone only after it is missing from two scans in a row. An
  item added by hand that no scan has ever seen is left alone.
* Quantity follows the latest scan that saw the item. (Smoothing counts with
  a median of recent scans was tried and lost in the eval: food gets eaten
  often enough that the lag cost more than the jitter it removed.)
* Expiry is set when the item is first seen and scans only ever move it
  earlier. That includes an item that comes back after scans lost sight of it:
  it may have been hidden all along, so it keeps its old date. And food that is
  new in one place takes the date of the same food in the other, in case it was
  moved. Only the user can say it is a new one.
"""

from __future__ import annotations

from collections.abc import Collection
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
    misses: int = 0  # scans in a row that didn't see it; 0 on a gone item means the user removed it
    sightings: int = 1  # 0: added by hand and never seen by a scan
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
    confidence: float | None
    stage: str
    days_left: int | None
    category: str


def _merge(a: Group, b: Group, quantity: float) -> Group:
    """Two reports of one food: the surer confidence, the worst stage, the soonest date."""
    confidences = [c for c in (a.confidence, b.confidence) if c is not None]
    days = [d for d in (a.days_left, b.days_left) if d is not None]
    return Group(
        quantity,
        max(confidences) if confidences else None,
        max(a.stage, b.stage, key=STAGE_ORDER.__getitem__),
        min(days) if days else None,
        a.category,
    )


def group(detections: list[Detection]) -> dict[str, Group]:
    """One photo: one entry per canonical food, quantities add up."""
    out: dict[str, Group] = {}
    for d in detections:
        if d.quantity <= 0:
            continue
        food = lookup(d.name)
        g = Group(d.quantity, d.confidence, d.stage, d.days_left, food.category)
        old = out.get(food.name)
        out[food.name] = _merge(old, g, old.quantity + g.quantity) if old else g
    return out


def group_photos(photos: list[list[Detection]]) -> dict[str, Group]:
    """One scan: the highest count in any single photo, so overlapping photos don't double-count."""
    out: dict[str, Group] = {}
    for detections in photos:
        for key, g in group(detections).items():
            old = out.get(key)
            out[key] = _merge(old, g, max(old.quantity, g.quantity)) if old else g
    return out


def scan_expiry(key: str, location: str, g: Group, at: datetime) -> datetime:
    """When the food would expire going only by what this scan saw."""
    food = lookup(key)
    expires = at + timedelta(days=food.shelf_life(location) * food.stage_factor(g.stage))
    if g.days_left is not None:
        expires = min(expires, at + timedelta(days=g.days_left))
    return expires


def fmt(q: float) -> str:
    return f"{q:g}"


def reconcile(
    items: list[Item],
    photos: list[list[Detection]],
    location: str,
    at: datetime,
    misses_to_remove: int = 2,
    hold_below: float = 0.75,
    skip: Collection[str] = (),
) -> tuple[list[Item], list[Event]]:
    """Apply one scan of `location` (a list of detections per photo).

    Returns every item, gone ones included, and the events. Foods in `skip` are
    left exactly as they are: the user edited them after the photos were taken.
    """
    seen = group_photos(photos)
    events: list[Event] = []
    kept: list[Item] = []
    by_key = {i.key: i for i in items if i.location == location}

    # Dates of the same food in the other place, unless the user said that one is used up.
    elsewhere = {i.key: i.expires_at for i in items if i.location != location and not (i.status == "gone" and i.misses == 0)}

    def first_expiry(key: str, g: Group) -> tuple[datetime, str]:
        own = scan_expiry(key, location, g, at)
        if key in elsewhere and elsewhere[key] < own:
            return elsewhere[key], "kept the earlier date from the other place in case it was moved"
        return own, ""

    def new_status(g: Group) -> str:
        return "pending" if g.confidence is not None and g.confidence < hold_below else "active"

    for item in items:
        kept.append(item)
        if item.location != location or item.key in skip:
            continue
        g = seen.get(item.key)
        if item.status == "gone":
            if g is None:
                continue
            by_user = item.misses == 0
            fresh, moved = first_expiry(item.key, g)
            item.expires_at = fresh if by_user else min(item.expires_at, fresh)
            item.status = new_status(g)
            item.quantity = g.quantity
            item.history = [g.quantity, g.quantity]
            item.first_seen = item.last_seen = at
            item.stage = g.stage
            item.misses, item.sightings = 0, 1
            if item.status == "active":
                note = (moved or "restocked") if by_user else "back; kept the earlier date in case it's the same one"
                events.append(Event("added", item.key, location, f"{fmt(item.quantity)} ({note})"))
            continue

        if g is None:
            if item.sightings == 0:
                continue  # added by hand, never seen: a miss says nothing
            item.misses += 1
            if item.status == "pending" or item.misses >= misses_to_remove:
                if item.status == "active":
                    events.append(Event("removed", item.key, location, "no longer seen"))
                item.status = "gone"
                item.quantity = 0
            continue

        # Seen again.
        item.misses = 0
        item.sightings = max(item.sightings, 1) + 1
        item.last_seen = at
        item.history = (item.history + [g.quantity])[-HISTORY:]
        if item.status == "pending":
            item.status = "active"
            item.quantity = g.quantity
            events.append(Event("added", item.key, location, fmt(item.quantity)))
        elif g.quantity != item.quantity:
            events.append(Event("quantity", item.key, location, f"{fmt(item.quantity)} -> {fmt(g.quantity)}"))
            item.quantity = g.quantity
        if STAGE_ORDER[g.stage] > STAGE_ORDER[item.stage]:
            if item.stage != "unknown":
                events.append(Event("stage", item.key, location, f"{item.stage} -> {g.stage}"))
            item.stage = g.stage
            item.expires_at = min(item.expires_at, scan_expiry(item.key, location, g, at))
        elif g.days_left is not None:
            item.expires_at = min(item.expires_at, at + timedelta(days=g.days_left))

    for key, g in seen.items():
        if key in by_key or key in skip:
            continue
        expires, moved = first_expiry(key, g)
        item = Item(
            key=key,
            location=location,
            status=new_status(g),
            quantity=g.quantity,
            first_seen=at,
            last_seen=at,
            expires_at=expires,
            stage=g.stage,
            category=g.category,
            history=[g.quantity, g.quantity],
        )
        if item.status == "active":
            events.append(Event("added", key, location, fmt(g.quantity) + (f" ({moved})" if moved else "")))
        kept.append(item)

    return kept, events


def naive(photos: list[list[Detection]]) -> dict[str, float]:
    """Baseline for the eval: the inventory is whatever the latest scan saw."""
    return {k: g.quantity for k, g in group_photos(photos).items()}
