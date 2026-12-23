"""Food knowledge: canonical names, aliases and rough shelf life."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

Location = str  # "fridge" | "counter"
LOCATIONS = ("fridge", "counter")
STAGES = ("unripe", "ripe", "overripe", "spoiled", "unknown")

# Share of the default shelf life still left when an item is first seen at this stage.
# Fruit that keeps ripening after purchase (bananas, mangoes) is usually bought
# before it's ripe, so "ripe" already means part of its life is used up. Other
# food is bought ripe; only "overripe" or "spoiled" shortens its life. No factor
# is above 1: a model calling something "unripe" must not add days.
RIPENING_FACTOR = {"unripe": 1.0, "ripe": 0.7, "overripe": 0.25, "spoiled": 0.0, "unknown": 1.0}
STAGE_FACTOR = {"unripe": 1.0, "ripe": 1.0, "overripe": 0.3, "spoiled": 0.0, "unknown": 1.0}
# Anything not in the table could be leftovers or cut fruit, so assume it keeps no longer than those.
DEFAULT_SHELF = {"counter": 2, "fridge": 3}
# Food that belongs in the fridge (counter: null), found on the counter: the usual two-hour rule.
OUT_OF_FRIDGE_DAYS = 2 / 24


@dataclass(frozen=True)
class Food:
    name: str
    category: str
    shelf_days: dict[str, float | None]
    known: bool = True
    ripens: bool = False

    def stage_factor(self, stage: str) -> float:
        return (RIPENING_FACTOR if self.ripens else STAGE_FACTOR)[stage]

    def shelf_life(self, location: Location) -> float:
        """Days it keeps in `location`."""
        days = self.shelf_days.get(location)
        if days is None:
            return OUT_OF_FRIDGE_DAYS if location == "counter" else DEFAULT_SHELF[location]
        return days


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


# Words that can be dropped without changing how long the food keeps. Anything
# else stays part of the name: "peanut butter" is not butter, and "boiled egg",
# "half avocado" or "mashed potato" must not inherit the life of the whole, raw food.
FILLER = frozenset("a an the some few several dozen big large small medium little fresh organic loose".split())
# These only drop off when a known food is left: "red apples" are apples, but "orange juice" is not "juice".
HARMLESS = FILLER | frozenset(
    "mini ripe unripe overripe raw whole red green yellow orange white brown black purple pink".split()
)
PREPARED = frozenset(
    "cut sliced half halved chopped diced peeled cooked boiled mashed grated shredded minced leftover leftovers "
    "opened open roasted fried grilled baked".split()
)
_CONTAINER = re.compile(
    r"^(?:\d+ )?(?:carton|bottle|pack|packet|bag|box|bunch|tub|jar|tray|bowl|punnet|dozen|piece|loaf)s? of "
)
_IN_CONTAINER = re.compile(r"(?<=\S) (?:bottle|jar|carton|packet|tub)s?$")  # "ketchup bottle"


def _clean(text: str) -> str:
    # Letters and digits of any script (marks too: Hindi vowel signs are marks), spaces and hyphens.
    kept = "".join(c if c == "-" or unicodedata.category(c)[0] in "LMN" else " " for c in text)
    return re.sub(r"\s+", " ", kept).strip(" -")


def normalize(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold()
    # "apple (green)" -> "apple", but "apple (sliced)" -> "sliced apple": cut food doesn't keep.
    prepared = [w for part in re.findall(r"\(([^)]*)\)", text) for w in _clean(part).split() if w in PREPARED]
    text = _clean(re.sub(r"\([^)]*\)", " ", text))
    text = _IN_CONTAINER.sub("", _CONTAINER.sub("", text))
    text = re.sub(r"^\d+ ?x? (?=\S)", "", text)  # "3 bananas", "2x eggs"
    return " ".join([*prepared, text]).strip()


def _singular(word: str) -> str:
    for suffix, repl in (("ies", "y"), ("oes", "o"), ("ches", "ch"), ("shes", "sh"), ("s", "")):
        if word.endswith(suffix) and len(word) > len(suffix) + 2 and not word.endswith(("ss", "us", "is")):
            return word[: -len(suffix)] + repl
    return word


def lookup(name: str) -> Food:
    """Map a free-text item name to a canonical food. Unknown foods keep their normalised name."""
    foods, aliases = _table()
    words = full = normalize(name).split()
    # Try the full name first, then without leading harmless words: "big red apples" -> "red apples" -> "apples".
    while words:
        text = " ".join(words)
        for c in (text, _singular(text), " ".join(_singular(w) for w in words)):
            if c in aliases:
                return foods[aliases[c]]
        if len(words) == 1 or words[0] not in HARMLESS:
            break
        words = words[1:]
    while len(full) > 1 and full[0] in FILLER:
        full = full[1:]
    canonical = _singular(" ".join(full)) or "unknown item"
    shelf: dict[str, float | None] = dict(DEFAULT_SHELF)
    if PREPARED.intersection(full):
        shelf["counter"] = None
    return Food(canonical, "other", shelf, known=False)


def all_foods() -> list[Food]:
    return list(_table()[0].values())
