import sqlite3
import threading
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from frudge.api import create_app
from frudge.demo import demo_image, run_week
from frudge.images import ImageRejected, normalise
from frudge.service import now
from frudge.vision import Detection, FakeVision, VisionError


def png(items, caption="t"):
    return demo_image([Detection(**i) for i in items], caption)


def scan(client, items, location="fridge"):
    return client.post("/api/scans", files=[("files", ("a.png", png(items), "image/png"))], data={"location": location})


def test_scan_builds_inventory(client):
    r = scan(client, [{"name": "eggs", "quantity": 6}, {"name": "milk", "quantity": 1}])
    assert r.status_code == 200, r.text
    assert {e["key"] for e in r.json()["events"]} == {"egg", "milk"}
    inv = client.get("/api/inventory").json()
    assert {i["key"]: i["quantity"] for i in inv["items"]} == {"egg": 6, "milk": 1}


def test_real_photo_is_refused_by_offline_provider_and_nothing_changes(client):
    scan(client, [{"name": "milk", "quantity": 1}])
    buf = BytesIO()
    Image.new("RGB", (50, 50), "red").save(buf, "JPEG")
    for _ in range(2):  # would remove milk if treated as an empty scan
        r = client.post("/api/scans", files=[("files", ("p.jpg", buf.getvalue(), "image/jpeg"))])
        assert r.status_code == 502
        assert "offline demo provider" in r.json()["detail"]
    assert client.get("/api/inventory").json()["items"][0]["status"] == "active"
    assert len(client.get("/api/scans").json()["scans"]) == 1


def test_scan_validation(client):
    assert client.post("/api/scans", files=[("files", ("a.png", png([]), "image/png"))], data={"location": "garage"}).status_code == 400
    four = [("files", (f"{i}.png", png([]), "image/png")) for i in range(4)]
    assert client.post("/api/scans", files=four).status_code == 400
    bad = client.post("/api/scans", files=[("files", ("x.png", b"not an image", "image/png"))])
    assert bad.status_code == 400 and "readable" in bad.json()["detail"]


def test_upload_filename_never_reaches_the_filesystem(client, settings):
    r = client.post(
        "/api/scans", files=[("files", ("../../evil.png", png([{"name": "milk", "quantity": 1}]), "image/png"))]
    )
    assert r.status_code == 200
    names = [p.name for p in settings.images_dir.iterdir()]
    assert len(names) == 1 and len(names[0]) == 64 + 4  # sha256.jpg
    assert not (settings.data_dir.parent / "evil.png").exists()


