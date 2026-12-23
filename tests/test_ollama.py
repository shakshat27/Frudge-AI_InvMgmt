"""The Ollama provider against a mocked HTTP transport. No server, no model."""

import base64
import json
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError
from typer.testing import CliRunner

from frudge.api import create_app
from frudge.cli import app as cli
from frudge.config import Settings
from frudge.vision import RESPONSE_SCHEMA, ImageInput, OllamaVision, VisionError, is_cloud_name, make_provider, ollama_url

IMG = ImageInput(jpeg=b"\xff\xd8one", original=b"")
IMG2 = ImageInput(jpeg=b"\xff\xd8two", original=b"")
BANANA = {"name": "banana", "quantity": 3, "stage": "ripe", "days_left": 2, "confidence": 0.9}


def answer(items, **over):
    content = items if isinstance(items, str) else json.dumps({"items": items})
    return {
        "model": "m", "message": {"role": "assistant", "content": content}, "done": True, "done_reason": "stop",
        "prompt_eval_count": 1500, "eval_count": 80, **over,
    }


class Server:
    """Stands in for Ollama and records what it was sent."""

    def __init__(self, *chats, show=None, show_status=200):
        self.chats = list(chats)
        self.show = show if show is not None else {"capabilities": ["completion", "vision"], "model_info": {"qwen3vl.context_length": 262144}}
        self.show_status = show_status
        self.requests = []

    def __call__(self, request: httpx.Request):
        body = json.loads(request.content)
        self.requests.append((request.url.path, body))
        if request.url.path == "/api/show":
            return httpx.Response(self.show_status, json=self.show)
        reply = self.chats.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    @property
    def chat_bodies(self):
        return [b for p, b in self.requests if p == "/api/chat"]


def ollama(server, model="qwen3-vl:4b-instruct", host="", **kw):
    return OllamaVision(host, model, client=httpx.Client(transport=httpx.MockTransport(server)), **kw)


def test_request_shape_and_parsing():
    server = Server(answer([BANANA]))
    out = ollama(server).detect([IMG])
    assert out.photos[0][0].name == "banana"
    assert (out.provider, out.model, out.input_tokens, out.output_tokens) == ("ollama", "qwen3-vl:4b-instruct", 1500, 80)
    assert [p for p, _ in server.requests] == ["/api/show", "/api/chat"]
    body = server.chat_bodies[0]
    assert body["stream"] is False and body["format"] == RESPONSE_SCHEMA
    assert body["options"]["temperature"] == 0 and body["options"]["num_ctx"] == 8192
    assert body["options"]["num_predict"] < 8192 - 2100
    assert body["truncate"] is False and body["shift"] is False
    assert "think" not in body
    [message] = body["messages"]
    assert message["images"] == [base64.b64encode(IMG.jpeg).decode()] and "food" in message["content"]


def test_one_request_per_photo_and_all_or_nothing():
    server = Server(answer([BANANA]), answer([]))
    out = ollama(server).detect([IMG, IMG2])
    assert [len(p) for p in out.photos] == [1, 0] and out.input_tokens == 3000
    assert [len(b["messages"][0]["images"]) for b in server.chat_bodies] == [1, 1]
    with pytest.raises(VisionError):
        ollama(Server(answer([BANANA]), httpx.Response(500, json={"error": "boom"}))).detect([IMG, IMG2])


def test_thinking_is_switched_off_for_models_that_can():
    server = Server(answer([]), show={"capabilities": ["completion", "vision", "thinking"]})
    ollama(server).detect([IMG])
    assert server.chat_bodies[0]["think"] is False


