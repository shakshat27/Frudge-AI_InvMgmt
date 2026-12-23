"""A simulated kitchen robot that remembers where things are, and how sure it should be.

People keep moving things. The robot sees only the place it has just walked to and opened, and it sometimes
overlooks an item that is there. It is asked to fetch items against the clock. ``Memory`` keeps, for each item, a
probability for every place. That belief fades as time passes, drops where the robot looked and saw nothing, and
learns from experience where each item tends to be and how often it moves.

The memory is never told how the simulated people behave: those numbers live in ``Kitchen`` only.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

# name: (x, y) in metres, seconds to open and look inside
PLACES: dict[str, tuple[float, float, float]] = {
    "fridge top": (0.0, 0.0, 6), "fridge door": (0.0, 0.0, 5), "fridge drawer": (0.0, 0.0, 9), "counter": (2.0, 0.0, 3),
    "sink": (3.5, 0.0, 3), "stove": (5.0, 0.0, 3), "upper cupboard": (2.0, 0.4, 8), "lower cupboard": (3.5, 0.4, 9),
    "pantry": (6.0, 3.0, 12), "table": (3.0, 4.0, 3), "island": (3.0, 2.0, 3), "fruit bowl": (1.0, 3.0, 2),
}
ITEMS = ("milk", "egg", "butter", "cheese", "tomato", "onion", "spinach", "apple", "banana", "lemon", "bread", "rice",
         "yogurt", "carrot", "pepper", "potato")
SPEED = 0.5  # metres per second
P_MISS = 0.15  # the robot's own, known, chance of overlooking an item that is there
START = (3.0, 1.2)


def travel(a: tuple[float, float], place: str) -> float:
    x, y, look = PLACES[place]
    return math.dist(a, (x, y)) / SPEED + look


class Kitchen:
    """The truth, hidden from the robot: where things are and how people move them."""

    def __init__(self, seed: int, restless: float = 1.0):
        self.rng = r = random.Random(f"kitchen/{seed}")
        names = list(PLACES)
        self.habits: dict[str, dict[str, float]] = {}
        self.rate: dict[str, float] = {}  # moves per hour
        for item in ITEMS:
            spots = r.sample(names, 4)
            self.habits[item] = dict(zip(spots, (0.55, 0.25, 0.14, 0.06)))
            self.rate[item] = restless * r.choice((0.02, 0.08, 0.3))
        self.where = {i: self._draw(i) for i in ITEMS}
        self.t = 0.0  # hours

    def _draw(self, item: str) -> str:
        h = self.habits[item]
        return self.rng.choices(list(h), h.values())[0]

    def wait(self, hours: float) -> None:
        self.t += hours
        for i in ITEMS:
            if self.rng.random() < 1 - math.exp(-self.rate[i] * hours):
                self.where[i] = self._draw(i)

    def look(self, place: str) -> set[str]:
        return {i for i, p in self.where.items() if p == place and self.rng.random() >= P_MISS}


@dataclass
class Memory:
    prior_moves: float = 1.0  # starting guess: this many moves ...
    prior_hours: float = 12.0  # ... in this many hours
    spread: float = 0.15  # weight given to every place before anything has been seen there
    belief: dict[str, dict[str, float]] = field(default_factory=dict)
    seen: dict[str, dict[str, float]] = field(default_factory=dict)  # visits on which each item was found per place
    last: dict[str, tuple[str, float]] = field(default_factory=dict)  # item: place and hour of the last sighting
    moves: dict[str, float] = field(default_factory=dict)
    hours: dict[str, float] = field(default_factory=dict)
    t: float = 0.0
    name: str = "memory"

    def __post_init__(self):
        for i in ITEMS:
            self.belief[i] = dict.fromkeys(PLACES, 1 / len(PLACES))
            self.seen[i] = dict.fromkeys(PLACES, 0.0)

    def usual(self, item: str) -> dict[str, float]:
        w = {p: n + self.spread for p, n in self.seen[item].items()}
        total = sum(w.values())
        return {p: x / total for p, x in w.items()}

    def rate(self, item: str) -> float:
        return (self.moves.get(item, 0) + self.prior_moves) / (self.hours.get(item, 0) + self.prior_hours)

    def wait(self, hours: float) -> None:
        self.t += hours
        for i, b in self.belief.items():
            moved, usual = 1 - math.exp(-self.rate(i) * hours), self.usual(i)
            for p in b:
                b[p] = (1 - moved) * b[p] + moved * usual[p]

    def observe(self, place: str, found: set[str]) -> None:
        for i, b in self.belief.items():
            if i in found:
                old = self.last.get(i)
                if old is None or old[0] != place or self.t > old[1]:
                    if old is not None:
                        self.hours[i] = self.hours.get(i, 0) + self.t - old[1]
                        self.moves[i] = self.moves.get(i, 0) + (old[0] != place)
                    self.seen[i][place] += 1
                self.last[i] = (place, self.t)
                for p in b:
                    b[p] = float(p == place)
            else:
                b[place] *= P_MISS
                total = sum(b.values()) or 1.0
                for p in b:
                    b[p] /= total

    def next_place(self, item: str, at: tuple[float, float], tried: list[str]) -> str:
        """Most probability per second: the best greedy order for a search with travel costs."""
        return max(PLACES, key=lambda p: self.belief[item][p] / travel(at, p))


class NoMemory:
    """Searches the nearest place it hasn't tried yet, every time from scratch."""
    name = "no memory"

    def wait(self, hours: float) -> None: ...
    def observe(self, place: str, found: set[str]) -> None: ...

    def next_place(self, item: str, at: tuple[float, float], tried: list[str]) -> str:
        fresh = [p for p in PLACES if tried.count(p) == min(tried.count(q) for q in PLACES)]
        return min(fresh, key=lambda p: travel(at, p))


