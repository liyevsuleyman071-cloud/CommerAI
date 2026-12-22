"""Ayarlar: sayt rəngi (brauzerdə) və satıcının mağaza məlumatları (bazada)."""
import re
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from config import templates
from database import get_user, update_store_info
from security import get_user_id

router = APIRouter()

_DOMAIN_RE = re.compile(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s]*)?$")


def _clean_social_url(u: str) -> str:
    val = (u or "").strip()[:500]
    if not val:
        return ""
    if val.startswith(("http://", "https://")):
        return val
    if _DOMAIN_RE.match(val):
        return "https://" + val
    return ""


@router.get("/settings")
def settings_page(request: Request):
    user_id = get_user_id(request)
    store = None
    if user_id:
        try:
            store = get_user(user_id)
        except Exception as error:
            print("Mağaza ayarları oxunmadı:", type(error).__name__)
            store = None
    ok = request.query_params.get("ok") == "1"
    response = templates.TemplateResponse(
        request=request, name="settings.html",
        context={"store": store, "ok": ok},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/settings/store")
def save_store_info(
    request: Request,
    delivery_info: str = Form(""),
    work_hours: str = Form(""),
    bio: str = Form(""),
    instagram_url: str = Form(""),
    tiktok_url: str = Form(""),
    youtube_url: str = Form(""),
    telegram_url: str = Form(""),
):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    try:
        update_store_info(
            user_id,
            delivery_info.strip()[:500],
            work_hours.strip()[:200],
            bio.strip()[:1000],
            _clean_social_url(instagram_url),
            _clean_social_url(tiktok_url),
            _clean_social_url(youtube_url),
            _clean_social_url(telegram_url),
        )
    except Exception as error:
        print("Mağaza məlumatları saxlanmadı:", type(error).__name__)
        return RedirectResponse("/settings", status_code=303)

    return RedirectResponse("/settings?ok=1", status_code=303)