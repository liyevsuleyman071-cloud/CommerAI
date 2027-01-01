"""Sosial şəbəkə inteqrasiyaları (Zernio API v2): panel, göstəricilər, videolar, analiz, bağlama və ayırma."""
from concurrent.futures import ThreadPoolExecutor
import math
import re
import threading
import time
import urllib.parse
import uuid

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

import plans
from config import SITE_BASE_URL, ZERNIO_API_KEY, ZERNIO_API_V2, get_http_client, templates
from database import get_social_history, get_user, update_zernio_connection
from security import get_user_id, is_safe_https_redirect, too_many_attempts
from social_analyst import analyze_social_performance, clear_posts_cache, fetch_seller_posts_result

router = APIRouter()

PLATFORMS = ("instagram", "facebook", "tiktok", "youtube")
NO_STORE = {"Cache-Control": "no-store"}

_METRICS_CACHE: dict[str, tuple[float, dict]] = {}
_METRICS_LOCK = threading.Lock()
_METRICS_TTL = 300  # 5 dəqiqə
_METRICS_MAX = 2000

ERRORS = {
    "plan": "Sizin paketdə sosial hesab qoşmaq bağlıdır.",
    "no_api_key": "Sosial hesab bağlantısı hələ qurulmayıb.",
    "connect_failed": "Bağlantı başladıla bilmədi. Bir az sonra yenidən yoxlayın.",
    "disconnect_failed": "Hesab ayrıla bilmədi. Bir az sonra yenidən yoxlayın.",
    "limit": "Sosial hesab limiti dolub.",
    "too_many": "Çox tez-tez cəhd etdiniz. Bir neçə dəqiqə gözləyin.",
    "denied": "Bağlantı tamamlanmadı: icazə verilmədi və ya proses dayandırıldı.",
    "callback_failed": "Bağlantı təsdiqlənmədi. Yenidən cəhd edin.",
    "save_failed": "Bağlantı yadda saxlanmadı. Yenidən cəhd edin.",
}


def _zernio(method: str, path: str, **kwargs) -> dict:
    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}", **kwargs.pop("headers", {})}
    response = get_http_client().request(method, ZERNIO_API_V2 + path, headers=headers, timeout=20, **kwargs)
    response.raise_for_status()
    return response.json()


def _find_profile_id(user_id: str) -> str | None:
    found = _zernio("GET", "/profiles", params={"externalId": f"commerai-{user_id}"})
    data = found.get("data") or []
    return data[0]["id"] if data else None


def _get_or_create_profile_id(user_id: str) -> str:
    profile_id = _find_profile_id(user_id)
    if profile_id:
        return profile_id
    name = f"commerai-{user_id}"
    created = _zernio(
        "POST",
        "/profiles",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"name": name, "externalId": name},
    )
    return created["id"]


def _load_user(user_id: str) -> dict:
    try:
        return get_user(user_id) or {}
    except Exception as error:
        print("İstifadəçi oxunmadı:", type(error).__name__)
        return {}


def _load_social_history(user_id: str, platform: str) -> list[dict]:
    try:
        return get_social_history(str(user_id), platform=platform, limit=20)
    except Exception as error:
        print("Sosial tarixçə oxunmadı:", type(error).__name__)
        return []


def _fmt_num(val) -> str | None:
    if val is None:
        return None
    try:
        return f"{int(val):,}".replace(",", " ")
    except (TypeError, ValueError):
        return str(val)


def _clear_metrics_cache(platform: str, account_id: str | None = None) -> None:
    with _METRICS_LOCK:
        if account_id:
            _METRICS_CACHE.pop(f"{platform}:{account_id}", None)
        else:
            for key in [k for k in _METRICS_CACHE if k.startswith(f"{platform}:")]:
                _METRICS_CACHE.pop(key, None)

    clear_posts_cache(platform, account_id)


