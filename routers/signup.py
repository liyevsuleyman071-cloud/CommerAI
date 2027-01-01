"""signup.html üçün: qeydiyyat səhifəsi və yeni hesab yaratmaq."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from config import templates
from database import create_user, find_user
from security import (check_rate, clean_phone, get_client_ip, get_user_id, hash_password, login_user)

router = APIRouter()


def show_error(request: Request, message: str, status: int = 400):
    return templates.TemplateResponse(
        request=request, name="signup.html",
        context={"error": message}, status_code=status,
    )


@router.get("/signup")
def signup_page(request: Request):
    if get_user_id(request):
        return RedirectResponse("/chat", status_code=303)
    return templates.TemplateResponse(request=request, name="signup.html")


@router.post("/signup")
def signup_submit(
    request: Request,
    # Parametr adları HTML-dəki name="..." ilə eyni olmalıdır
    phone: str = Form(),
    username: str = Form(),
    password: str = Form(),
    password_again: str = Form(),
    shop_name: str = Form(""),
):
    ip = get_client_ip(request)
    limited, _ = check_rate(f"signup:{ip}", [(5, 600), (15, 3600)])
    if limited:
        return show_error(request, "Çox cəhd etdiniz. Bir az sonra yenidən yoxlayın.", 429)

    # 1. Daxil edilənləri yoxlayırıq (brauzer yoxlaması kifayət deyil)
    phone = clean_phone(phone)
    username = username.strip()
    shop_name = " ".join(shop_name.split())[:60]
    if not phone:
        return show_error(request, "Nömrə düzgün deyil")
    if not 3 <= len(username) <= 100:
        return show_error(request, "İstifadəçi adı 3-100 simvol olmalıdır")
    if len(password) < 8 or len(password.encode()) > 72:
        return show_error(request, "Şifrə ən azı 8 simvol olmalı və çox uzun olmamalıdır")
    if password != password_again:
        return show_error(request, "Şifrələr eyni deyil")

    # 2. Nömrə boşdursa hesab yaradırıq
    if find_user(phone):
        return show_error(request, "Bu nömrə ilə qeydiyyat mümkün deyil", 409)
    try:
        user = create_user(phone, username, hash_password(password), shop_name)
    except Exception as error:  # məsələn, baza xətası və ya eyni anda iki qeydiyyat
        print("Qeydiyyat xətası:", type(error).__name__, getattr(error, "code", ""), getattr(error, "message", ""))
        return show_error(request, "Qeydiyyat alınmadı, yenidən yoxlayın", 500)

    # 3. Dərhal daxil edirik
    response = RedirectResponse("/chat", status_code=303)
    login_user(response, user["id"])
    return response