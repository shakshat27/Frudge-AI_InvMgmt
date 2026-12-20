import json
from io import BytesIO

import httpx
import pytest
from PIL import Image

from frudge.config import Settings
from frudge.demo import demo_image, run_week
from frudge.images import ImageRejected, normalise
from frudge.service import now
from frudge.vision import Detection, FakeVision, GeminiVision, ImageInput, VisionError, make_provider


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


# ---------------------------------------------------------------- providers


def test_offline_unless_explicitly_gemini(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FRUDGE_PROVIDER", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    assert make_provider(Settings()).name == "fake"
    monkeypatch.setenv("FRUDGE_PROVIDER", "gemini")
    assert make_provider(Settings()).name == "gemini"
    monkeypatch.delenv("GOOGLE_API_KEY")
    with pytest.raises(VisionError):
        make_provider(Settings())


def gemini(handler, model="gemini-3.5-flash-lite"):
    return GeminiVision("test-key", model, client=httpx.Client(transport=httpx.MockTransport(handler)))


def answer(items, finish="STOP"):
    return {
        "candidates": [{"finishReason": finish, "content": {"parts": [{"text": json.dumps({"items": items})}]}}],
        "usageMetadata": {"promptTokenCount": 1200, "candidatesTokenCount": 80, "thoughtsTokenCount": 40},
    }


IMG = ImageInput(jpeg=b"\xff\xd8jpeg", original=b"")


def test_gemini_request_shape_and_parsing():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers["x-goog-api-key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=answer([{"name": "banana", "quantity": 3, "stage": "ripe", "days_left": 2, "confidence": 0.9}]))

    out = gemini(handler).detect([IMG])
    assert out.detections[0].name == "banana" and out.output_tokens == 120
    assert seen["url"].endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert seen["key"] == "test-key"
    gc = seen["body"]["generationConfig"]
    assert gc["responseFormat"]["text"]["mimeType"] == "APPLICATION_JSON"
    assert gc["thinkingConfig"] == {"thinkingLevel": "low"}
    parts = seen["body"]["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mimeType"] == "image/jpeg" and "food item" in parts[-1]["text"]


@pytest.mark.parametrize(
    "response,match",
    [
        (httpx.Response(200, json=answer([], finish="MAX_TOKENS")), "stopped early"),
        (httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "nope"}]}}]}), "unusable"),
        (httpx.Response(200, json=answer([{"name": "x", "quantity": -2, "stage": "ripe", "days_left": None, "confidence": 1}])), "unusable"),
        (httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}), "blocked"),
        (httpx.Response(429, text="quota"), "429"),
    ],
)
def test_gemini_failures_are_loud(response, match):
    with pytest.raises(VisionError, match=match):
        gemini(lambda r: response).detect([IMG])


def test_gemini_bad_model_id():
    with pytest.raises(VisionError):
        GeminiVision("k", "../x?y")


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