def _build_metrics(platform: str, account_id: str | None, force: bool = False) -> dict:
    empty = {"followers": None, "reach": None, "engagement": None, "posts": None, "synced_at": None}
    if not account_id or not ZERNIO_API_KEY:
        return empty

    cache_key = f"{platform}:{account_id}"
    if not force:
        with _METRICS_LOCK:
            cached = _METRICS_CACHE.get(cache_key)
            if cached and (time.time() - cached[0]) < _METRICS_TTL:
                return cached[1]

    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}"}
    metrics = dict(empty)

    def _fetch_accounts():
        try:
            r = get_http_client().get(
                f"{ZERNIO_API_V2}/metrics/accounts",
                headers=headers,
                params={"accountId": account_id, "granularity": "total"},
                timeout=10,
            )
            if r.status_code == 200:
                body = r.json()
                return body.get("data") or body.get("rows") or []
        except Exception as error:
            print("Zernio v2 metrics/accounts xətası:", type(error).__name__)
        return None

    def _fetch_posts():
        try:
            r = get_http_client().get(
                f"{ZERNIO_API_V2}/metrics/posts",
                headers=headers,
                params={"accountId": account_id, "granularity": "total"},
                timeout=10,
            )
            if r.status_code == 200:
                body = r.json()
                return body.get("data") or body.get("posts") or body.get("rows") or []
        except Exception as error:
            print("Zernio v2 metrics/posts xətası:", type(error).__name__)
        return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_acc = pool.submit(_fetch_accounts)
        f_posts = pool.submit(_fetch_posts)
        acc_rows = f_acc.result()
        post_rows = f_posts.result()

    if acc_rows:
        row = acc_rows[0]
        m = row.get("metrics") or row
        followers = m.get("followers") if m.get("followers") is not None else m.get("currentFollowers")
        if followers is not None:
            metrics["followers"] = _fmt_num(followers)
        posts_count = m.get("postsCount") if m.get("postsCount") is not None else m.get("postCount")
        if posts_count is not None:
            metrics["posts"] = _fmt_num(posts_count)

    if post_rows is not None:
        if metrics["posts"] is None:
            metrics["posts"] = _fmt_num(len(post_rows))
        total_reach = 0
        has_reach = False
        eng_rates = []
        for p in post_rows:
            if not isinstance(p, dict):
                continue
            m = p.get("metrics") or p.get("analytics") or p
            if not isinstance(m, dict):
                continue
            reach_val = m.get("reach")
            if reach_val is None:
                reach_val = m.get("impressions")
            if reach_val is None:
                reach_val = m.get("views")
            if reach_val is not None:
                try:
                    rv = int(float(reach_val))
                    total_reach += rv
                    has_reach = True
                except (TypeError, ValueError):
                    pass
            eng_raw = m.get("engagementRate")
            if eng_raw is not None:
                try:
                    ev = float(eng_raw)
                    if math.isfinite(ev):
                        eng_rates.append(ev)
                except (TypeError, ValueError):
                    pass
        if has_reach:
            metrics["reach"] = _fmt_num(total_reach)
        if eng_rates:
            metrics["engagement"] = f"{round(sum(eng_rates) / len(eng_rates), 1)}%"
        metrics["synced_at"] = time.strftime("%H:%M")

    with _METRICS_LOCK:
        _METRICS_CACHE[cache_key] = (time.time(), metrics)
        if len(_METRICS_CACHE) > _METRICS_MAX:
            for k in list(_METRICS_CACHE.keys())[: len(_METRICS_CACHE) - _METRICS_MAX]:
                _METRICS_CACHE.pop(k, None)
    return metrics


def _summarize_posts(posts: list[dict]) -> dict:
    if not posts:
        return {
            "count": 0,
            "views": 0,
            "likes": 0,
            "comments": 0,
            "shares": 0,
            "synced_at": "",
        }
    synced_times = [p["last_synced_at"] for p in posts if p.get("last_synced_at")]
    return {
        "count": len(posts),
        "views": sum(p.get("views", 0) for p in posts),
        "likes": sum(p.get("likes", 0) for p in posts),
        "comments": sum(p.get("comments", 0) for p in posts),
        "shares": sum(p.get("shares", 0) for p in posts),
        "synced_at": max(synced_times) if synced_times else "",
    }


def _back(platform: str | None, query: str) -> RedirectResponse:
    path = f"/social/{platform}" if platform in PLATFORMS else "/settings/social"
    return RedirectResponse(f"{path}?{query}", status_code=303)


@router.get("/settings/integrations")
@router.get("/social")
def old_social(request: Request):
    query = request.url.query
    return RedirectResponse("/settings/social" + (f"?{query}" if query else ""), status_code=303)


