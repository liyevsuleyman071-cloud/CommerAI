"""chat.html üçün: çat səhifəsi və şəkil/sənədli mesaj göndərmək."""
import base64
import os

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse

import plans
from agent import stream_agent
from config import SITE_BASE_URL, templates
from database import clear_history, get_buyer_conversations, get_history, save_message
from posting import FILE_TYPES, MAX_BYTES, context_for_agent, upload_file
from security import check_rate, get_user_id, sniff_image_mime

router = APIRouter()

SEND_LIMITS = [(10, 60), (20, 3600), (100, 86400)]
LIMIT_MESSAGES = {
    "minute": "Çox sürətli yazırsınız. Bir az gözləyin.",
    "hour": "Saatlıq mesaj limitinə çatdınız (20 mesaj). Bir az sonra yoxlayın.",
    "day": "Gündəlik mesaj limitinə çatdınız (100 mesaj). Sabah davam edin.",
}

AI_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
AI_TEXT_EXTS = {".txt", ".md", ".csv", ".json"}
MAX_AI_IMG_BYTES = 5 * 1024 * 1024
MAX_AI_DOC_BYTES = 200 * 1024


def _extract_attachments(files: list[UploadFile]) -> tuple[list[str], str, list[str], str]:
    """Şəkilləri data URL-ə, mətn sənədlərini prompt parçasına çevirir."""
    images: list[str] = []
    doc_parts: list[str] = []
    labels: list[str] = []
    last_error = ""

    for f in (files or [])[:4]:
        if not f or not f.filename:
            continue
        ct = (f.content_type or "").lower()
        name = os.path.basename(f.filename)[:80]
        ext = os.path.splitext(name)[1].lower()
        data = f.file.read(MAX_AI_IMG_BYTES + 1)
        if not data:
            continue
        if ct in AI_IMAGE_TYPES:
            if len(data) > MAX_AI_IMG_BYTES:
                last_error = f"'{name}' şəkli 5 MB-dan böyükdür."
            elif len(images) < 3:
                real_mime = sniff_image_mime(data)
                if real_mime:
                    b64 = base64.b64encode(data).decode("ascii")
                    images.append(f"data:{real_mime};base64,{b64}")
                    labels.append(f"[Şəkil: {name}]")
                else:
                    last_error = f"'{name}' etibarlı şəkil faylı deyil."
        elif ext in AI_TEXT_EXTS:
            if len(data) > MAX_AI_DOC_BYTES:
                last_error = f"'{name}' sənədi 200 KB-dan böyükdür."
            else:
                text = data.decode("utf-8", errors="ignore").strip()[:6000]
                if text:
                    doc_parts.append(f"\n[Sənəd: {name}]\n{text}\n")
                    labels.append(f"[Sənəd: {name}]")
        else:
            last_error = f"'{name}' fayl tipi dəstəklənmir."

    return images, "".join(doc_parts), labels, last_error


@router.get("/chat")
def chat_page(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    try:
        history = get_history(user_id)
    except Exception as error:
        print("Tarixçə oxunmadı:", type(error).__name__)
        history = []

    try:
        buyer_convos = get_buyer_conversations(user_id)
    except Exception as error:
        print("Alıcı söhbətləri oxunmadı:", type(error).__name__)
        buyer_convos = []

    response = templates.TemplateResponse(
        request=request,
        name="chat.html",
        context={"history": history, "buyer_convos": buyer_convos},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/send")
def send_message(
    request: Request,
    message: str = Form(""),
    files: list[UploadFile] = File(default=[]),
):
    """Mətn + şəkil/sənəd dəstəyi ilə stream cavab."""
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)

    limited, reason = check_rate(f"send:{user_id}", SEND_LIMITS)
    if limited:
        return PlainTextResponse(LIMIT_MESSAGES.get(reason, "Çox mesaj göndərdiniz."), status_code=429)

    if not plans.has_feature(user_id, "chat"):
        return PlainTextResponse("Sizin paketdə AI köməkçi bağlıdır.", status_code=403)

    message = (message or "").strip()[:2000]
    images, doc_text, labels, att_error = _extract_attachments(files)
    if not message and not images and not doc_text:
        if att_error:
            return PlainTextResponse(att_error, status_code=400)
        return PlainTextResponse("")

    if not plans.try_use(user_id, "chat_daily"):
        return PlainTextResponse("Bugünkü AI mesaj limitiniz dolub. Ayarlar → Paket bölməsinə baxın.", status_code=429)

    base_url = (SITE_BASE_URL or str(request.base_url)).rstrip("/")
    display_msg = (message + (" " + " ".join(labels) if labels else "")).strip()

    def generate():
        parts = []
        try:
            history = get_history(user_id, limit=10)
            agent_message = (message or "Bu fayla baxıb kömək et.") + doc_text + context_for_agent(user_id)
            for piece in stream_agent(user_id, base_url, history, agent_message, images=images):
                parts.append(piece)
                yield piece
        except Exception as error:
            print("Agent xətası:", type(error).__name__, error)
            if not parts:
                plans.give_back(user_id, "chat_daily")
            yield ("\n\n[Cavab yarımçıq qaldı]" if parts else "Hazırda cavab verə bilmirəm, bir az sonra yoxlayın.")
            return

        answer = "".join(parts).strip()
        if answer:
            try:
                save_message(user_id, display_msg, answer)
            except Exception as error:
                print("Mesaj saxlanmadı:", type(error).__name__)

    return StreamingResponse(
        generate(),
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat/upload")
def upload(request: Request, file: UploadFile = File()):
    """Paylaşılacaq şəkil və ya video."""
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)
    limited, _ = check_rate(f"upload:{user_id}", [(20, 3600)])
    if limited:
        return PlainTextResponse("Çox fayl yüklədiniz, bir az gözləyin", status_code=429)
    if file.content_type not in FILE_TYPES:
        return PlainTextResponse("Yalnız JPG, PNG, WEBP, MP4, MOV, WEBM", status_code=400)
    size = file.file.seek(0, os.SEEK_END)
    file.file.seek(0)
    if not 0 < size <= MAX_BYTES:
        return PlainTextResponse("Fayl boşdur və ya 200 MB-dan böyükdür", status_code=400)
    if file.content_type.startswith("image/"):
        head = file.file.read(16)
        file.file.seek(0)
        if not sniff_image_mime(head):
            return PlainTextResponse("Şəkil faylı etibarsızdır", status_code=400)
    name = os.path.basename(file.filename or "fayl")[:80].replace("[", "(").replace("]", ")")
    try:
        item = upload_file(user_id, name, file.content_type, file.file, size)
    except Exception as error:
        print("Fayl yüklənmədi:", type(error).__name__)
        return PlainTextResponse("Fayl yüklənmədi, yenidən yoxlayın", status_code=502)
    return JSONResponse({"name": item["name"], "type": item["type"]})


@router.post("/chat/clear")
def clear_chat(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)
    try:
        clear_history(user_id)
    except Exception as error:
        print("Söhbət silinmədi:", type(error).__name__)
        return PlainTextResponse("Silinmədi, yenidən yoxlayın", status_code=500)
    return PlainTextResponse("")