@pytest.mark.parametrize(
    "reply,match",
    [
        (answer([BANANA], done_reason="length"), "cut off"),
        (answer([BANANA], done_reason="load"), "stopped early"),
        (answer([BANANA], done_reason=None), "stopped early"),
        (answer([BANANA], done=False), "stopped early"),
        (answer([BANANA], prompt_eval_count=8150), "FRUDGE_NUM_CTX"),
        (httpx.Response(400, json={"error": "the prompt is longer than the context length currently available"}), "FRUDGE_NUM_CTX"),
        (httpx.Response(413, json={"error": "too long"}), "FRUDGE_NUM_CTX"),
        (answer("nope"), "unusable"),
        (answer(""), "unusable"),
        (answer('{"items": [{"name": "egg"}]}'), "unusable"),
        (answer([{**BANANA, "quantity": -2}]), "unusable"),
        (answer([{**BANANA, "name": f"food {n}"} for n in range(61)]), "unusable"),
        (answer([{**BANANA, "quantity": 1}] * 60), "repeating itself"),
        ({"done": True, "done_reason": "stop"}, "unusable"),
        (httpx.Response(500, json={"error": "model runner has unexpectedly stopped"}), "500.*unexpectedly stopped"),
        (httpx.Response(200, text="<html>router login</html>"), "OLLAMA_HOST"),
        (httpx.Response(200, json={"error": "went wrong"}), "went wrong"),
        (httpx.ConnectError("refused"), "ollama serve"),
        (httpx.ReadTimeout("slow"), "FRUDGE_TIMEOUT"),
        (httpx.ReadError("reset"), "failed"),
    ],
)
def test_failures_are_loud(reply, match):
    with pytest.raises(VisionError, match=match):
        ollama(Server(reply)).detect([IMG])


def test_overflow_is_measured_against_what_the_model_supports():
    show = {"capabilities": ["vision"], "model_info": {"llava.context_length": 2048, "llava.block_count": 32}}
    with pytest.raises(VisionError, match="context window"):
        ollama(Server(answer([BANANA], prompt_eval_count=2000), show=show)).detect([IMG])


def test_impossible_guesses_are_dropped_and_repeats_collapse():
    items = [{**BANANA, "confidence": 95, "days_left": 9999}, {**BANANA, "name": "milk", "days_left": -1}, *[BANANA] * 20]
    odd, milk, banana = ollama(Server(answer(items))).detect([IMG]).photos[0]
    assert (odd.confidence, odd.days_left) == (None, None)
    assert milk.days_left == 0  # "already past" stays the cautious reading
    assert banana.quantity == 3


def test_items_listed_one_by_one_are_all_counted():
    photo = ollama(Server(answer([{**BANANA, "quantity": 1}] * 3))).detect([IMG]).photos[0]
    assert sum(d.quantity for d in photo) == 3


# ---------------------------------------------------------------- before a photo is sent


@pytest.mark.parametrize(
    "server,match",
    [
        (Server(show={"error": "model 'x' not found"}, show_status=404), "ollama pull qwen3-vl:4b-instruct"),
        (Server(show={"capabilities": ["completion"]}), "able to read images"),
        (Server(show={}), "able to read images"),
        (Server(show={"capabilities": ["vision"], "remote_host": "https://ollama.com:443", "remote_model": "big"}), "photos would leave"),
    ],
)
def test_unusable_models_never_get_a_photo(server, match):
    with pytest.raises(VisionError, match=match):
        ollama(server).detect([IMG])
    assert server.chat_bodies == []


@pytest.mark.parametrize(
    "model,host", [("qwen3-vl:235b-cloud", ""), ("glm-5.4:cloud", ""), ("X:CLOUD", ""), ("qwen3-vl:4b", "https://ollama.com")]
)
def test_cloud_needs_an_explicit_yes(model, host):
    server = Server(answer([]))
    with pytest.raises(VisionError, match="FRUDGE_ALLOW_CLOUD"):
        ollama(server, model, host).detect([IMG])
    assert server.requests == []  # not even the model name goes out
    ollama(server, model, host, allow_cloud=True).detect([IMG])


def test_cloud_names():
    assert not any(is_cloud_name(m) for m in ("qwen3-vl:4b-instruct", "cloud", "cloudy:4b", "host:5000/cloud", "me/cloud:latest"))


@pytest.mark.parametrize(
    "host,url",
    [
        ("", "http://127.0.0.1:11434"), ("127.0.0.1", "http://127.0.0.1:11434"), ("localhost:1234", "http://localhost:1234"),
        ("0.0.0.0", "http://127.0.0.1:11434"), ("0.0.0.0:9000", "http://127.0.0.1:9000"), (":9000", "http://127.0.0.1:9000"),
        ("http://box", "http://box:80"), ("https://box/ollama/", "https://box:443/ollama"), ("::1", "http://[::1]:11434"),
        ("[::]:9000", "http://[::1]:9000"), (" 'http://127.0.0.1:11434/' ", "http://127.0.0.1:11434"),
        ("ollama.com", "https://ollama.com:443"),
    ],
)
def test_ollama_host_forms(host, url):
    assert ollama_url(host) == url


