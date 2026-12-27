"""Ayarlar: sayt rəngi (brauzerdə) və satıcının mağaza məlumatları (bazada)."""
import re

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

import plans
from config import invalidate_name, templates
from database import get_user, update_store_info
from security import get_user_id

router = APIRouter()

_TELEGRAM_RE = re.compile(
    r"^(?:(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/|@)"
    r"([A-Za-z0-9_]{4,32}|\+[A-Za-z0-9_-]{8,64})/?$",
    re.IGNORECASE,
)


def _clean_telegram_url(value: str) -> str | None:
    """'@ad', 't.me/ad' və ya tam link -> 'https://t.me/ad'. Boşdursa '', səhvdirsə None."""
    value = (value or "").strip()
    if not value:
        return ""
    match = _TELEGRAM_RE.match(value)
    return f"https://t.me/{match.group(1)}" if match else None


def _render(request: Request, store: dict | None, error: str | None = None,
            ok: bool = False, status: int = 200):
    response = templates.TemplateResponse(
        request=request, name="settings.html",
        context={"store": store, "ok": ok, "error": error},
        status_code=status,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/settings")
def settings_page(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    try:
        store = get_user(user_id)
    except Exception as error:
        print("Mağaza ayarları oxunmadı:", type(error).__name__)
        store = None
    error = None if store else "Mağaza məlumatları oxunmadı. Səhifəni yeniləyin."
    return _render(request, store, error=error,
                   ok=request.query_params.get("ok") == "1")


@router.get("/settings/plan")
def plan_page(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(
        request=request, name="plan.html", headers={"Cache-Control": "no-store"},
        context={"mine": plans.access(user_id), "usage": plans.usage(user_id),
                 "plans": list(plans.all_plans().values()),
                 "limit_names": plans.LIMITS, "feature_names": plans.FEATURES},
    )


@router.post("/settings/store")
def save_store_info(
    request: Request,
    delivery_info: str = Form(""),
    work_hours: str = Form(""),
    bio: str = Form(""),
    telegram_url: str = Form(""),
    shop_name: str = Form(""),
):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    # Xəta olarsa, yazılanlar itməsin deyə formaya geri qaytarırıq
    store = {
        "shop_name": " ".join(shop_name.split())[:60],
        "delivery_info": delivery_info.strip()[:500],
        "work_hours": work_hours.strip()[:200],
        "bio": bio.strip()[:1000],
        "telegram_url": telegram_url.strip()[:500],
    }
    telegram = _clean_telegram_url(store["telegram_url"])
    if telegram is None:
        return _render(request, store, status=400,
                       error="Telegram linki düzgün deyil. Nümunə: @username və ya t.me/username")

    try:
        update_store_info(user_id, store["delivery_info"], store["work_hours"],
                          store["bio"], telegram, store["shop_name"])
        invalidate_name(user_id)
    except Exception as error:
        print("Mağaza məlumatları saxlanmadı:", type(error).__name__)
        return _render(request, store, status=500,
                       error="Yadda saxlanmadı, yenidən yoxlayın.")

    return RedirectResponse("/settings?ok=1", status_code=303)