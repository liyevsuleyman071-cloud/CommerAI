"""chat.html üçün: çat səhifəsi və mesaj göndərmək. Yalnız daxil olanlar üçün."""
import os

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse

import plans
from agent import stream_agent
from config import templates
from database import clear_history, get_history, save_message,get_buyer_conversations
from posting import FILE_TYPES, MAX_BYTES, context_for_agent, upload_file
from security import check_rate, get_user_id

router = APIRouter()

# Mesaj limitləri: dəqiqədə 10, saatda 20, gündə 100
SEND_LIMITS = [(10, 60), (20, 3600), (100, 86400)]
LIMIT_MESSAGES = {
    "minute": "Çox sürətli yazırsınız. Bir az gözləyin.",
    "hour": "Saatlıq mesaj limitinə çatdınız (20 mesaj). Bir az sonra yoxlayın.",
    "day": "Gündəlik mesaj limitinə çatdınız (100 mesaj). Sabah davam edin.",
}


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

    buyer_convos = get_buyer_conversations(user_id)

    response = templates.TemplateResponse(
        request=request,
        name="chat.html",
        context={"history": history, "buyer_convos": buyer_convos},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/send")
def send_message(request: Request, message: str = Form()):
    """Cavabı düz mətn axını kimi göndərir. Səhifədəki JavaScript onu parça-parça oxuyur."""
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)

    message = message.strip()[:2000]
    if not message:
        return PlainTextResponse("")

    limited, reason = check_rate(f"send:{user_id}", SEND_LIMITS)
    if limited:
        return PlainTextResponse(
            LIMIT_MESSAGES.get(reason, "Çox mesaj göndərdiniz."),
            status_code=429,
        )

    if not plans.has_feature(user_id, "chat"):
        return PlainTextResponse("Sizin paketdə AI köməkçi bağlıdır.", status_code=403)
    if not plans.try_use(user_id, "chat_daily"):
        return PlainTextResponse("Bugünkü AI mesaj limitiniz dolub. Ayarlar → Paket bölməsinə baxın.",
                                 status_code=429)

    base_url = str(request.base_url).rstrip("/")

    def generate():
        parts = []
        try:
            history = get_history(user_id, limit=10)
            agent_message = message + context_for_agent(user_id)
            for piece in stream_agent(user_id, base_url, history, agent_message):
                parts.append(piece)
                yield piece
        except Exception as error:
            print("Agent xətası:", type(error).__name__, error)
            if not parts:
                plans.give_back(user_id, "chat_daily")
            yield ("\n\n[Cavab yarımçıq qaldı]" if parts
                   else "Hazırda cavab verə bilmirəm, bir az sonra yoxlayın.")
            return

        answer = "".join(parts).strip()
        if answer:
            try:
                save_message(user_id, message, answer)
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
    if file.content_type not in FILE_TYPES:
        return PlainTextResponse("Yalnız JPG, PNG, WEBP, MP4, MOV, WEBM", status_code=400)
    size = file.file.seek(0, os.SEEK_END)
    file.file.seek(0)
    if not 0 < size <= MAX_BYTES:
        return PlainTextResponse("Fayl boşdur və ya 200 MB-dan böyükdür", status_code=400)
    limited, _ = check_rate(f"upload:{user_id}", [(20, 3600)])
    if limited:
        return PlainTextResponse("Çox fayl yüklədiniz, bir az gözləyin", status_code=429)
    name = os.path.basename(file.filename or "fayl")[:80].replace("[", "(").replace("]", ")")
    try:
        item = upload_file(user_id, name, file.content_type, file.file, size)
    except Exception as error:
        print("Fayl yüklənmədi:", type(error).__name__)
        return PlainTextResponse("Fayl yüklənmədi, yenidən yoxlayın", status_code=502)
    return JSONResponse({"name": item["name"], "type": item["type"]})


@router.post("/chat/clear")
def clear_chat(request: Request):
    """Söhbəti təmizləyir: yalnız daxil olmuş istifadəçinin öz mesajları silinir."""
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)
    try:
        clear_history(user_id)
    except Exception as error:
        print("Söhbət silinmədi:", type(error).__name__)
        return PlainTextResponse("Silinmədi, yenidən yoxlayın", status_code=500)
    return PlainTextResponse("")