"""FastAPI tətbiqinin əsas faylı: router-ləri qoşur və təhlükəsizlik başlıqları əlavə edir."""
import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from anyio import to_thread
from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from config import COOKIE_SECURE, close_http_client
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
    # 100-500 paralel istifadəçi üçün sinxron threadpool limitini artırırıq (default 40 -> 120)
    try:
        to_thread.current_default_thread_limiter().total_tokens = 120
    except Exception:
        pass
    task = asyncio.create_task(start_social_poller())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        close_http_client()


_ENABLE_DOCS = (not COOKIE_SECURE) or os.getenv("ENABLE_DOCS", "0") == "1"
app = FastAPI(
    lifespan=lifespan,
    title="Gelivy",
    docs_url="/docs" if _ENABLE_DOCS else None,
    redoc_url="/redoc" if _ENABLE_DOCS else None,
    openapi_url="/openapi.json" if _ENABLE_DOCS else None,
)

_CSP_HEADER = (
    "default-src 'self'; "
    "img-src 'self' https: data: blob:; "
    "media-src 'self' https: blob:; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "script-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self' https:; "
    "object-src 'none'"
)
app.add_middleware(GZipMiddleware, minimum_size=500)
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


@app.exception_handler(Exception)
async def safe_global_exception_handler(request: Request, exc: Exception):
    print("Gözlənilməz server xətası:", request.method, request.url.path, type(exc).__name__)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": "Daxili server xətası. Bir az sonra yenidən yoxlayın."}, status_code=500)
    return PlainTextResponse("Xəta baş verdi. Bir az sonra yenidən yoxlayın.", status_code=500)


@app.middleware("http")
async def security_and_csrf_headers(request: Request, call_next):
    """CSRF, ölçü limiti və gücləndirilmiş təhlükəsizlik başlıqları."""
    cl = request.headers.get("content-length")
    if cl:
        try:
            path = request.url.path
            if path in _CSRF_EXEMPT_PATHS:
                max_len = 1024 * 1024  # 1 MB webhook
            elif path == "/chat/upload" or path.endswith("/upload"):
                max_len = 215 * 1024 * 1024  # 200 MB media + multipart overhead
            elif path.startswith("/api/shop/"):
                max_len = 8 * 1024 * 1024  # 8 MB store AI chat
            elif path.startswith("/products") or path == "/send":
                max_len = 60 * 1024 * 1024  # multi-image product/chat forms
            else:
                max_len = 2 * 1024 * 1024  # standard forms/JSON
            if int(cl) > max_len:
                return PlainTextResponse("Sorğu həcmi çox böyükdür", status_code=413)
        except ValueError:
            return PlainTextResponse("Yanlış sorğu başlığı", status_code=400)

    if request.method in _STATE_CHANGING_METHODS and request.url.path not in _CSRF_EXEMPT_PATHS:
        fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if fetch_site == "cross-site":
            return PlainTextResponse("Sorğu rədd edildi", status_code=403)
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
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = _CSP_HEADER
    if request.url.path.startswith("/static/") and response.status_code == 200:
        response.headers["Cache-Control"] = "public, max-age=604800, immutable"
    if COOKIE_SECURE:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.get("/health")
async def health():
    return {"ok": True}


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
