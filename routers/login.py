"""login.html üçün: girişi göstərmək, yoxlamaq və çıxış."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from config import COOKIE_SECURE, invalidate_name, templates
from database import find_user
from security import (COOKIE_NAME, clean_phone, get_client_ip, get_user_id, login_user,
                      too_many_attempts, verify_password)

router = APIRouter()  # bu faylın ünvanları bura yığılır, main.py onu qoşur


def show_error(request: Request, message: str, status: int):
    """Giriş səhifəsini xəta mesajı ilə yenidən göstərir."""
    return templates.TemplateResponse(
        request=request, name="login.html",
        context={"error": message}, status_code=status,
    )


@router.get("/login")
def login_page(request: Request):
    if get_user_id(request):  # artıq daxil olubsa
        return RedirectResponse("/chat", status_code=303)
    return templates.TemplateResponse(request=request, name="login.html")


@router.post("/login")
def login_submit(request: Request, phone: str = Form(), password: str = Form()):
    phone = clean_phone(phone)
    if not phone:
        return show_error(request, "Nömrə düzgün deyil", 400)

    ip = get_client_ip(request)
    if (
        too_many_attempts(f"login_ip:{ip}", limit=25, window=300)
        or too_many_attempts(f"login:{ip}:{phone}", limit=6, window=300)
    ):
        return show_error(request, "Çox cəhd etdiniz. 5 dəqiqə sonra yoxlayın.", 429)

    user = find_user(phone)
    # Nömrə səhv, yoxsa şifrə səhv olduğunu demirik ki, kimin qeydiyyatda olduğu bilinməsin
    if not verify_password(password, user["password-hash"] if user else None):
        return show_error(request, "Nömrə və ya şifrə yanlışdır!", 401)

    if user.get("is_blocked"):
        return show_error(request, "Hesabınız bloklanıb.", 403)

    response = RedirectResponse("/chat", status_code=303)
    login_user(response, user["id"])
    return response


@router.post("/logout")
def logout(request: Request):
    user_id = get_user_id(request)
    if user_id:
        invalidate_name(user_id)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE_NAME, httponly=True, secure=COOKIE_SECURE, samesite="lax")
    return response