@pytest.mark.parametrize("host", ["ftp://box", "box:port", "http://user:pw@box"])
def test_bad_ollama_host(host):
    with pytest.raises(VisionError, match="OLLAMA_HOST"):
        ollama_url(host)


# ---------------------------------------------------------------- settings and the app


def test_settings(monkeypatch):
    p = make_provider(Settings())
    assert (p.name, p.model, p.base, p.num_ctx, p.timeout) == ("ollama", "qwen3-vl:4b-instruct", "http://127.0.0.1:11434", 8192, 600)
    assert not p.allow_cloud and not p.client.trust_env
    for k, v in {"OLLAMA_HOST": "0.0.0.0:5", "FRUDGE_MODEL": "m:1", "FRUDGE_NUM_CTX": "4096", "FRUDGE_TIMEOUT": "9", "FRUDGE_ALLOW_CLOUD": "true"}.items():
        monkeypatch.setenv(k, v)
    p = make_provider(Settings())
    assert (p.model, p.base, p.num_ctx, p.timeout, p.allow_cloud) == ("m:1", "http://127.0.0.1:5", 4096, 9, True)
    monkeypatch.setenv("FRUDGE_PROVIDER", "something-else")
    with pytest.raises(ValidationError, match="'ollama' or 'fake'"):
        Settings()


def app_client(settings, store, server):
    return TestClient(create_app(settings, ollama(server), store), base_url="http://127.0.0.1:8000")


def photo():
    buf = BytesIO()
    Image.new("RGB", (640, 480), "red").save(buf, "JPEG")
    return [("files", ("p.jpg", buf.getvalue(), "image/jpeg"))]


def test_status_follows_the_server(settings, store):
    server = Server()
    client = app_client(settings, store, server)
    s = client.get("/api/status").json()
    assert (s["provider"], s["model"], s["ready"], s["reachable"]) == ("ollama", "qwen3-vl:4b-instruct", True, True)
    server.show, server.show_status = {"error": "model not found"}, 404
    s = client.get("/api/status").json()
    assert (s["ready"], s["reachable"]) == (False, True) and "ollama pull" in s["problem"]


def test_status_when_ollama_is_down(settings, store):
    def down(_request):
        raise httpx.ConnectError("refused")

    s = app_client(settings, store, down).get("/api/status").json()
    assert (s["ready"], s["reachable"]) == (False, False) and "Can't reach Ollama" in s["problem"]


def test_bad_settings_show_up_in_the_app_instead_of_crashing_it(settings, store):
    settings.provider, settings.ollama_host = "ollama", "ftp://box"
    client = TestClient(create_app(settings, store=store), base_url="http://127.0.0.1:8000")
    assert "OLLAMA_HOST" in client.get("/api/status").json()["problem"]
    assert client.post("/api/scans", files=photo()).status_code == 503


def test_failed_model_answers_never_touch_the_inventory(settings, store):
    bad = [answer("nope"), answer([], done_reason="length"), httpx.ReadTimeout("slow"), httpx.Response(500, json={"error": "x"})]
    client = app_client(settings, store, Server(answer([BANANA]), *bad))
    assert client.post("/api/scans", files=photo()).status_code == 200
    before = store.items()
    for _ in bad:
        r = client.post("/api/scans", files=photo())
        assert r.status_code == 502 and r.json()["detail"]
    assert store.items() == before and len(store.scans()) == 1


def test_a_bad_setting_is_reported_without_its_value(monkeypatch):
    monkeypatch.setenv("FRUDGE_PROVIDER", "old-provider")
    r = CliRunner().invoke(cli, ["serve"])
    assert r.exit_code == 1
    assert "FRUDGE_PROVIDER" in r.output and "'ollama' or 'fake'" in r.output and "old-provider" not in r.output
