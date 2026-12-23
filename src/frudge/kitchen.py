"""The live kitchen behind /robot: hide things, let hours pass, and watch the robot search from memory."""

from __future__ import annotations

import copy
import random
import threading

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .planner import recipes
from .robot import ITEMS, PLACES, START, Kitchen, Memory, NoMemory, fetch

BUDGET = 120.0


class Item(BaseModel):
    item: str


class Move(Item):
    place: str


class Hours(BaseModel):
    hours: float = Field(gt=0, le=72, allow_inf_nan=False)


class New(BaseModel):
    seed: int = Field(7, ge=0, le=10**6)


class Live:
    def __init__(self, seed: int = 7):
        self.world, self.mem, self.seed = Kitchen(seed), Memory(), seed
        rng = random.Random(f"warm/{seed}")
        for _ in range(60):  # a few days of ordinary errands, so there is something to remember
            h = rng.expovariate(1 / 1.5)
            self.world.wait(h)
            self.mem.wait(h)
            fetch(self.world, self.mem, rng.choice(ITEMS), START, 45)

    def state(self) -> dict:
        return {
            "hour": round(self.world.t, 1), "seed": self.seed,
            "places": {p: {"x": x, "y": y} for p, (x, y, _) in PLACES.items()}, "start": START,
            "items": {i: {"truth": self.world.where[i], "belief": {p: round(v, 4) for p, v in self.mem.belief[i].items()},
                          "seen": round(self.world.t - self.mem.last[i][1], 1) if i in self.mem.last else None}
                      for i in ITEMS},
            "recipes": [{"name": r.name, "needs": list(r.needs)} for r in recipes() if set(r.needs) <= set(ITEMS)],
        }

    def fetch(self, item: str) -> dict:
        rival_world = copy.deepcopy(self.world)
        ok2, sec2, tried2 = fetch(rival_world, NoMemory(), item, START, BUDGET)
        steps, belief = [], []
        mem, world = self.mem, self.world

        class Watch:  # records what the memory believed before each look
            def next_place(self, *a):
                belief.append({p: round(v, 4) for p, v in mem.belief[item].items()})
                return mem.next_place(*a)

            def observe(self, place, found):
                mem.observe(place, found)
                steps.append({"place": place, "found": item in found,
                              "overlooked": world.where[item] == place and item not in found, "saw": sorted(found), "belief": belief[-1]})

        ok, sec, _ = fetch(self.world, Watch(), item, START, BUDGET)
        return {"item": item, "ok": ok, "seconds": round(sec), "steps": steps,
                "without_memory": {"ok": ok2, "seconds": round(sec2), "places": tried2}}


def make_router() -> APIRouter:
    r, lock = APIRouter(prefix="/api/robot"), threading.Lock()
    box: dict[str, Live] = {}

    def live() -> Live:
        if "k" not in box:
            box["k"] = Live()
        return box["k"]

    def known(item: str) -> str:
        if item not in ITEMS:
            raise HTTPException(404, "The robot doesn't know that item")
        return item

    @r.get("")
    def state():
        with lock:
            return live().state()

    @r.post("/fetch")
    def do_fetch(body: Item):
        with lock:
            return {**live().fetch(known(body.item)), "state": live().state()}

    @r.post("/hide")
    def hide(body: Move):
        if body.place not in PLACES:
            raise HTTPException(404, "No such place")
        with lock:
            live().world.where[known(body.item)] = body.place  # the memory is not told
            return live().state()

    @r.post("/wait")
    def wait(body: Hours):
        with lock:
            live().world.wait(body.hours)
            live().mem.wait(body.hours)
            return live().state()

    @r.post("/new")
    def new(body: New):
        with lock:
            box["k"] = Live(body.seed)
            return live().state()

    return r