def test_cross_origin_post_is_blocked(client):
    r = client.post("/api/items", json={"name": "milk", "quantity": 1}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/items", json={"name": "milk", "quantity": 1}, headers={"Origin": "http://127.0.0.1:8000"})
    assert r.status_code == 201


def test_manual_add_and_corrections(client):
    r = client.post("/api/items", json={"name": "Paneer", "quantity": 1, "location": "fridge"})
    item = r.json()
    assert item["key"] == "paneer" and item["days_left"] == pytest.approx(5, abs=0.1)
    r = client.patch(f"/api/items/{item['id']}", json={"quantity": 0.5, "days_left": 2})
    assert r.json()["quantity"] == 0.5 and r.json()["freshness"] == "use soon"
    r = client.patch(f"/api/items/{item['id']}", json={"status": "gone"})
    assert r.json()["status"] == "gone"
    assert client.get("/api/inventory").json()["items"] == []
    assert client.patch("/api/items/999", json={"quantity": 1}).status_code == 404
    assert client.patch(f"/api/items/{item['id']}", json={"quantity": -1}).status_code == 422
    assert client.patch(f"/api/items/{item['id']}", json={}).status_code == 400
    assert any(e["kind"] == "manual" for e in client.get("/api/events").json()["events"])


def test_par_and_shopping(client):
    scan(client, [{"name": "egg", "quantity": 2}])
    r = client.put("/api/par", json={"levels": {"Eggs": 6, "milk": 1}})
    assert r.json()["levels"] == {"egg": 6, "milk": 1}
    shop = {s["key"]: s for s in client.get("/api/shopping").json()["items"]}
    assert shop["egg"]["buy"] == 4 and shop["milk"]["reason"] == "out of stock"
    assert shop["milk"]["url"].startswith("https://www.zeptonow.com/search?query=milk")
    assert client.put("/api/par", json={"levels": {"milk": 0}}).status_code == 400


def test_demo_week_end_to_end(client, settings, store):
    results = run_week(store, FakeVision(), settings, now())
    assert len(results) == 9
    inv = {i["key"]: i for i in client.get("/api/inventory").json()["items"]}
    gone = {i["key"] for i in client.get("/api/inventory").json()["gone"]}
    assert "milk" in gone  # missing from the last two fridge scans
    assert "lemon" not in inv  # low-confidence one-off
    assert inv["banana"]["quantity"] == 2 and inv["banana"]["stage"] == "overripe"
    assert inv["orange"]["quantity"] == 2  # the 0.6-confidence "4" was the latest only once
    recipes = client.get("/api/recipes").json()["recipes"]
    assert recipes and recipes[0]["uses_soon"]
    shop = {s["key"] for s in client.get("/api/shopping").json()["items"]}
    assert {"milk", "banana"} <= shop


def test_index_and_status(client):
    assert "Frudge" in client.get("/").text
    assert client.get("/api/status").json()["provider"] == "fake"


# ---------------------------------------------------------------- images


def test_normalise_strips_metadata_and_downsizes():
    buf = BytesIO()
    img = Image.new("RGB", (3000, 2000), "green")
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    img.save(buf, "JPEG", exif=exif)
    jpeg, sha = normalise(buf.getvalue())
    out = Image.open(BytesIO(jpeg))
    assert max(out.size) == 1280 and not out.getexif()
    assert len(sha) == 64


def test_normalise_rejects_gif_and_garbage():
    buf = BytesIO()
    Image.new("RGB", (10, 10)).save(buf, "GIF")
    with pytest.raises(ImageRejected, match="Unsupported"):
        normalise(buf.getvalue())
    with pytest.raises(ImageRejected):
        normalise(b"")


def test_normalise_rejects_a_damaged_png():
    buf = BytesIO()
    Image.effect_noise((64, 64), 50).save(buf, "PNG")
    raw = bytearray(buf.getvalue())
    raw[len(raw) // 2] ^= 0xFF
    with pytest.raises(ImageRejected, match="readable"):
        normalise(bytes(raw))


# ---------------------------------------------------------------- photos and scans


def by_key(client):
    return {i["key"]: i for i in client.get("/api/inventory").json()["items"]}


def post_photos(client, *photos):
    return client.post("/api/scans", files=[("files", (f"{n}.png", p, "image/png")) for n, p in enumerate(photos)])


def test_overlapping_photos_are_not_double_counted(client):
    a = png([{"name": "eggs", "quantity": 6}, {"name": "milk", "quantity": 1}], "left")
    b = png([{"name": "egg", "quantity": 4}, {"name": "cheese", "quantity": 1}], "right")
    assert post_photos(client, a, b, a).status_code == 200
    assert {k: i["quantity"] for k, i in by_key(client).items()} == {"egg": 6, "milk": 1, "cheese": 1}
    assert len(client.get("/api/scans").json()["scans"][0]["images"]) == 2  # the repeated file is sent once


def test_seeing_nothing_at_all_does_not_empty_the_inventory(client):
    scan(client, [{"name": "milk", "quantity": 1}])
    for _ in range(3):
        r = scan(client, [])
        assert r.status_code == 200 and "left as it was" in r.json()["note"]
    assert by_key(client)["milk"]["misses"] == 0


class Hooked(FakeVision):
    """Runs a callback while the "model" is thinking."""

    hook = staticmethod(lambda: None)

    def detect(self, images):
        self.hook()
        return super().detect(images)


def test_edits_made_during_a_scan_win(settings, store):
    provider = Hooked()
    client = TestClient(create_app(settings, provider, store), base_url="http://127.0.0.1:8000")
    shelf = [{"name": "milk", "quantity": 1}, {"name": "egg", "quantity": 6}]
    scan(client, shelf)
    milk = by_key(client)["milk"]["id"]
    provider.hook = lambda: client.patch(f"/api/items/{milk}", json={"status": "gone"})
    assert scan(client, shelf).status_code == 200
    assert set(by_key(client)) == {"egg"}
    provider.hook = lambda: client.post("/api/items", json={"name": "paneer", "quantity": 2})
    scan(client, [*shelf, {"name": "paneer", "quantity": 9}])
    assert by_key(client)["paneer"]["quantity"] == 2


def test_second_scan_is_refused_while_one_is_running(settings, store):
    provider, started, release = Hooked(), threading.Event(), threading.Event()
    provider.hook = lambda: (started.set(), release.wait(10))
    client = TestClient(create_app(settings, provider, store), base_url="http://127.0.0.1:8000")
    first = threading.Thread(target=scan, args=(client, [{"name": "milk", "quantity": 1}]))
    first.start()
    assert started.wait(10)
    r = scan(client, [{"name": "egg", "quantity": 1}])
    release.set()
    first.join()
    assert r.status_code == 409 and "already running" in r.json()["detail"]
    assert set(by_key(client)) == {"milk"}
    provider.hook = lambda: None
    assert scan(client, [{"name": "egg", "quantity": 1}]).status_code == 200  # released afterwards


def test_failed_scan_changes_nothing_and_frees_the_lock(settings, store):
    provider = Hooked()
    client = TestClient(create_app(settings, provider, store), base_url="http://127.0.0.1:8000")
    scan(client, [{"name": "milk", "quantity": 1}])
    before = client.get("/api/inventory").json()["items"][0]

    def fail():
        raise VisionError("model fell over")

    provider.hook = fail
    for _ in range(3):
        r = scan(client, [{"name": "egg", "quantity": 1}])
        assert r.status_code == 502 and r.json()["detail"] == "model fell over"
    after = client.get("/api/inventory").json()["items"][0]
    assert {**after, "days_left": 0} == {**before, "days_left": 0}
    assert len(client.get("/api/scans").json()["scans"]) == 1


# ---------------------------------------------------------------- corrections by hand


def test_setting_days_clears_spoiled(client):
    scan(client, [{"name": "banana", "quantity": 3, "stage": "spoiled"}])
    item = by_key(client)["banana"]
    assert item["freshness"] == "expired"
    r = client.patch(f"/api/items/{item['id']}", json={"days_left": 5}).json()
    assert r["freshness"] == "fresh" and r["stage"] == "unknown"


def test_adding_again_after_used_up_starts_clean(client):
    scan(client, [{"name": "banana", "quantity": 3, "stage": "spoiled"}])
    client.patch(f"/api/items/{by_key(client)['banana']['id']}", json={"status": "gone"})
    r = client.post("/api/items", json={"name": "banana", "quantity": 6}).json()
    assert (r["stage"], r["freshness"], r["quantity"]) == ("unknown", "fresh", 6)


def test_adding_to_existing_stock_keeps_the_earlier_date(client):
    add = lambda **k: client.post("/api/items", json={"name": "milk", "quantity": 1, **k}).json()  # noqa: E731
    add()
    assert add(days_left=1)["days_left"] == pytest.approx(1, abs=0.1)
    r = add(days_left=9)
    assert r["days_left"] == pytest.approx(1, abs=0.1) and r["quantity"] == 3


def test_new_pack_restarts_the_date(client):
    scan(client, [{"name": "milk", "quantity": 1, "days_left": 0}])
    item = by_key(client)["milk"]
    assert item["freshness"] == "expired"
    r = client.patch(f"/api/items/{item['id']}", json={"new_pack": True}).json()
    assert r["days_left"] == pytest.approx(5, abs=0.1)


def test_hand_added_items_the_camera_never_sees_stay(client):
    client.post("/api/items", json={"name": "paneer", "quantity": 1})
    for _ in range(4):
        scan(client, [{"name": "milk", "quantity": 1}])
    assert "paneer" in by_key(client)


# ---------------------------------------------------------------- requests


def test_bad_numbers_and_names_get_a_readable_4xx(client):
    json_header = {"Content-Type": "application/json"}
    r = client.post("/api/items", content='{"name": "x", "quantity": NaN}', headers=json_header)
    assert r.status_code == 422 and "quantity" in r.json()["detail"]
    assert client.put("/api/par", content='{"levels": {"milk": NaN}}', headers=json_header).status_code == 400
    assert client.post("/api/items", json={"name": "!!!", "quantity": 1}).status_code == 400
    assert client.put("/api/par", json={"levels": {"": 1}}).status_code == 400
    assert "twice" in client.put("/api/par", json={"levels": {"egg": 6, "Eggs": 2}}).json()["detail"]


def test_body_size_must_be_declared_and_small(client):
    assert client.post("/api/items", content=iter([b"{}"])).status_code == 411
    assert client.post("/api/items", content=b"{}", headers={"Content-Length": "abc"}).status_code == 411
    assert client.post("/api/items", content=b" " * 70_000).status_code == 413


@pytest.mark.parametrize(
    "host,ok", [("127.0.0.1:8000", 1), ("localhost:8000", 1), ("[::1]:8000", 1), ("192.168.1.20", 1), ("evil.example", 0), ("", 0)]
)
def test_unknown_host_names_are_refused(client, host, ok):
    assert client.get("/api/inventory", headers={"Host": host}).status_code == (200 if ok else 403)


def test_a_locked_database_reports_the_real_error(store, settings):
    store.conn.execute("PRAGMA busy_timeout = 10")
    other = sqlite3.connect(settings.db_path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        store.set_par({"milk": 1})
    other.close()
    store.set_par({"milk": 1})
    assert store.par() == {"milk": 1}
