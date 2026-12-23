"""Operations shared by the API, the CLI and the demo."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .config import Settings
from .foods import LOCATIONS, lookup, normalize
from .images import MAX_IMAGES, ImageRejected, normalise
from .planner import days_left, freshness, use_soon
from .reconcile import Event, Item, group_photos, reconcile
from .store import Store
from .vision import ImageInput, VisionProvider


def now() -> datetime:
    return datetime.now(timezone.utc)


class BadRequest(ValueError):
    pass


class Busy(Exception):
    """Another scan is still running."""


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
    """Run one scan: validate images, ask the provider, reconcile, persist. All or nothing.

    One scan at a time: a local model can't serve two anyway, and answers that
    arrive out of order would put an older view of the shelf on top of a newer one.
    """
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
        if sha not in hashes:  # the same file twice adds nothing
            images.append(ImageInput(jpeg=jpeg, original=raw))
            hashes.append(sha)

    if not store.scan_lock.acquire(blocking=False):
        raise Busy("A scan is already running. Wait for it to finish.")
    try:
        return _scan(store, provider, settings, images, hashes, location, at)
    finally:
        store.scan_lock.release()


def _scan(
    store: Store, provider: VisionProvider, settings: Settings,
    images: list[ImageInput], hashes: list[str], location: str, at: datetime,
) -> dict:
    before = store.last_event_id()
    out = provider.detect(images)  # raises VisionError; nothing is stored then
    detections = [d.model_dump() for photo in out.photos for d in photo]
    note = None

    settings.images_dir.mkdir(parents=True, exist_ok=True)
    for img, sha in zip(images, hashes):
        path = settings.images_dir / f"{sha}.jpg"  # name from content hash, never from the upload
        if not path.exists():
            path.write_bytes(img.jpeg)

    with store.lock:
        current = store.items()
        if not group_photos(out.photos) and any(i.location == location and i.status == "active" for i in current):
            # Far more likely a bad photo or a model that gave up than everything eaten at once.
            kept, events = current, []
            note = "No food was recognised, so the inventory was left as it was. Mark items as used up if the shelf is empty."
        else:
            kept, events = reconcile(
                current, out.photos, location, at, settings.misses_to_remove, settings.hold_below,
                skip=store.edited_since(before, location),
            )
        scan_id = store.record_scan(
            at, location, out.provider, out.model, hashes, detections,
            kept, events, out.input_tokens, out.output_tokens,
        )
    return {
        "scan_id": scan_id,
        "provider": out.provider,
        "model": out.model,
        "detections": detections,
        "events": [e.__dict__ for e in events],
        "note": note,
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
        "misses": i.misses,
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
    """Manual fixes from the user: quantity, days left, used up, or replaced by a new one."""
    at = at or now()
    with store.lock:  # read and write as one step, or a scan finishing in between is lost
        item = store.get_item(item_id)
        if item is None:
            raise KeyError(item_id)
        was_gone = item.status == "gone"
        notes = []
        if patch.get("quantity") is not None:
            q = float(patch["quantity"])
            if not 0 <= q <= 500:
                raise BadRequest("quantity must be between 0 and 500")
            item.quantity = q
            item.history = [q, q]  # the user's count becomes the new baseline
            item.status = "active" if q > 0 else "gone"
            notes.append(f"quantity set to {q:g}")
        if patch.get("new_pack"):
            # Scans never move a date later; the user can, by saying this is not the old one.
            item.first_seen, item.stage = at, "unknown"
            item.expires_at = at + timedelta(days=lookup(item.key).shelf_life(item.location))
            notes.append("replaced by a new one")
        if patch.get("days_left") is not None:
            d = float(patch["days_left"])
            if not 0 <= d <= 365:
                raise BadRequest("days_left must be between 0 and 365")
            item.expires_at = at + timedelta(days=d)
            if d > 0 and item.stage == "spoiled":
                item.stage = "unknown"  # or it would still show as expired
            notes.append(f"expires in {d:g} days")
        if patch.get("status") == "gone":
            item.status, item.quantity = "gone", 0
            notes.append("marked used up")
        if not notes:
            raise BadRequest("Nothing to change")
        if item.status == "pending":
            item.status = "active"  # editing it confirms it is there
        if item.status != "gone" or not was_gone or patch.get("status") == "gone":
            item.misses = 0
        store.correct_item(item, at, "; ".join(notes))
        return item_view(store.get_item(item_id), at)  # type: ignore[arg-type]


def add_manual(store: Store, name: str, quantity: float, location: str, days: float | None, at: datetime | None = None) -> dict:
    """Add an item by hand (things the camera can't see, like what's in a closed box)."""
    at = at or now()
    check_location(location)
    if not normalize(name) or len(name) > 80:
        raise BadRequest("name is required (max 80 characters)")
    if not 0 < quantity <= 500:
        raise BadRequest("quantity must be between 0 and 500")
    food = lookup(name)
    expires = at + timedelta(days=days if days is not None else food.shelf_life(location))
    with store.lock:
        item = next((i for i in store.items(location) if i.key == food.name), None)
        if item is None or item.status == "gone":
            row_id = item.id if item else None
            item = Item(food.name, location, "active", 0, at, at, expires, category=food.category, sightings=0, id=row_id)
        else:
            # Old and new share one row, so the row keeps the earlier of the two dates.
            item.expires_at = min(item.expires_at, expires)
            if item.status == "pending":
                item.status, item.quantity = "active", 0
        item.quantity = min(item.quantity + quantity, 500)
        item.history = [item.quantity, item.quantity]
        item.last_seen = at
        item.misses = 0
        store.correct_item(item, at, f"added {quantity:g} by hand")
        saved = next(i for i in store.items(location) if i.key == food.name)
    return item_view(saved, at)


def events_view(events: list[Event]) -> list[dict]:
    return [e.__dict__ for e in events]
