"""Synthetic demo images and a scripted week of scans, for the offline provider."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from io import BytesIO

from PIL import Image, ImageDraw, PngImagePlugin

from .vision import DEMO_KEY, Detection, VisionResult

COLORS = {
    "banana": (245, 205, 60), "apple": (200, 40, 50), "orange": (245, 140, 30), "lemon": (240, 230, 90),
    "milk": (240, 240, 245), "egg": (235, 215, 180), "tomato": (220, 50, 40), "cheese": (250, 200, 80),
    "spinach": (40, 120, 50), "yogurt": (230, 235, 240), "bread": (200, 150, 90), "cucumber": (60, 140, 60),
    "onion": (150, 80, 110),
}


def demo_image(items: list[Detection], caption: str) -> bytes:
    """A labelled sketch of the items, with the item list embedded for FakeVision."""
    img = Image.new("RGB", (640, 420), (250, 246, 240))
    d = ImageDraw.Draw(img)
    d.text((16, 12), caption, fill=(60, 60, 60))
    x, y = 30, 50
    for it in items:
        color = COLORS.get(it.name.rstrip("s"), (140, 140, 140))
        n = max(1, round(it.quantity))
        for k in range(min(n, 8)):
            d.ellipse([x + k * 28, y, x + k * 28 + 24, y + 24], fill=color, outline=(80, 80, 80))
        d.text((x + min(n, 8) * 28 + 10, y + 6), f"{it.name} x{it.quantity:g} ({it.stage})", fill=(40, 40, 40))
        y += 38
    info = PngImagePlugin.PngInfo()
    info.add_text(DEMO_KEY, VisionResult(items=items).model_dump_json())
    out = BytesIO()
    img.save(out, "PNG", pnginfo=info)
    return out.getvalue()


def D(name: str, q: float, stage: str = "unknown", conf: float = 0.9, days: int | None = None) -> Detection:
    return Detection(name=name, quantity=q, stage=stage, confidence=conf, days_left=days)


# (day offset, location, what the "model" reports) - noise is deliberate:
# a plural name, a miscount, a low-confidence false positive, a missed item.
WEEK: list[tuple[int, str, list[Detection]]] = [
    (0, "counter", [D("banana", 6, "ripe"), D("apple", 4, "ripe"), D("orange", 3, "ripe")]),
    (0, "fridge", [D("milk", 1), D("eggs", 10), D("tomato", 5, "ripe"), D("cheese slices", 1),
                   D("spinach", 1, "ripe"), D("yogurt", 1)]),
    (1, "counter", [D("bananas", 5, "ripe"), D("apple", 4, "ripe"), D("orange", 4, "ripe", 0.6)]),
    (2, "counter", [D("banana", 4, "ripe"), D("apple", 3, "ripe"), D("orange", 3, "ripe"), D("lemon", 1, "ripe", 0.4)]),
    (3, "fridge", [D("milk", 1), D("egg", 6), D("tomatoes", 4, "ripe"), D("cheese", 1),
                   D("spinach", 1, "overripe"), D("yogurt", 1)]),
    (4, "counter", [D("banana", 3, "overripe"), D("apple", 3, "ripe"), D("orange", 2, "ripe")]),
    (5, "fridge", [D("egg", 4), D("tomato", 3, "ripe"), D("cheese", 1), D("spinach", 1, "overripe"), D("yogurt", 1)]),
    (6, "fridge", [D("egg", 4), D("tomato", 3, "ripe"), D("cheese", 1), D("spinach", 1, "overripe"), D("yogurt", 1)]),
    (6, "counter", [D("banana", 2, "overripe"), D("apple", 3, "ripe"), D("orange", 2, "ripe")]),
]

PAR = {"milk": 1, "egg": 6, "banana": 4, "tomato": 4, "apple": 3}


def run_week(store, provider, settings, end: datetime) -> list[dict]:
    from .service import scan

    start = end - timedelta(days=6, hours=2)
    results = []
    for day, location, items in WEEK:
        at = start + timedelta(days=day, hours=1 if location == "fridge" else 0)
        png = demo_image(items, f"Demo {location}, day {day + 1}")
        results.append(scan(store, provider, settings, [png], location, at=at))
    store.set_par(PAR)
    return results


def image_id(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]
