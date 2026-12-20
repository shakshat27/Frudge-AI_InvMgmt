"""Operations shared by the API, the CLI and the demo."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .config import Settings
from .foods import LOCATIONS, lookup
from .images import MAX_IMAGES, ImageRejected, normalise
from .planner import days_left, freshness, use_soon
from .reconcile import Event, Item, reconcile
from .store import Store
from .vision import ImageInput, VisionProvider


def now() -> datetime:
    return datetime.now(timezone.utc)


class BadRequest(ValueError):
    pass


def check_location(location: str) -> str:
    if location not in LOCATIONS:
        raise BadRequest(f"location must be one of {', '.join(LOCATIONS)}")
    return location


def scan(
    store: Store,
    provider: VisionProvider,
    settings: Settings,
    uploads: list[bytes],
    location: str,
    at: datetime | None = None,
) -> dict:
    """Run one scan: validate images, ask the provider, reconcile, persist. All or nothing."""
    check_location(location)
    if not uploads:
        raise BadRequest("Send at least one image")
    if len(uploads) > MAX_IMAGES:
        raise BadRequest(f"At most {MAX_IMAGES} images per scan")
    at = at or now()
    images: list[ImageInput] = []
    hashes: list[str] = []
    for raw in uploads:
        try:
            jpeg, sha = normalise(raw)
        except ImageRejected as e:
            raise BadRequest(str(e)) from e
        images.append(ImageInput(jpeg=jpeg, original=raw))
        hashes.append(sha)

    out = provider.detect(images)  # raises VisionError; nothing is stored then

    settings.images_dir.mkdir(parents=True, exist_ok=True)
    for img, sha in zip(images, hashes):
        path = settings.images_dir / f"{sha}.jpg"  # name from content hash, never from the upload
        if not path.exists():
            path.write_bytes(img.jpeg)

    with store.lock:
        current = store.items()
        kept, events = reconcile(
            current, out.detections, location, at, settings.misses_to_remove, settings.confirm_confidence
        )
        scan_id = store.record_scan(
            at, location, out.provider, out.model, hashes, [d.model_dump() for d in out.detections],
            kept, events, out.input_tokens, out.output_tokens,
        )
    return {
        "scan_id": scan_id,
        "provider": out.provider,
        "model": out.model,
        "detections": [d.model_dump() for d in out.detections],
        "events": [e.__dict__ for e in events],
    }


def item_view(i: Item, at: datetime) -> dict:
    food = lookup(i.key)
    return {
        "id": i.id,
        "key": i.key,
        "location": i.location,
        "status": i.status,
        "quantity": i.quantity,
        "stage": i.stage,
        "category": i.category,
        "known_food": food.known,
        "first_seen": i.first_seen.isoformat(),
        "last_seen": i.last_seen.isoformat(),
        "expires_at": i.expires_at.isoformat(),
        "days_left": days_left(i, at),
        "freshness": freshness(i, at),
        "sightings": i.sightings,
    }


def inventory(store: Store, at: datetime | None = None) -> dict:
    at = at or now()
    items = store.items()
    return {
        "at": at.isoformat(),
        "items": [item_view(i, at) for i in items if i.status != "gone"],
        "gone": [item_view(i, at) for i in items if i.status == "gone"],
        "use_soon": [item_view(i, at) for i in use_soon(items, at)],
    }


def correct(store: Store, item_id: int, patch: dict, at: datetime | None = None) -> dict:
    """Manual fixes from the user: quantity, days left, or mark as used up."""
    at = at or now()
    item = store.get_item(item_id)
    if item is None:
        raise KeyError(item_id)
    notes = []
    if patch.get("quantity") is not None:
        q = float(patch["quantity"])
        if not 0 <= q <= 500:
            raise BadRequest("quantity must be between 0 and 500")
        item.quantity = q
        item.history = [q, q]  # the user's count becomes the new baseline
        item.status = "active" if q > 0 else "gone"
        notes.append(f"quantity set to {q:g}")
    if patch.get("days_left") is not None:
        d = float(patch["days_left"])
        if not 0 <= d <= 365:
            raise BadRequest("days_left must be between 0 and 365")
        item.expires_at = at + timedelta(days=d)
        notes.append(f"expires in {d:g} days")
    if patch.get("status") == "gone":
        item.status, item.quantity = "gone", 0
        notes.append("marked used up")
    if not notes:
        raise BadRequest("Nothing to change")
    item.misses = 0
    store.correct_item(item, at, "; ".join(notes))
    return item_view(store.get_item(item_id), at)  # type: ignore[arg-type]


def add_manual(store: Store, name: str, quantity: float, location: str, days: float | None, at: datetime | None = None) -> dict:
    """Add an item by hand (things the camera can't see, like what's in a closed box)."""
    at = at or now()
    check_location(location)
    if not name.strip() or len(name) > 80:
        raise BadRequest("name is required (max 80 characters)")
    if not 0 < quantity <= 500:
        raise BadRequest("quantity must be between 0 and 500")
    food = lookup(name)
    life = days if days is not None else food.shelf_life(location)
    existing = next((i for i in store.items(location) if i.key == food.name), None)
    item = existing or Item(food.name, location, "active", 0, at, at, at, category=food.category)
    item.status = "active"
    item.quantity = (item.quantity if existing and existing.status == "active" else 0) + quantity
    item.history = [item.quantity, item.quantity]
    item.last_seen = at
    if not existing or existing.status == "gone":
        item.first_seen = at
        item.expires_at = at + timedelta(days=life)
    item.misses = 0
    store.correct_item(item, at, f"added {quantity:g} by hand")
    saved = next(i for i in store.items(location) if i.key == food.name)
    return item_view(saved, at)


def events_view(events: list[Event]) -> list[dict]:
    return [e.__dict__ for e in events]
