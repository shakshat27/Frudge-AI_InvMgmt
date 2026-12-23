"""Turn photos into item detections: a vision model on an Ollama server, or an offline fake."""

from __future__ import annotations

import base64
import json
import math
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from .foods import STAGES

Stage = Literal["unripe", "ripe", "overripe", "spoiled", "unknown"]


class Detection(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    quantity: float = Field(ge=0, le=500)
    stage: Stage = "unknown"
    days_left: int | None = Field(None, ge=0, le=365)
    confidence: float | None = Field(None, ge=0, le=1)

    # The two guesses are optional extras: an impossible one is dropped, not a reason to lose the scan.
    @field_validator("days_left", mode="before")
    @classmethod
    def _usable_days(cls, v: Any) -> Any:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v > 365:
            return None
        return max(0, math.floor(v))

    @field_validator("confidence", mode="before")
    @classmethod
    def _usable_confidence(cls, v: Any) -> Any:
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 else None


MAX_ITEMS = 60  # per photo


class VisionResult(BaseModel):
    items: list[Detection] = Field(max_length=MAX_ITEMS)


@dataclass
class ImageInput:
    jpeg: bytes  # normalised: re-encoded, downscaled, metadata stripped
    original: bytes  # as uploaded (the fake provider reads demo metadata from it)


@dataclass
class VisionOutput:
    photos: list[list[Detection]]  # what was seen in each photo; they may show the same shelf
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class VisionError(Exception):
    """The provider could not give a usable answer. Nothing is recorded."""


class VisionProvider(Protocol):
    name: str
    model: str

    def detect(self, images: list[ImageInput]) -> VisionOutput: ...

    def status(self) -> dict: ...  # {"ready": bool, "reachable": bool, "host": str | None, "problem": str | None}


PROMPT = """You are looking at one photo of a fridge shelf, fruit basket or kitchen counter.
List every food item you can see. Group identical items: "3 bananas" is one entry with quantity 3.
- name: the plain common name in singular form ("banana", "milk", "bell pepper"), no brand names.
- quantity: count of pieces, or packs/cartons/bottles for packaged food. Estimate if partly hidden.
- stage: for fresh produce, unripe / ripe / overripe / spoiled; "unknown" for packaged food.
- days_left: your best estimate of days until it is no longer good to eat, or null if you can't tell.
- confidence: 0 to 1, how sure you are the item is really there.
Only list food you can actually see. If the photo shows no food, return an empty list.
Answer with JSON only, like this:
{"items": [{"name": "banana", "quantity": 3, "stage": "ripe", "days_left": 2, "confidence": 0.9}]}"""

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "maxItems": MAX_ITEMS,
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "quantity": {"type": "number", "minimum": 0},
                    "stage": {"type": "string", "enum": list(STAGES)},
                    "days_left": {"type": ["integer", "null"], "minimum": 0},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": ["name", "quantity", "stage", "days_left", "confidence"],
            },
        }
    },
    "required": ["items"],
}

MAX_ANSWER_TOKENS = 3072  # room for MAX_ITEMS; stops a small model that has started repeating itself
STATUS_TIMEOUT = 5


def ollama_url(host: str) -> str:
    """Base URL from OLLAMA_HOST, read the way Ollama reads it (envconfig.Host).

    A bare host gets port 11434, http:// means 80 and https:// means 443. The
    "listen on everything" addresses become loopback: you can't connect to them.
    """
    host = host.strip().strip("\"'")
    if host == "ollama.com":
        host = "https://ollama.com"
    scheme, sep, rest = host.partition("://")
    if not sep:
        scheme, rest, default = "http", host, 11434
    else:
        default = 443 if scheme.lower() == "https" else 80
    netloc, _, path = rest.partition("/")
    if netloc.count(":") > 1 and not netloc.startswith("["):
        netloc = f"[{netloc}]"  # bare IPv6 address
    try:
        parts = urlsplit(f"{scheme.lower()}://{netloc}")
        name, port = parts.hostname or "127.0.0.1", parts.port or default
    except ValueError:
        parts = None
    if parts is None or parts.scheme not in ("http", "https") or parts.username or parts.query or parts.fragment:
        raise VisionError("OLLAMA_HOST is not a usable address. Use host:port, for example 127.0.0.1:11434")
    name = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(name, name)
    path = "/" + path.strip("/") if path.strip("/") else ""
    return f"{parts.scheme}://{f'[{name}]' if ':' in name else name}:{port}{path}"


