"""Sosial şəbəkə inteqrasiyaları (Zernio API v2): panel, platforma səhifəsi, bağlama və callback."""
import re
import uuid

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from config import ZERNIO_API_KEY, templates
from database import get_user, update_zernio_connection
from security import get_user_id, too_many_attempts

router = APIRouter()

ZERNIO_API_URL = "https://api.zernio.com/v2"
PLATFORMS = ("instagram", "facebook", "tiktok", "youtube")

ERRORS = {
    "no_api_key": "Sistemdə Zernio API açarı qurulmayıb.",
    "connect_failed": "Bağlantı başladıla bilmədi. Bir az sonra yenidən yoxlayın.",
    "limit": "Zernio planının limiti dolub və ya ödəniş tələb olunur.",
    "too_many": "Çox tez-tez cəhd etdiniz. Bir neçə dəqiqə gözləyin.",
    "denied": "Bağlantı tamamlanmadı: icazə verilmədi və ya proses dayandırıldı.",
    "callback_failed": "Bağlantı təsdiqlənmədi. Yenidən cəhd edin.",
    "save_failed": "Bağlantı yadda saxlanmadı. Yenidən cəhd edin.",
}


def _zernio(method: str, path: str, **kwargs) -> dict:
    """Zernio-ya sorğu göndərir, xəta statusunda httpx.HTTPStatusError qaldırır."""
    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}", **kwargs.pop("headers", {})}
    response = httpx.request(method, ZERNIO_API_URL + path, headers=headers,
                             timeout=20, **kwargs)
    response.raise_for_status()
    return response.json()


def _find_profile_id(user_id: str) -> str | None:
    """Hər satıcının Zernio-da öz profili var (externalId ilə tapılır)."""
    found = _zernio("GET", "/profiles", params={"externalId": f"commerai-{user_id}"})
    data = found.get("data") or []
    return data[0]["id"] if data else None


def _get_or_create_profile_id(user_id: str) -> str:
    profile_id = _find_profile_id(user_id)
    if profile_id:
        return profile_id
    name = f"commerai-{user_id}"
    created = _zernio("POST", "/profiles",
                      headers={"Idempotency-Key": str(uuid.uuid4())},
                      json={"name": name, "externalId": name})
    return created["id"]


def _load_user(user_id: str) -> dict:
    try:
        return get_user(user_id) or {}
    except Exception as error:
        print("İstifadəçi oxunmadı:", type(error).__name__)
        return {}


def _back(platform: str | None, query: str) -> RedirectResponse:
    path = f"/social/{platform}" if platform in PLATFORMS else "/social"
    return RedirectResponse(f"{path}?{query}", status_code=303)


@router.get("/social")
def social_dashboard(request: Request):
    """Əsas inteqrasiya paneli."""
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    user = _load_user(user_id)
    connected = {p: bool(user.get(f"{p}_id")) for p in PLATFORMS}
    return templates.TemplateResponse(
        request=request, name="social.html",
        context={"platforms": connected,
                 "error": ERRORS.get(request.query_params.get("err"))},
    )


# DİQQƏT: bu route "/social/{platform}"-dan ƏVVƏL olmalıdır, yoxsa "callback" platforma sayılır.
@router.get("/social/callback")
def social_callback(request: Request):
    """Zernio-dan qayıdış. URL-dəki məlumata güvənmirik, Zernio-dan yoxlayırıq."""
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
    # Başqasının bağlantısını öz hesabına (və ya əksinə) yazdırmaq olmasın
    if (platform not in PLATFORMS
            or connection.get("status") != "connected"
            or not profile_id or connection.get("profileId") != profile_id
            or not account_ids
            or (account_id and account_id not in account_ids)):
        return _back(platform, "err=callback_failed")

    try:
        update_zernio_connection(user_id, platform, account_id or account_ids[0])
    except Exception as error:
        print("Zernio bağlantısı saxlanmadı:", type(error).__name__)
        return _back(platform, "err=save_failed")
    return _back(platform, "ok=1")


@router.get("/social/connect/{platform}")
def connect_platform(request: Request, platform: str):
    """Zernio OAuth axınına yönləndirmə."""
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    if platform not in PLATFORMS:
        return RedirectResponse("/social", status_code=303)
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
            body["hostedSelection"] = True  # səhifə seçimini Zernio göstərir
        connection = _zernio("POST", "/connections", json=body)

        if connection.get("authUrl"):
            return RedirectResponse(connection["authUrl"], status_code=303)
        # Hesab artıq Zernio profilində varsa, authUrl olmadan "connected" gələ bilər
        if connection.get("status") == "connected" and connection.get("accountIds"):
            update_zernio_connection(user_id, platform, connection["accountIds"][0])
            return _back(platform, "ok=1")
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        print("Zernio xətası:", status, error.response.text[:300])
        if status in (402, 403):
            return _back(platform, "err=limit")
    except Exception as error:
        print("Zernio bağlantı xətası:", type(error).__name__)
    return _back(platform, "err=connect_failed")


@router.get("/social/{platform}")
def platform_page(request: Request, platform: str):
    """Platformaya xüsusi səhifə."""
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    if platform not in PLATFORMS:
        return RedirectResponse("/social", status_code=303)

    user = _load_user(user_id)
    return templates.TemplateResponse(
        request=request, name="social_platform.html",
        context={
            "platform": platform,
            "connected": bool(user.get(f"{platform}_id")),
            "ok": request.query_params.get("ok") == "1",
            "error": ERRORS.get(request.query_params.get("err")),
        },
    )