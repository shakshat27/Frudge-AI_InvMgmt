import pytest
from fastapi.testclient import TestClient

from frudge.api import create_app
from frudge.config import Settings
from frudge.robot import ITEMS, PLACES, Kitchen, LastSeen, Memory, NoMemory, Notebook, evaluate, trial
from frudge.vision import FakeVision


@pytest.fixture
def client(tmp_path):
    s = Settings(FRUDGE_DATA_DIR=tmp_path, FRUDGE_PROVIDER="fake")
    return TestClient(create_app(s, FakeVision()), base_url="http://localhost")


def test_belief_is_always_a_probability():
    m, w = Memory(), Kitchen(1)
    for k in range(200):
        w.wait(1)
        m.wait(1)
        place = list(PLACES)[k % len(PLACES)]
        m.observe(place, w.look(place))
        for b in m.belief.values():
            assert abs(sum(b.values()) - 1) < 1e-9 and min(b.values()) >= 0


def test_doubt_grows_with_time_and_with_an_empty_look():
    m = Memory()
    m.observe("counter", {"milk"})
    assert m.belief["milk"]["counter"] == 1
    m.wait(10)
    later = m.belief["milk"]["counter"]
    assert later < 1
    m.observe("counter", set())
    assert m.belief["milk"]["counter"] < later


def test_it_learns_which_items_move_often():
    m = Memory()
    for k in range(20):
        m.wait(5)
        m.observe("table" if k % 2 else "counter", {"milk"})
        m.observe("pantry", {"rice"})
    assert m.rate("milk") > 3 * m.rate("rice")


def test_every_robot_faces_the_same_kitchen(monkeypatch):
    histories = []
    original = Kitchen.wait

    def spy(self, hours):
        original(self, hours)
        histories[-1].append((round(self.t, 6), tuple(self.where.values())))

    monkeypatch.setattr(Kitchen, "wait", spy)
    for robot in (NoMemory, LastSeen, Notebook, Memory):
        histories.append([])
        trial(robot(), 5, requests=40)
    assert all(h == histories[0] for h in histories)


def test_memory_beats_every_simpler_robot():
    done = {r["robot"]: sum(r["done"]) / len(r["done"]) for r in evaluate(range(200, 212))}
    assert done["memory"] > done["simple rules"] + 5 and done["simple rules"] > done["no memory"]


def test_hiding_something_does_not_tell_the_robot(client):
    before = client.get("/api/robot").json()["items"]["milk"]["belief"]
    hidden = min(before, key=before.get)
    s = client.post("/api/robot/hide", json={"item": "milk", "place": hidden}).json()
    assert s["items"]["milk"]["truth"] == hidden and s["items"]["milk"]["belief"] == before
    r = client.post("/api/robot/fetch", json={"item": "milk"}).json()
    assert r["steps"] and r["without_memory"]["places"]
    if r["ok"]:
        assert r["steps"][-1]["place"] == hidden and r["state"]["items"]["milk"]["belief"][hidden] == 1


def test_robot_api_checks_its_input(client):
    assert client.post("/api/robot/fetch", json={"item": "gold"}).status_code == 404
    assert client.post("/api/robot/hide", json={"item": "milk", "place": "moon"}).status_code == 404
    assert client.post("/api/robot/wait", json={"hours": -1}).status_code == 422
    assert client.post("/api/robot/wait", json={"hours": 6}).json()["hour"] > 0
    assert client.post("/api/robot/new", json={"seed": 3}).json()["seed"] == 3
    assert "Kitchen robot" in client.get("/robot").text
    names = {n for r in client.get("/api/robot").json()["recipes"] for n in r["needs"]}
    assert names and names <= set(ITEMS)
