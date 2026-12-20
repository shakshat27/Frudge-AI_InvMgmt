"""Turn photos into item detections: Gemini (REST, structured output) or an offline fake."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, Field, ValidationError

from .foods import STAGES

Stage = Literal["unripe", "ripe", "overripe", "spoiled", "unknown"]


class Detection(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    quantity: float = Field(ge=0, le=500)
    stage: Stage = "unknown"
    days_left: int | None = Field(None, ge=0, le=365)
    confidence: float = Field(0.8, ge=0, le=1)


class VisionResult(BaseModel):
    items: list[Detection] = Field(max_length=60)


@dataclass
class ImageInput:
    jpeg: bytes  # normalised: re-encoded, downscaled, metadata stripped
    original: bytes  # as uploaded (the fake provider reads demo metadata from it)


@dataclass
class VisionOutput:
    detections: list[Detection]
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    notes: list[str] = field(default_factory=list)


class VisionError(Exception):
    """The provider could not give a usable answer. Nothing is recorded."""


class VisionProvider(Protocol):
    name: str
    model: str

    def detect(self, images: list[ImageInput]) -> VisionOutput: ...


PROMPT = """You are looking at photos of a fridge shelf, fruit basket or kitchen counter.
List every food item you can see. Group identical items: "3 bananas" is one entry with quantity 3.
- name: the plain common name in singular form ("banana", "milk", "bell pepper"), no brand names.
- quantity: count of pieces, or packs/cartons/bottles for packaged food. Estimate if partly hidden.
- stage: for fresh produce, unripe / ripe / overripe / spoiled; "unknown" for packaged food.
- days_left: your best estimate of days until it is no longer good to eat, or null if you can't tell.
- confidence: 0 to 1, how sure you are the item is really there.
Only list food. If the photos show no food, return an empty list."""

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "maxItems": 60,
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

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiVision:
    """Gemini generateContent over REST with a JSON schema response format."""

    name = "gemini"

    def __init__(self, api_key: str, model: str, client: httpx.Client | None = None, timeout: float = 90):
        if not re.fullmatch(r"[a-z0-9][a-z0-9.\-]{1,60}", model):
            raise VisionError(f"Invalid model id {model!r}")
        self.api_key = api_key
        self.model = model
        self.client = client or httpx.Client(timeout=timeout)

    def body(self, images: list[ImageInput]) -> dict:
        parts: list[dict] = [
            {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(img.jpeg).decode()}} for img in images
        ]
        parts.append({"text": PROMPT})
        thinking = {"thinkingBudget": 1024} if self.model.startswith("gemini-2.5") else {"thinkingLevel": "low"}
        return {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.2,
                # Thinking tokens count against this cap; leave room.
                "maxOutputTokens": 8192,
                "thinkingConfig": thinking,
                "responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": RESPONSE_SCHEMA}},
            },
        }

    def detect(self, images: list[ImageInput]) -> VisionOutput:
        try:
            r = self.client.post(
                f"{GEMINI_BASE}/{self.model}:generateContent",
                headers={"x-goog-api-key": self.api_key},
                json=self.body(images),
            )
        except httpx.HTTPError as e:
            raise VisionError(f"Gemini request failed: {e}") from e
        if r.status_code != 200:
            raise VisionError(f"Gemini API error {r.status_code}: {r.text[:300]}")
        data = r.json()
        if data.get("promptFeedback", {}).get("blockReason"):
            raise VisionError(f"Gemini blocked the request: {data['promptFeedback']['blockReason']}")
        candidates = data.get("candidates") or []
        if not candidates:
            raise VisionError("Gemini returned no candidates")
        c = candidates[0]
        if c.get("finishReason") not in (None, "STOP"):
            raise VisionError(f"Gemini stopped early ({c['finishReason']}); scan not recorded")
        text = "".join(p.get("text", "") for p in c.get("content", {}).get("parts", []) if not p.get("thought"))
        try:
            result = VisionResult.model_validate(json.loads(text))
        except (json.JSONDecodeError, ValidationError) as e:
            raise VisionError(f"Gemini returned an unusable answer: {str(e)[:200]}") from e
        usage = data.get("usageMetadata", {})
        out_tokens = (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0)
        return VisionOutput(result.items, self.name, self.model, usage.get("promptTokenCount"), out_tokens or None)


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

        items: list[Detection] = []
        for img in images:
            try:
                meta = Image.open(BytesIO(img.original)).text.get(DEMO_KEY)  # type: ignore[attr-defined]
            except Exception:
                meta = None
            if meta is None:
                raise VisionError(
                    "The offline demo provider only reads Frudge demo images. "
                    "Set FRUDGE_PROVIDER=gemini to analyse real photos."
                )
            items += VisionResult.model_validate_json(meta).items
        return VisionOutput(items, self.name, self.model)


def make_provider(settings) -> VisionProvider:
    if settings.provider == "fake":
        return FakeVision()
    if not settings.google_api_key:
        raise VisionError("FRUDGE_PROVIDER=gemini needs GOOGLE_API_KEY")
    return GeminiVision(settings.google_api_key, settings.model)
