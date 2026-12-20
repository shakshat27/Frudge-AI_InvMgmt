"""Food knowledge: canonical names, aliases and rough shelf life."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

Location = str  # "fridge" | "counter"
LOCATIONS = ("fridge", "counter")
STAGES = ("unripe", "ripe", "overripe", "spoiled", "unknown")

# Share of the default shelf life still left when an item is first seen at this stage.
# Fruit that keeps ripening after purchase (bananas, mangoes) is usually bought
# before it's ripe, so "ripe" already means part of its life is used up. Other
# food is bought ripe; only "overripe" or "spoiled" shortens its life.
RIPENING_FACTOR = {"unripe": 1.3, "ripe": 0.7, "overripe": 0.25, "spoiled": 0.0, "unknown": 1.0}
STAGE_FACTOR = {"unripe": 1.0, "ripe": 1.0, "overripe": 0.3, "spoiled": 0.0, "unknown": 1.0}
DEFAULT_SHELF = {"counter": 4, "fridge": 7}


@dataclass(frozen=True)
class Food:
    name: str
    category: str
    shelf_days: dict[str, int | None]
    known: bool = True
    ripens: bool = False

    def stage_factor(self, stage: str) -> float:
        return (RIPENING_FACTOR if self.ripens else STAGE_FACTOR)[stage]

    def shelf_life(self, location: Location) -> int:
        days = self.shelf_days.get(location)
        if days is None:  # not normally kept there; fall back to the other place
            days = next((d for d in self.shelf_days.values() if d is not None), None)
        return days if days is not None else DEFAULT_SHELF[location]


@lru_cache
def _table() -> tuple[dict[str, Food], dict[str, str]]:
    raw = json.loads(resources.files("frudge").joinpath("data/foods.json").read_text(encoding="utf-8"))
    foods: dict[str, Food] = {}
    aliases: dict[str, str] = {}
    for f in raw["foods"]:
        foods[f["name"]] = Food(f["name"], f["category"], f["shelf_days"], ripens=f.get("ripens", False))
        aliases[f["name"]] = f["name"]
        for a in f["aliases"]:
            aliases[a] = f["name"]
    return foods, aliases


def normalize(name: str) -> str:
    text = name.lower().strip()
    text = re.sub(r"\([^)]*\)", " ", text)  # "apple (green)" -> "apple"
    text = re.sub(r"^(?:a|an|the|some|fresh|ripe|whole|half|sliced)\s+", "", text)
    text = re.sub(r"[^a-z0-9 \-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _singular(word: str) -> str:
    for suffix, repl in (("ies", "y"), ("oes", "o"), ("ches", "ch"), ("shes", "sh"), ("s", "")):
        if word.endswith(suffix) and len(word) > len(suffix) + 2 and not word.endswith(("ss", "us", "is")):
            return word[: -len(suffix)] + repl
    return word


def lookup(name: str) -> Food:
    """Map a free-text item name to a canonical food. Unknown foods keep their normalised name."""
    foods, aliases = _table()
    text = normalize(name)
    candidates = [text, _singular(text), " ".join(_singular(w) for w in text.split())]
    # Also try dropping leading adjectives: "big red apples" -> "red apples" -> "apples".
    words = text.split()
    candidates += [" ".join(words[i:]) for i in range(1, len(words))]
    candidates += [_singular(c) for c in candidates[3:]]
    for c in candidates:
        if c in aliases:
            return foods[aliases[c]]
    canonical = _singular(text) or "unknown item"
    return Food(canonical, "other", dict(DEFAULT_SHELF), known=False)


def all_foods() -> list[Food]:
    return list(_table()[0].values())
