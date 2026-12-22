"""Sosial şəbəkə idarəetməsi: ümumi YouTube hesabının saxlanması."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from config import templates
from database import get_youtube_account, update_youtube_account
from security import get_user_id

router = APIRouter()


@router.get("/social")
def social_page(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    account = None
    try:
        account = get_youtube_account(user_id)
    except Exception as error:
        print("YouTube hesabı oxunmadı:", type(error).__name__)

    ok = request.query_params.get("ok") == "1"
    err = request.query_params.get("err")
    response = templates.TemplateResponse(
        request=request,
        name="social.html",
        context={
            "account": account,
            "ok": ok,
            "err": err,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/social/youtube")
def save_youtube_account(
    request: Request,
    youtube_channel: str = Form(""),
    youtube_api_key: str = Form(""),
):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    channel = youtube_channel.strip()[:255] or None
    api_key = youtube_api_key.strip()[:255] or None

    try:
        update_youtube_account(user_id, channel, api_key)
    except Exception as error:
        print("YouTube hesabı saxlanmadı:", type(error).__name__)
        return RedirectResponse("/social?err=1", status_code=303)

    return RedirectResponse("/social?ok=1", status_code=303)