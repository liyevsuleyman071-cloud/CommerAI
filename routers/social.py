"""Sosial şəbəkə inteqrasiyaları (Zernio API v2): panel, platforma səhifəsi, göstəricilər, bağlama, ayırma və callback."""
import re
import time
import uuid

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

import plans
from config import ZERNIO_API_KEY, ZERNIO_API_V2, templates
from database import get_social_history, get_user, update_zernio_connection
from security import get_user_id, too_many_attempts

router = APIRouter()

PLATFORMS = ("instagram", "facebook", "tiktok", "youtube")

_METRICS_CACHE: dict[str, tuple[float, dict]] = {}
_METRICS_TTL = 300  # 5 dəqiqə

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
    """Zernio API v2 sorğusu."""
    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}", **kwargs.pop("headers", {})}
    response = httpx.request(method, ZERNIO_API_V2 + path, headers=headers, timeout=20, **kwargs)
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
    if account_id:
        _METRICS_CACHE.pop(f"{platform}:{account_id}", None)
    else:
        prefix = f"{platform}:"
        for key in [k for k in _METRICS_CACHE if k.startswith(prefix)]:
            _METRICS_CACHE.pop(key, None)

    try:
        from social_analyst import _POSTS_CACHE
        if account_id:
            _POSTS_CACHE.pop(f"{platform}:{account_id}", None)
        else:
            for key in [k for k in _POSTS_CACHE if k.startswith(f"{platform}:")]:
                _POSTS_CACHE.pop(key, None)
    except Exception:
        pass


def _build_metrics(platform: str, account_id: str | None, force: bool = False) -> dict:
    empty = {"followers": None, "reach": None, "engagement": None, "posts": None, "synced_at": None}
    if not account_id or not ZERNIO_API_KEY:
        return empty

    cache_key = f"{platform}:{account_id}"
    if not force:
        cached = _METRICS_CACHE.get(cache_key)
        if cached and (time.time() - cached[0]) < _METRICS_TTL:
            return cached[1]

    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}"}
    metrics = dict(empty)

    # 1. Hesab metrikləri (izləyici və paylaşım sayı)
    try:
        r = httpx.get(
            f"{ZERNIO_API_V2}/metrics/accounts",
            headers=headers,
            params={"accountId": account_id, "granularity": "total"},
            timeout=10,
        )
        if r.status_code == 200:
            body = r.json()
            rows = body.get("data") or body.get("rows") or []
            if rows:
                row = rows[0]
                m = row.get("metrics") or row
                followers = m.get("followers") if m.get("followers") is not None else m.get("currentFollowers")
                if followers is not None:
                    metrics["followers"] = _fmt_num(followers)
                posts_count = m.get("posts") if m.get("posts") is not None else m.get("totalPosts")
                if posts_count is not None:
                    metrics["posts"] = _fmt_num(posts_count)
        else:
            print("Zernio v2 metrics/accounts status:", r.status_code, r.text[:200])
    except Exception as error:
        print("Zernio v2 metrics/accounts xətası:", type(error).__name__)

    # 2. Post metrikləri (əhatə, aktivlik, paylaşım sayı)
    try:
        r = httpx.get(
            f"{ZERNIO_API_V2}/metrics/posts",
            headers=headers,
            params={"accountId": account_id, "granularity": "total"},
            timeout=10,
        )
        if r.status_code == 200:
            body = r.json()
            rows = body.get("data") or body.get("posts") or body.get("rows") or []

            if metrics["posts"] is None:
                metrics["posts"] = _fmt_num(len(rows))

            total_reach = 0
            has_reach = False
            eng_rates = []
            for p in rows:
                m = p.get("metrics") or p.get("analytics") or p
                reach_val = m.get("reach")
                if reach_val is None:
                    reach_val = m.get("impressions")
                if reach_val is None:
                    reach_val = m.get("views")
                if reach_val is not None:
                    total_reach += int(reach_val)
                    has_reach = True
                if m.get("engagementRate") is not None:
                    eng_rates.append(float(m["engagementRate"]))

            if has_reach:
                metrics["reach"] = _fmt_num(total_reach)
            if eng_rates:
                metrics["engagement"] = f"{round(sum(eng_rates) / len(eng_rates), 1)}%"
            metrics["synced_at"] = time.strftime("%H:%M")
        else:
            print("Zernio v2 metrics/posts status:", r.status_code, r.text[:200])
    except Exception as error:
        print("Zernio v2 metrics/posts xətası:", type(error).__name__)

    _METRICS_CACHE[cache_key] = (time.time(), metrics)
    return metrics


def _back(platform: str | None, query: str) -> RedirectResponse:
    path = f"/social/{platform}" if platform in PLATFORMS else "/social"
    return RedirectResponse(f"{path}?{query}", status_code=303)


@router.get("/settings/integrations")
@router.get("/social")
def old_social(request: Request):
    """Köhnə ünvan (callback yönləndirmələri də bura gəlir)."""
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
        context={
            "platforms": connected,
            "connected_count": sum(1 for v in connected.values() if v),
            "total_count": len(PLATFORMS),
            "error": ERRORS.get(request.query_params.get("err")),
        },
    )


# DİQQƏT: bu route "/social/{platform}"-dan ƏVVƏL olmalıdır.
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
    if not ZERNIO_API_KEY:
        return _back(platform, "err=no_api_key")
    if too_many_attempts(f"social:{user_id}", limit=10, window=300):
        return _back(platform, "err=too_many")

    try:
        body = {
            "platform": platform,
            "profileId": _get_or_create_profile_id(user_id),
            "redirectUrl": f"{str(request.base_url).rstrip('/')}/social/callback",
        }
        if platform == "facebook":
            body["hostedSelection"] = True
        connection = _zernio("POST", "/connections", json=body)

        if connection.get("authUrl"):
            return RedirectResponse(connection["authUrl"], status_code=303)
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
    """Yalnız seçilmiş hesabı Zernio v2-dən ayırır və bazada sıfırlayır."""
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
            r = httpx.delete(
                f"{ZERNIO_API_V2}/accounts/{account_id}",
                headers={
                    "Authorization": f"Bearer {ZERNIO_API_KEY}",
                    "Idempotency-Key": str(uuid.uuid4()),
                },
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
    force_refresh = request.query_params.get("refresh") == "1"

    return templates.TemplateResponse(
        request=request,
        name="social_platform.html",
        context={
            "platform": platform,
            "platforms": platforms,
            "connected": bool(account_id),
            "account_id": account_id,
            "metrics": _build_metrics(platform, account_id, force=force_refresh),
            "history": _load_social_history(user_id, platform) if account_id else [],
            "ok": request.query_params.get("ok") == "1",
            "error": ERRORS.get(request.query_params.get("err")),
        },
    )