def is_cloud_name(model: str) -> bool:
    """Ollama runs names tagged ":cloud" or ":something-cloud" on its own servers."""
    tag = model.strip().lower().rpartition(":")[2]
    return ":" in model and "/" not in tag and (tag == "cloud" or tag.endswith("-cloud"))


class _Problem(VisionError):
    def __init__(self, message: str, reachable: bool):
        super().__init__(message)
        self.reachable = reachable


class OllamaVision:
    """A vision model on an Ollama server, over its native HTTP API. One request per photo.

    One at a time because small models lose track across several images, and
    because image tokens share the context window with the answer.
    """

    name = "ollama"

    def __init__(
        self,
        host: str,
        model: str,
        num_ctx: int = 8192,
        timeout: float = 600,
        allow_cloud: bool = False,
        client: httpx.Client | None = None,
    ):
        self.base = ollama_url(host)
        self.model = model.strip()
        if not self.model:
            raise VisionError("FRUDGE_MODEL is empty")
        self.num_ctx = num_ctx
        self.timeout = timeout
        self.allow_cloud = allow_cloud
        # trust_env=False: a system-wide HTTP proxy must not get the photos.
        self.client = client or httpx.Client(trust_env=False, timeout=httpx.Timeout(timeout, connect=5))

    # ------------------------------------------------------------ requests

    def _post(self, path: str, body: dict, timeout: float | None = None) -> dict:
        extra = {} if timeout is None else {"timeout": timeout}
        try:
            r = self.client.post(self.base + path, json=body, **extra)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise _Problem(f"Can't reach Ollama at {self.base}. Start it (ollama serve) or fix OLLAMA_HOST.", False) from e
        except httpx.TimeoutException as e:
            if timeout is not None:
                raise _Problem(f"Ollama at {self.base} did not answer within {timeout:g} s", False) from e
            raise _Problem(
                f"{self.model} did not finish within {self.timeout:g} s. "
                "Raise FRUDGE_TIMEOUT or use a smaller model.", True
            ) from e
        except httpx.HTTPError as e:
            raise _Problem(f"The connection to Ollama at {self.base} failed: {e}", False) from e
        try:
            data = r.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            data = {}
            if r.status_code == 200:
                raise _Problem(f"{self.base} answered, but not like Ollama does. Check OLLAMA_HOST.", False)
        error = str(data.get("error") or "")[:300]
        if r.status_code == 404 and "not found" in error.lower():
            raise _Problem(f"Model {self.model} is not on this Ollama server. Run: ollama pull {self.model} (or set FRUDGE_MODEL to one you have)", True)
        if r.status_code == 413 or "context length" in error.lower() or "context size" in error.lower():
            raise _Problem(self._too_long(), True)
        if r.status_code != 200 or error:
            raise _Problem(f"Ollama error {r.status_code}: {error or r.reason_phrase or 'no details'}", True)
        return data

    def _too_long(self) -> str:
        return f"The photo and answer don't fit in the context window ({self.num_ctx} tokens). Raise FRUDGE_NUM_CTX."

    def check(self) -> dict:
        """Make sure the model can be used, before any photo is sent. Returns its /api/show details."""
        cloud = _Problem(
            f"{self.model} runs in Ollama's cloud, so your photos would leave this machine. "
            "Use a local model, or set FRUDGE_ALLOW_CLOUD=true to accept that.", True
        )
        server = urlsplit(self.base).hostname or ""
        if not self.allow_cloud and (is_cloud_name(self.model) or server == "ollama.com" or server.endswith(".ollama.com")):
            raise cloud
        info = self._post("/api/show", {"model": self.model}, STATUS_TIMEOUT)
        if not self.allow_cloud and (info.get("remote_host") or info.get("remote_model")):
            raise cloud  # a local name for a cloud model
        if "vision" not in (info.get("capabilities") or []):
            raise _Problem(
                f"Ollama does not list {self.model} as able to read images. "
                "Set FRUDGE_MODEL to a vision model, or update Ollama if this is one.", True
            )
        return info

    def status(self) -> dict:
        try:
            self.check()
        except _Problem as e:
            return {"ready": False, "reachable": e.reachable, "host": self.base, "problem": str(e)}
        return {"ready": True, "reachable": True, "host": self.base, "problem": None}

    def body(self, image: ImageInput, thinks: bool = False) -> dict:
        body = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "user", "content": PROMPT, "images": [base64.b64encode(image.jpeg).decode()]},
            ],
            "format": RESPONSE_SCHEMA,
            "options": {
                "temperature": 0,
                "num_ctx": self.num_ctx,
                "num_predict": min(MAX_ANSWER_TOKENS, self.num_ctx // 2),
            },
            # Ask for an error instead of silently cutting the input. Older servers
            # ignore these two, so detect() also checks the token counts.
            "truncate": False,
            "shift": False,
        }
        if thinks:
            body["think"] = False
        return body

    # ------------------------------------------------------------ detection

    def detect(self, images: list[ImageInput]) -> VisionOutput:
        info = self.check()
        thinks = "thinking" in info["capabilities"]
        # Ollama lowers num_ctx to what the model was trained with.
        limits = [v for k, v in (info.get("model_info") or {}).items() if k.endswith(".context_length") and isinstance(v, int)]
        window = min([self.num_ctx, *limits])
        photos, tokens_in, tokens_out = [], 0, 0
        for image in images:
            data = self._post("/api/chat", self.body(image, thinks))
            used_in, used_out = data.get("prompt_eval_count") or 0, data.get("eval_count") or 0
            photos.append(self._parse(data, used_in + used_out >= window))
            tokens_in += used_in
            tokens_out += used_out
        return VisionOutput(photos, self.name, self.model, tokens_in or None, tokens_out or None)

    def _parse(self, data: dict, window_full: bool) -> list[Detection]:
        if window_full:
            raise VisionError(self._too_long())
        reason = data.get("done_reason")
        if reason == "length":
            raise VisionError(f"{self.model} was cut off before it finished its answer; scan not recorded. Try again or use another model.")
        if data.get("done") is not True or reason != "stop":
            raise VisionError(f"{self.model} stopped early ({reason or 'no reason given'}); scan not recorded")
        message = data.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        try:
            items = VisionResult.model_validate(json.loads(text or "")).items
        except (ValueError, RecursionError) as e:  # covers JSONDecodeError and ValidationError
            why = e.errors()[0]["msg"] if isinstance(e, ValidationError) else str(e)
            raise VisionError(f"{self.model} returned an unusable answer ({why[:150]}); scan not recorded") from e
        if len(items) >= MAX_ITEMS:  # the schema stops a loop here, and it looks like a normal ending
            raise VisionError(f"{self.model} listed {len(items)} items, which usually means it got stuck repeating itself; scan not recorded")
        # Exact repeats: "banana 1" three times is three bananas counted one by one,
        # but "banana 3" twice is one bunch said twice.
        seen: set[str] = set()
        out = []
        for d in items:
            as_text = d.model_dump_json()
            if d.quantity == 1 or as_text not in seen:
                out.append(d)
            seen.add(as_text)
        return out


