"""FastAPI tətbiqinin əsas faylı: router-ləri qoşur və təhlükəsizlik başlıqları əlavə edir."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from config import COOKIE_SECURE
from routers import (
    admin,
    chat,
    login,
    notifications,
    pages,
    posts,
    products,
    profile,
    settings,
    shop_ai,
    signup,
    social,
    webhook,
)
from social_poller import start_social_poller

BASE_DIR = Path(__file__).resolve().parent
_STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_CSRF_EXEMPT_PATHS = {"/webhook", "/webhook/social"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(start_social_poller())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(lifespan=lifespan, title="Gelivy")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def _same_host(url_or_host: str, request: Request) -> bool:
    """Sorğunun Origin/Referer başlığının öz domenimizdən gəldiyini yoxlayır."""
    raw = (url_or_host or "").strip()
    if not raw or raw.lower() == "null":
        return False
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return False
    origin_host = (parsed.hostname or "").lower()
    req_host = (request.url.hostname or "").lower()
    return bool(origin_host and req_host and origin_host == req_host)


@app.middleware("http")
async def security_and_csrf_headers(request: Request, call_next):
    """Dövlət dəyişən sorğularda sayt daxili mənbəni yoxlayır və təhlükəsizlik başlıqları qoyur."""
    if request.method in _STATE_CHANGING_METHODS and request.url.path not in _CSRF_EXEMPT_PATHS:
        origin = request.headers.get("origin", "")
        referer = request.headers.get("referer", "")
        if origin and not _same_host(origin, request):
            return PlainTextResponse("Sorğu rədd edildi", status_code=403)
        if not origin and referer and not _same_host(referer, request):
            return PlainTextResponse("Sorğu rədd edildi", status_code=403)

    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if COOKIE_SECURE:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


app.include_router(pages.router)
app.include_router(login.router)
app.include_router(signup.router)
app.include_router(chat.router)
app.include_router(products.router)
app.include_router(profile.router)
app.include_router(settings.router)
app.include_router(social.router)
app.include_router(webhook.router)
app.include_router(posts.router)
app.include_router(admin.router)
app.include_router(shop_ai.router)
app.include_router(notifications.router)
