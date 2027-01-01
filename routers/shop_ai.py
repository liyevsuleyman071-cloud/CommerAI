"""Public mağaza AI balonu: mətn + şəkil/sənəd dəstəyi və keçici (TTL) yaddaş."""
import base64
import os
import re
import threading
import time
from collections import OrderedDict

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import plans
from agent import ask_buyer_agent
from config import SITE_BASE_URL, is_retryable_ai_error
from database import get_user_by_slug
from security import get_client_ip, sniff_image_mime, too_many_attempts

router = APIRouter()

_VID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
AI_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
AI_TEXT_EXTS = {".txt", ".md", ".csv", ".json"}
MAX_IMG_BYTES = 5 * 1024 * 1024
MAX_DOC_BYTES = 150 * 1024

# Keçici yaddaş: (seller_id, visitor_id) -> [(timestamp, {"message": ..., "answer": ...}), ...]
_SHOP_MEMORY: OrderedDict[tuple[str, str], list[tuple[float, dict]]] = OrderedDict()
_MEM_LOCK = threading.Lock()
_MEMORY_TTL = 2 * 60 * 60  # 2 saat
_MEMORY_MAX_MSGS = 12
_MEMORY_MAX_VISITORS = 5000


def _clean_vid(raw: str | None) -> str:
    v = (raw or "").strip()
    return v if _VID_RE.fullmatch(v) else ""


def _mem_get(seller_id: str, vid: str, limit: int = 6) -> list[dict]:
    if not vid:
        return []
    key = (seller_id, vid)
    now = time.time()
    with _MEM_LOCK:
        raw = _SHOP_MEMORY.get(key)
        if not raw:
            return []
        items = [(ts, m) for ts, m in raw if now - ts < _MEMORY_TTL]
        if items:
            _SHOP_MEMORY[key] = items[-_MEMORY_MAX_MSGS:]
            _SHOP_MEMORY.move_to_end(key)
        else:
            _SHOP_MEMORY.pop(key, None)
        return [m for _, m in items[-limit:]]


def _mem_add(seller_id: str, vid: str, user_msg: str, answer: str) -> None:
    if not vid or (not user_msg and not answer):
        return
    key = (seller_id, vid)
    now = time.time()
    with _MEM_LOCK:
        raw = _SHOP_MEMORY.get(key, [])
        items = [(ts, m) for ts, m in raw if now - ts < _MEMORY_TTL]
        items.append((now, {"message": user_msg, "answer": answer}))
        _SHOP_MEMORY[key] = items[-_MEMORY_MAX_MSGS:]
        _SHOP_MEMORY.move_to_end(key)
        while len(_SHOP_MEMORY) > _MEMORY_MAX_VISITORS:
            _SHOP_MEMORY.popitem(last=False)


@router.get("/api/shop/{slug}/history")
def shop_chat_history(slug: str, visitor_id: str = ""):
    vid = _clean_vid(visitor_id)
    if not vid:
        return {"messages": []}

    seller = get_user_by_slug(slug)
    if not seller:
        return JSONResponse({"error": "Mağaza tapılmadı."}, status_code=404)

    rows = _mem_get(str(seller["id"]), vid, limit=_MEMORY_MAX_MSGS)
    return {
        "messages": [
            {"user": r.get("message") or "", "ai": r.get("answer") or ""}
            for r in rows
        ]
    }


@router.post("/api/shop/{slug}/chat")
async def shop_chat(request: Request, slug: str):
    client_ip = get_client_ip(request)
    if too_many_attempts(f"shop_ai:{client_ip}", limit=20, window=300):
        return JSONResponse({"error": "Çox tez-tez sorğu göndərdiniz. Bir az gözləyin."}, status_code=429)

    seller = await run_in_threadpool(get_user_by_slug, slug)
    if not seller:
        return JSONResponse({"error": "Mağaza tapılmadı."}, status_code=404)

    ctype = (request.headers.get("content-type") or "").lower()
    msg = ""
    vid = ""
    images: list[str] = []
    doc_text = ""
    label = ""

    if "multipart/form-data" in ctype:
        form = await request.form()
        msg = str(form.get("message") or "").strip()[:500]
        vid = _clean_vid(str(form.get("visitor_id") or ""))
        up = form.get("file")
        if up is not None and hasattr(up, "read") and getattr(up, "filename", ""):
            data = await up.read(MAX_IMG_BYTES + 1)
            name = os.path.basename(up.filename)[:60]
            ext = os.path.splitext(name)[1].lower()
            fct = (getattr(up, "content_type", "") or "").lower()
            if fct in AI_IMAGE_TYPES:
                if len(data) > MAX_IMG_BYTES:
                    return JSONResponse({"error": "Şəkil 5 MB-dan böyükdür."}, status_code=400)
                if data:
                    real_mime = sniff_image_mime(data)
                    if not real_mime:
                        return JSONResponse({"error": "Şəkil faylı etibarsızdır."}, status_code=400)
                    b64 = base64.b64encode(data).decode("ascii")
                    images.append(f"data:{real_mime};base64,{b64}")
                    label = f"[Şəkil: {name}]"
            elif ext in AI_TEXT_EXTS:
                if len(data) > MAX_DOC_BYTES:
                    return JSONResponse({"error": "Sənəd 150 KB-dan böyükdür."}, status_code=400)
                if data:
                    txt = data.decode("utf-8", errors="ignore").strip()[:4000]
                    if txt:
                        doc_text = f"\n[Sənəd: {name}]\n{txt}\n"
                        label = f"[Sənəd: {name}]"
            else:
                return JSONResponse({"error": "Bu fayl tipi dəstəklənmir."}, status_code=400)
    else:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Yanlış sorğu formatı."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "Yanlış sorğu formatı."}, status_code=400)
        msg = str(body.get("message") or "").strip()[:500]
        vid = _clean_vid(body.get("visitor_id"))

    if not msg and not images and not doc_text:
        return JSONResponse({"error": "Mesaj və ya fayl göndərin."}, status_code=400)

    seller_id = str(seller["id"])
    allowed = await run_in_threadpool(
        lambda: plans.has_feature(seller_id, "shop_ai") and plans.try_use(seller_id, "replies_monthly")
    )
    if not allowed:
        return JSONResponse(
            {"error": "AI köməkçi hazırda əlçatan deyil. Satıcıya birbaşa yazın."},
            status_code=403,
        )

    history = _mem_get(seller_id, vid, limit=6)
    base_url = (SITE_BASE_URL or str(request.base_url)).rstrip("/")
    prompt_msg = (msg or "Bu şəkildəki məhsul mağazanızda varmı?") + doc_text
    stored_msg = (msg + (" " + label if label else "")).strip()

    try:
        answer = await run_in_threadpool(
            ask_buyer_agent,
            seller_id,
            base_url,
            prompt_msg,
            history=history,
            images=images,
            sender_id=vid,
        )
        if vid:
            _mem_add(seller_id, vid, stored_msg, answer)
        return {"answer": answer}
    except Exception as error:
        await run_in_threadpool(plans.give_back, seller_id, "replies_monthly")
        if is_retryable_ai_error(error):
            return JSONResponse({"error": "AI hazırda yüklüdür. 1 dəqiqə sonra yenidən yoxlayın."}, status_code=429)
        print("Shop AI xətası:", type(error).__name__, error)
        return JSONResponse({"error": "Cavab hazırlana bilmədi."}, status_code=500)