@router.get("/settings/social")
def social_dashboard(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    user = _load_user(user_id)
    connected = {p: bool(user.get(f"{p}_id")) for p in PLATFORMS}
    return templates.TemplateResponse(
        request=request,
        name="social.html",
        headers=NO_STORE,
        context={
            "platforms": connected,
            "connected_count": sum(1 for v in connected.values() if v),
            "total_count": len(PLATFORMS),
            "error": ERRORS.get(request.query_params.get("err")),
        },
    )


@router.get("/social/callback")
def social_callback(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    params = request.query_params
    if params.get("error"):
        return _back(params.get("platform"), "err=denied")

    connection_id = params.get("connectionId", "")
    account_id = params.get("accountId", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", connection_id):
        return _back(None, "err=callback_failed")

    try:
        connection = _zernio("GET", f"/connections/{connection_id}")
        profile_id = _find_profile_id(user_id)
    except Exception as error:
        print("Zernio yoxlama xətası:", type(error).__name__)
        return _back(None, "err=callback_failed")

    platform = connection.get("platform")
    account_ids = connection.get("accountIds") or []
    if (
        platform not in PLATFORMS
        or connection.get("status") != "connected"
        or not profile_id
        or connection.get("profileId") != profile_id
        or not account_ids
        or (account_id and account_id not in account_ids)
    ):
        return _back(platform, "err=callback_failed")

    if not plans.has_feature(user_id, "social"):
        return _back(platform, "err=plan")
    user = _load_user(user_id)
    if not user.get(f"{platform}_id") and not plans.can_connect_social(user_id):
        return _back(platform, "err=limit")

    new_id = account_id or account_ids[0]
    try:
        update_zernio_connection(user_id, platform, new_id)
        _clear_metrics_cache(platform, new_id)
    except Exception as error:
        print("Zernio bağlantısı saxlanmadı:", type(error).__name__)
        return _back(platform, "err=save_failed")
    return _back(platform, "ok=1")


@router.get("/social/connect/{platform}")
def connect_platform(request: Request, platform: str):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    if platform not in PLATFORMS:
        return RedirectResponse("/social", status_code=303)
    if not plans.has_feature(user_id, "social"):
        return _back(platform, "err=plan")

    try:
        user = get_user(user_id) or {}
    except Exception as error:
        print("İstifadəçi oxunmadı:", type(error).__name__)
        return _back(platform, "err=connect_failed")

    if not user.get(f"{platform}_id") and not plans.can_connect_social(user_id):
        return _back(platform, "err=limit")

    if not ZERNIO_API_KEY:
        return _back(platform, "err=no_api_key")
    if too_many_attempts(f"social:{user_id}", limit=10, window=300):
        return _back(platform, "err=too_many")

    base_url = (SITE_BASE_URL or str(request.base_url)).rstrip("/")
    try:
        body = {
            "platform": platform,
            "profileId": _get_or_create_profile_id(user_id),
            "redirectUrl": f"{base_url}/social/callback",
        }
        if platform in ("facebook", "youtube"):
            body["hostedSelection"] = True
            body["singleSelection"] = True
        connection = _zernio("POST", "/connections", json=body)

        auth_url = str(connection.get("authUrl") or "").strip()
        if auth_url and is_safe_https_redirect(auth_url):
            return RedirectResponse(auth_url, status_code=303)
        if connection.get("status") == "connected" and connection.get("accountIds"):
            new_id = connection["accountIds"][0]
            update_zernio_connection(user_id, platform, new_id)
            _clear_metrics_cache(platform, new_id)
            return _back(platform, "ok=1")
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        print("Zernio xətası:", status, error.response.text[:300])
        if status in (402, 403):
            return _back(platform, "err=limit")
    except Exception as error:
        print("Zernio bağlantı xətası:", type(error).__name__)
    return _back(platform, "err=connect_failed")


@router.post("/social/disconnect/{platform}")
def disconnect_platform(request: Request, platform: str):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    if platform not in PLATFORMS:
        return RedirectResponse("/social", status_code=303)

    user = _load_user(user_id)
    account_id = user.get(f"{platform}_id")
    if not account_id:
        return RedirectResponse(f"/social/{platform}", status_code=303)

    if ZERNIO_API_KEY:
        try:
            acc_enc = urllib.parse.quote(str(account_id), safe="")
            r = get_http_client().delete(
                f"{ZERNIO_API_V2}/accounts/{acc_enc}",
                headers={"Authorization": f"Bearer {ZERNIO_API_KEY}", "Idempotency-Key": str(uuid.uuid4())},
                timeout=15,
            )
            if r.status_code not in (200, 202, 204, 404):
                print("Zernio v2 disconnect status:", r.status_code, r.text[:200])
                return _back(platform, "err=disconnect_failed")
        except Exception as error:
            print("Zernio v2 disconnect xətası:", type(error).__name__)
            return _back(platform, "err=disconnect_failed")

    try:
        update_zernio_connection(user_id, platform, None)
        _clear_metrics_cache(platform, account_id)
    except Exception as error:
        print("Zernio bağlantı silinmədi:", type(error).__name__)
        return _back(platform, "err=save_failed")
    return _back(platform, "ok=1")


@router.post("/social/{platform}/analyze")
def analyze_platform_posts(request: Request, platform: str):
    user_id = get_user_id(request)
    if not user_id:
        return JSONResponse({"ok": False, "error": "Əvvəlcə hesaba daxil olun."}, status_code=401)
    if platform not in PLATFORMS:
        return JSONResponse({"ok": False, "error": "Platforma tapılmadı."}, status_code=404)
    if not plans.has_feature(user_id, "social_analyst"):
        return JSONResponse({"ok": False, "error": "Analiz funksiyası sizin paketdə bağlıdır."}, status_code=403)
    if too_many_attempts(f"social_analyze:{user_id}:{platform}", limit=10, window=300):
        return JSONResponse({"ok": False, "error": "Çox tez-tez cəhd etdiniz. Bir neçə dəqiqə gözləyin."}, status_code=429)

    user = _load_user(user_id)
    if not user.get(f"{platform}_id"):
        return JSONResponse({"ok": False, "error": "Bu sosial hesab bağlı deyil."}, status_code=400)

    try:
        result = analyze_social_performance(user_id, platform=platform, days=0)
    except Exception as error:
        print("Sosial analiz xətası:", type(error).__name__, error)
        return JSONResponse({"ok": False, "error": "Analiz hazırlana bilmədi. Yenidən yoxlayın."}, status_code=500)

    if result.get("error"):
        return JSONResponse({"ok": False, "error": result["error"]}, status_code=400)

    return JSONResponse(
        {
            "ok": True,
            "analysis": result.get("analysis") or "",
            "stats": result.get("stats") or {},
        },
        headers=NO_STORE,
    )


@router.get("/social/{platform}")
def platform_page(request: Request, platform: str):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    if platform not in PLATFORMS:
        return RedirectResponse("/social", status_code=303)

    user = _load_user(user_id)
    platforms = {p: bool(user.get(f"{p}_id")) for p in PLATFORMS}
    account_id = user.get(f"{platform}_id")
    force_refresh = (
        request.query_params.get("refresh") == "1"
        and not too_many_attempts(f"metrics_refresh:{user_id}:{platform}", limit=5, window=300)
    )

    posts: list[dict] = []
    posts_error: str | None = None
    metrics = {"followers": None, "reach": None, "engagement": None, "posts": None, "synced_at": None}
    if account_id:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_posts = pool.submit(fetch_seller_posts_result, platform, account_id, force_refresh)
            f_metrics = pool.submit(_build_metrics, platform, account_id, force_refresh)
            posts, posts_error = f_posts.result()
            metrics = f_metrics.result()

    return templates.TemplateResponse(
        request=request,
        name="social_platform.html",
        headers=NO_STORE,
        context={
            "platform": platform,
            "platforms": platforms,
            "connected": bool(account_id),
            "account_id": account_id,
            "metrics": metrics,
            "posts": posts,
            "posts_error": posts_error,
            "post_summary": _summarize_posts(posts),
            "can_analyze": bool(account_id and plans.has_feature(user_id, "social_analyst")),
            "history": _load_social_history(user_id, platform) if account_id else [],
            "ok": request.query_params.get("ok") == "1",
            "error": ERRORS.get(request.query_params.get("err")),
        },
    )