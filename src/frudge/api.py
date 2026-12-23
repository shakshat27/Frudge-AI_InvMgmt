"""HTTP API and the static web UI."""

from __future__ import annotations

from importlib import resources
from ipaddress import ip_address
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import planner, service
from .config import Settings
from .foods import lookup, normalize
from .images import MAX_BYTES, MAX_IMAGES
from .kitchen import make_router
from .store import Store
from .vision import VisionError, VisionProvider, make_provider

MAX_JSON = 64 * 1024
MAX_REQUEST = MAX_IMAGES * MAX_BYTES + 64 * 1024


class ItemPatch(BaseModel):
    quantity: float | None = Field(None, ge=0, le=500, allow_inf_nan=False)
    days_left: float | None = Field(None, ge=0, le=365, allow_inf_nan=False)
    new_pack: bool = False
    status: str | None = Field(None, pattern="^gone$")


class ManualItem(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    quantity: float = Field(gt=0, le=500, allow_inf_nan=False)
    location: str = "fridge"
    days_left: float | None = Field(None, ge=0, le=365, allow_inf_nan=False)


class ParLevels(BaseModel):
    levels: dict[str, float] = Field(max_length=100)


def allowed_host(header: str | None, configured: str) -> bool:
    """Refuse unknown host names, so a website can't point its own name at this server (DNS rebinding).

    Rebinding needs a name the attacker controls, so plain IP addresses are fine (a phone on the LAN).
    """
    try:
        name = (urlsplit(f"//{header or ''}").hostname or "").rstrip(".")
    except ValueError:
        return False
    if name == "localhost" or name.endswith(".localhost") or name == configured.lower():
        return True
    try:
        ip_address(name)
    except ValueError:
        return False
    return True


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
        # Local tool: refuse other websites (CSRF, DNS rebinding) and oversize bodies.
        if not allowed_host(request.headers.get("host"), settings.host):
            return JSONResponse({"detail": "Unknown host name. Use the IP address, or set FRUDGE_HOST."}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Cross-origin requests are not allowed"}, status_code=403)
            # Without a declared length (chunked) the limit couldn't be checked up front.
            length = request.headers.get("content-length", "")
            if "transfer-encoding" in request.headers or not (length.isascii() and length.isdigit()):
                return JSONResponse({"detail": "Content-Length is required"}, status_code=411)
            if int(length) > (MAX_REQUEST if request.url.path == "/api/scans" else MAX_JSON):
                return JSONResponse({"detail": "Request too large"}, status_code=413)
        return await call_next(request)

    @app.exception_handler(service.BadRequest)
    async def bad_request(_req, exc: service.BadRequest):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(service.Busy)
    async def busy(_req, exc: service.Busy):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid(_req, exc: RequestValidationError):
        # Plain text for the UI. The default handler echoes the input, and crashes if that holds a NaN.
        detail = "; ".join(f"{'.'.join(str(p) for p in e['loc'][1:]) or 'request'}: {e['msg']}" for e in exc.errors())
        return JSONResponse({"detail": detail[:500]}, status_code=422)

    @app.exception_handler(VisionError)
    async def vision_error(_req, exc: VisionError):
        return JSONResponse({"detail": str(exc)}, status_code=502)

    @app.get("/api/status")
    def status():
        # Asks the provider each time: Ollama can be started or stopped while this runs.
        state = provider.status() if provider else {"ready": False, "reachable": False, "host": None, "problem": provider_error}
        return {
            "provider": provider.name if provider else settings.provider,
            "model": provider.model if provider else settings.model,
            **state,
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
        levels: dict[str, float] = {}
        for name, q in body.levels.items():
            if not normalize(name) or len(name) > 80:
                raise service.BadRequest(f"{name[:80]!r} is not a usable food name")
            if not 0 < q <= 500:
                raise service.BadRequest(f"par for {name!r} must be between 0 and 500")
            key = lookup(name).name
            if key in levels:
                raise service.BadRequest(f"{key} is listed twice")
            levels[key] = q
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

    app.include_router(make_router())

    web = resources.files("frudge").joinpath("web")
    app.mount("/static", StaticFiles(directory=str(web)), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(str(web.joinpath("index.html")))

    @app.get("/robot", include_in_schema=False)
    def robot_page():
        return FileResponse(str(web.joinpath("robot.html")))

    return app
