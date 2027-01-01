"""Profil səhifəsi: istifadəçi məlumatları və adı dəyişmək."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from config import invalidate_name, templates
from database import count_messages, count_products, get_user, update_user_name
from security import get_user_id

router = APIRouter()


def _render_profile(request: Request, user_id: str, error: str | None = None, ok: bool = False):
    try:
        user = get_user(user_id)
        product_count = count_products(user_id)
        message_count = count_messages(user_id)
    except Exception as error_obj:
        print("Profil oxunmadı:", type(error_obj).__name__)
        user = None
        product_count = 0
        message_count = 0

    if not user:
        return RedirectResponse("/login", status_code=303)

    response = templates.TemplateResponse(
        request=request, name="profile.html",
        context={
            "user": user,
            "product_count": product_count,
            "message_count": message_count,
            "error": error,
            "ok": ok,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/profile")
def old_profile(request: Request):
    """Köhnə ünvan."""
    query = request.url.query
    return RedirectResponse("/settings/profile" + (f"?{query}" if query else ""), status_code=303)


@router.get("/settings/profile")
def profile_page(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    err_code = request.query_params.get("err")
    if err_code == "name":
        error = "Ad 3-100 simvol arasında olmalıdır"
    elif err_code == "save":
        error = "Ad yenilənmədi. Yenidən yoxlayın."
    else:
        error = None
    ok = request.query_params.get("ok") == "1"
    return _render_profile(request, user_id, error=error, ok=ok)


@router.post("/profile/name")
def update_name(request: Request, name: str = Form()):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    name = name.strip()
    if not 3 <= len(name) <= 100:
        return RedirectResponse("/settings/profile?err=name", status_code=303)
    try:
        update_user_name(user_id, name)
        invalidate_name(user_id)
    except Exception as error:
        print("Ad yenilənmədi:", type(error).__name__)
        return RedirectResponse("/settings/profile?err=save", status_code=303)
    return RedirectResponse("/settings/profile?ok=1", status_code=303)