DEMO_KEY = "frudge:detections"


class FakeVision:
    """Offline provider for demos, tests and the eval.

    It cannot see. It reads the ground-truth item list that `frudge demo`
    embeds in its synthetic PNGs (a text chunk). Any other photo is refused,
    so a real photo can never be read as "empty" and wipe the inventory.
    """

    name = "fake"
    model = "fake-1"

    def detect(self, images: list[ImageInput]) -> VisionOutput:
        from io import BytesIO

        from PIL import Image

        photos: list[list[Detection]] = []
        for img in images:
            try:
                meta = Image.open(BytesIO(img.original)).text.get(DEMO_KEY)  # type: ignore[attr-defined]
            except Exception:
                meta = None
            if meta is None:
                raise VisionError(
                    "The offline demo provider only reads Frudge demo images. "
                    "Set FRUDGE_PROVIDER=ollama to analyse real photos."
                )
            photos.append(VisionResult.model_validate_json(meta).items)
        return VisionOutput(photos, self.name, self.model)

    def status(self) -> dict:
        return {"ready": True, "reachable": True, "host": None, "problem": None}


def make_provider(settings) -> VisionProvider:
    if settings.provider == "fake":
        return FakeVision()
    return OllamaVision(
        settings.ollama_host, settings.model, settings.num_ctx, settings.timeout, settings.allow_cloud
    )