class LastSeen(NoMemory):
    """Goes to where it last saw the item, then searches like NoMemory."""
    name = "last seen"

    def __init__(self):
        self.last: dict[str, str] = {}

    def observe(self, place: str, found: set[str]) -> None:
        for i in found:
            self.last[i] = place

    def next_place(self, item: str, at: tuple[float, float], tried: list[str]) -> str:
        p = self.last.get(item)
        return p if p and p not in tried else super().next_place(item, at, tried)


class Notebook(NoMemory):
    """The strongest simple rules found: go where it was last seen unless that turned out empty, then the usual
    places not yet found empty since the item last turned up, best chance per second first."""
    name = "simple rules"

    def __init__(self):
        self.last: dict[str, str] = {}
        self.empty: dict[str, set[str]] = {i: set() for i in ITEMS}
        self.seen = {i: dict.fromkeys(PLACES, 0.3) for i in ITEMS}

    def observe(self, place: str, found: set[str]) -> None:
        for i in ITEMS:
            if i in found:
                self.last[i] = place
                self.empty[i].clear()
                self.seen[i][place] += 1
            else:
                self.empty[i].add(place)
                if self.last.get(i) == place:
                    del self.last[i]

    def next_place(self, item: str, at: tuple[float, float], tried: list[str]) -> str:
        if item in self.last:
            return self.last[item]
        fresh = [p for p in PLACES if p not in self.empty[item]]
        if not fresh:
            self.empty[item].clear()
            fresh = [p for p in PLACES if p not in tried] or list(PLACES)
        return max(fresh, key=lambda p: self.seen[item][p] / travel(at, p))


@dataclass
class Score:
    asked: int = 0
    done: int = 0
    seconds: float = 0.0
    looks: int = 0


def fetch(world: Kitchen, mem, item: str, at: tuple[float, float], budget: float) -> tuple[bool, float, list[str]]:
    used, tried = 0.0, []
    while True:
        p = mem.next_place(item, at, tried)
        cost = travel(at, p)
        if used + cost > budget:
            return False, budget, tried
        used += cost
        at = PLACES[p][:2]
        tried.append(p)
        found = world.look(p)
        mem.observe(p, found)
        if item in found:
            return True, used, tried


def trial(mem, seed: int, requests: int = 120, budget: float = 45.0, gap: float = 1.5, restless: float = 1.0) -> Score:
    """The same kitchen, moves and requests for every memory with the same seed."""
    world, ask, s = Kitchen(seed, restless), random.Random(f"ask/{seed}"), Score()
    people = random.Random(f"people/{seed}")
    for _ in range(requests):
        hours = ask.expovariate(1 / gap)
        world.rng = random.Random(people.random())  # looking more often must not change what people do
        world.wait(hours)
        mem.wait(hours)
        ok, sec, tried = fetch(world, mem, ask.choice(ITEMS), START, budget)
        s.asked += 1
        s.done += ok
        s.seconds += sec
        s.looks += len(tried)
    return s


ROBOTS = (NoMemory, LastSeen, Notebook, Memory)


def evaluate(seeds: range = range(100, 150), **conditions) -> list[dict]:
    """Every robot in the same kitchens. Seeds 0 to 29 were used while building it; these were not."""
    out = []
    for make in ROBOTS:
        r = [trial(make(), s, **conditions) for s in seeds]
        out.append({"robot": make.name, "done": [100 * x.done / x.asked for x in r],
                    "seconds": sum(x.seconds for x in r) / sum(x.asked for x in r)})
    return out


def main() -> int:
    from statistics import mean, stdev

    ok = True
    for title, k in (("45 s per item", {}), ("30 s", {"budget": 30.0}), ("60 s", {"budget": 60.0}),
                     ("people move things 4x more", {"restless": 4.0}), ("4x less", {"restless": 0.25})):
        rows = evaluate(**k)
        gain = [a - b for a, b in zip(rows[3]["done"], rows[2]["done"])]
        margin = 1.96 * stdev(gain) / len(gain) ** 0.5
        ok &= mean(gain) - margin > 0
        print(f"{title:28}" + "  ".join(f"{r['robot']} {mean(r['done']):.1f}%" for r in rows)
              + f"  | memory vs simple rules +{mean(gain):.1f} +- {margin:.1f} points")
    return 0 if ok else 1
