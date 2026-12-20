"""HTTP API and the static web UI."""

from __future__ import annotations

from importlib import resources
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import planner, service
from .config import Settings
from .foods import lookup
from .images import MAX_BYTES, MAX_IMAGES
from .store import Store
from .vision import VisionError, VisionProvider, make_provider

MAX_REQUEST = MAX_IMAGES * MAX_BYTES + 64 * 1024


class ItemPatch(BaseModel):
    quantity: float | None = Field(None, ge=0, le=500)
    days_left: float | None = Field(None, ge=0, le=365)
    status: str | None = Field(None, pattern="^gone$")


class ManualItem(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    quantity: float = Field(gt=0, le=500)
    location: str = "fridge"
    days_left: float | None = Field(None, ge=0, le=365)


class ParLevels(BaseModel):
    levels: dict[str, float] = Field(max_length=100)


def create_app(settings: Settings | None = None, provider: VisionProvider | None = None, store: Store | None = None) -> FastAPI:
    settings = settings or Settings()
    store = store or Store(settings.db_path)
    provider_error: str | None = None
    if provider is None:
        try:
            provider = make_provider(settings)
        except VisionError as e:
            provider_error = str(e)

    app = FastAPI(title="Frudge", version="2.0.0")
    app.state.store = store

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Local tool: refuse state changes driven by other websites (CSRF), and oversize bodies.
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Cross-origin requests are not allowed"}, status_code=403)
            if int(request.headers.get("content-length") or 0) > MAX_REQUEST:
                return JSONResponse({"detail": "Request too large"}, status_code=413)
        return await call_next(request)

    @app.exception_handler(service.BadRequest)
    async def bad_request(_req, exc: service.BadRequest):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(VisionError)
    async def vision_error(_req, exc: VisionError):
        return JSONResponse({"detail": str(exc)}, status_code=502)

    @app.get("/api/status")
    def status():
        return {
            "provider": provider.name if provider else None,
            "model": provider.model if provider else None,
            "error": provider_error,
            "grocery_links": bool(settings.grocery_search_url),
        }

    @app.post("/api/scans")
    async def post_scan(
        files: Annotated[list[UploadFile], File(description="1 to 3 photos")],
        location: Annotated[str, Form()] = "fridge",
    ):
        if provider is None:
            raise HTTPException(503, provider_error or "No vision provider")
        if len(files) > MAX_IMAGES:
            raise service.BadRequest(f"At most {MAX_IMAGES} images per scan")
        uploads = [await f.read(MAX_BYTES + 1) for f in files]
        # The model call can take a while; keep it off the event loop.
        return await run_in_threadpool(service.scan, store, provider, settings, uploads, location)

    @app.get("/api/inventory")
    def get_inventory():
        return service.inventory(store)

    @app.patch("/api/items/{item_id}")
    def patch_item(item_id: int, patch: ItemPatch):
        try:
            return service.correct(store, item_id, patch.model_dump(exclude_none=True))
        except KeyError:
            raise HTTPException(404, "Item not found") from None

    @app.post("/api/items", status_code=201)
    def post_item(body: ManualItem):
        return service.add_manual(store, body.name, body.quantity, body.location, body.days_left)

    @app.get("/api/recipes")
    def get_recipes():
        return {"recipes": planner.suggest(store.items(), service.now())}

    @app.get("/api/par")
    def get_par():
        return {"levels": store.par()}

    @app.put("/api/par")
    def put_par(body: ParLevels):
        levels = {}
        for name, q in body.levels.items():
            if not 0 < q <= 500:
                raise service.BadRequest(f"par for {name!r} must be between 0 and 500")
            levels[lookup(name).name] = q
        store.set_par(levels)
        return {"levels": store.par()}

    @app.get("/api/shopping")
    def get_shopping():
        return {"items": planner.shopping_list(store.items(), store.par(), service.now(), settings.grocery_search_url)}

    @app.get("/api/scans")
    def get_scans(limit: int = 20):
        return {"scans": store.scans(min(max(limit, 1), 100))}

    @app.get("/api/events")
    def get_events(limit: int = 50):
        return {"events": store.events(min(max(limit, 1), 200))}

    web = resources.files("frudge").joinpath("web")
    app.mount("/static", StaticFiles(directory=str(web)), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(str(web.joinpath("index.html")))

    return app
