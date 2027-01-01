"""Platforma səhifəsindəki paylaşım bölməsi: fayl yükləmə, növbə, AI mətn və IG/FB trigger söz."""
import os

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import plans
import posting
from database import client
from security import check_rate, get_user_id, sniff_image_mime

router = APIRouter()


class NewPost(BaseModel):
    file_ids: list[str]
    caption: str = ""
    publish_at: str
    options: dict = {}
    trigger_keyword: str = ""
    trigger_reply: str = ""


class Reschedule(BaseModel):
    publish_at: str


class Hint(BaseModel):
    hint: str


def _fail(message: str, status: int = 400):
    return JSONResponse({"error": message}, status_code=status)


def _save_post_trigger(user_id: str, platform: str, post_id: str | None, keyword: str, reply_text: str) -> None:
    kw = (keyword or "").strip().lower()[:60]
    rp = (reply_text or "").strip()[:1000]
    if platform not in ("instagram", "facebook") or not (kw and rp):
        return
    if not plans.has_feature(user_id, "comment_trigger"):
        return
    try:
        client().table("comment_triggers").insert({
            "seller_id": str(user_id),
            "platform": platform,
            "post_id": str(post_id) if post_id else None,
            "keyword": kw,
            "reply_text": rp,
            "is_active": True,
        }).execute()
    except Exception as error:
        print("Trigger saxlanmadı:", type(error).__name__, error)


def _run(request: Request, platform: str, action, limit: tuple[str, int] | None = None, feature: str | None = None):
    user_id = get_user_id(request)
    if not user_id:
        return _fail("Daxil olmalısınız.", 401)
    if platform not in posting.PLATFORMS:
        return _fail("Platforma tanınmadı.", 404)
    if feature and not plans.has_feature(user_id, feature):
        return _fail("Sizin paketdə planlı paylaşım bağlıdır.", 403)
    if limit and check_rate(f"{limit[0]}:{user_id}", [(limit[1], 3600)])[0]:
        return _fail("Saatlıq limitə çatdınız, bir az sonra yoxlayın.", 429)
    try:
        return JSONResponse(action(user_id), headers={"Cache-Control": "no-store"})
    except posting.PostError as error:
        return _fail(str(error))
    except Exception as error:
        print("Paylaşım xətası:", type(error).__name__)
        return _fail("Alınmadı, yenidən yoxlayın.", 500)


@router.post("/social/{platform}/upload")
def upload(request: Request, platform: str, file: UploadFile = File()):
    def action(user_id):
        if file.content_type not in posting.FILE_TYPES:
            raise posting.PostError("Yalnız JPG, PNG, WEBP, MP4, MOV, WEBM.")
        size = file.file.seek(0, os.SEEK_END)
        file.file.seek(0)
        if not 0 < size <= posting.MAX_BYTES:
            raise posting.PostError("Fayl boşdur və ya 200 MB-dan böyükdür.")
        if file.content_type.startswith("image/"):
            head = file.file.read(16)
            file.file.seek(0)
            if not sniff_image_mime(head):
                raise posting.PostError("Şəkil faylı etibarsızdır.")
        name = os.path.basename(file.filename or "fayl")[:80].replace("[", "(").replace("]", ")")
        item = posting.upload_file(user_id, name, file.content_type, file.file, size)
        return {"file_id": item["file_id"]}
    return _run(request, platform, action, ("upload", 60), feature="posting")


@router.get("/social/{platform}/posts")
def queue(request: Request, platform: str):
    return _run(request, platform, lambda uid: {"items": posting.list_posts(uid, platform)})


@router.post("/social/{platform}/posts")
def create(request: Request, platform: str, data: NewPost):
    def action(user_id):
        post = posting.create_post(user_id, platform, data.file_ids, data.caption,
                                   data.publish_at, data.options)
        post_id = post.get("id")
        if data.trigger_keyword.strip() and data.trigger_reply.strip():
            _save_post_trigger(user_id, platform, post_id, data.trigger_keyword, data.trigger_reply)
        return {"id": post_id}
    return _run(request, platform, action, ("post", 50), feature="posting")


@router.post("/social/{platform}/posts/{post_id}/cancel")
def cancel(request: Request, platform: str, post_id: str):
    def action(user_id):
        posting.cancel_post(user_id, platform, post_id)
        return {"ok": True}
    return _run(request, platform, action)


@router.post("/social/{platform}/posts/{post_id}/time")
def change_time(request: Request, platform: str, post_id: str, data: Reschedule):
    def action(user_id):
        posting.reschedule_post(user_id, platform, post_id, data.publish_at)
        return {"ok": True}
    return _run(request, platform, action)


@router.post("/social/{platform}/caption")
def caption(request: Request, platform: str, data: Hint):
    def action(user_id):
        if not data.hint.strip():
            raise posting.PostError("Əvvəlcə mətn qutusuna qısa fikir yazın (məs: yeni çanta, 25 AZN).")
        if not plans.try_use(user_id, "chat_daily"):
            raise posting.PostError("Bugünkü AI limitiniz dolub.")
        try:
            return {"caption": posting.ai_caption(platform, data.hint)}
        except Exception:
            plans.give_back(user_id, "chat_daily")
            raise
    return _run(request, platform, action, ("caption", 20), feature="posting")