"""Public mağaza AI balonu endpoint-i: söhbət tarixçəsini social_messages (platform='shop') cədvəlində saxlayır."""
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import plans
from agent import ask_buyer_agent
from config import is_retryable_ai_error
from database import get_dm_chat, get_user_by_slug, save_social_message
from security import too_many_attempts

router = APIRouter()

_VID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _clean_vid(raw: str | None) -> str:
    v = (raw or "").strip()
    return v if _VID_RE.fullmatch(v) else ""


class ShopChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    visitor_id: str | None = Field(default=None, max_length=64)


@router.get("/api/shop/{slug}/history")
def shop_chat_history(slug: str, visitor_id: str = ""):
    vid = _clean_vid(visitor_id)
    if not vid:
        return {"messages": []}

    seller = get_user_by_slug(slug)
    if not seller:
        return JSONResponse({"error": "Mağaza tapılmadı."}, status_code=404)

    try:
        rows = get_dm_chat(str(seller["id"]), "shop", vid, limit=12)
    except Exception as error:
        print("Shop AI tarixçə xətası:", type(error).__name__)
        rows = []

    messages = [
        {"user": r.get("incoming_text") or "", "ai": r.get("reply_text") or ""}
        for r in rows
    ]
    return {"messages": messages}


@router.post("/api/shop/{slug}/chat")
def shop_chat(request: Request, slug: str, body: ShopChatBody):
    client_ip = request.client.host if request.client else "unknown"
    if too_many_attempts(f"shop_ai:{client_ip}", limit=20, window=300):
        return JSONResponse({"error": "Çox tez-tez sorğu göndərdiniz. Bir az gözləyin."}, status_code=429)

    seller = get_user_by_slug(slug)
    if not seller:
        return JSONResponse({"error": "Mağaza tapılmadı."}, status_code=404)

    seller_id = str(seller["id"])
    if not plans.has_feature(seller_id, "shop_ai") or not plans.try_use(seller_id, "replies_monthly"):
        return JSONResponse(
            {"error": "AI köməkçi hazırda əlçatan deyil. Satıcıya birbaşa yazın."},
            status_code=403,
        )

    msg = body.message.strip()
    vid = _clean_vid(body.visitor_id)
    history = []
    if vid:
        try:
            rows = get_dm_chat(seller_id, "shop", vid, limit=6)
            history = [
                {"message": r["incoming_text"], "answer": r["reply_text"]}
                for r in rows
                if r.get("incoming_text") and r.get("reply_text")
            ]
        except Exception as error:
            print("Shop AI history read xətası:", type(error).__name__)

    base_url = str(request.base_url).rstrip("/")
    try:
        answer = ask_buyer_agent(seller_id, base_url, msg, history=history)
        if vid:
            save_social_message({
                "seller_id": seller_id,
                "platform": "shop",
                "event_type": "dm",
                "sender_id": vid,
                "incoming_text": msg,
                "reply_channel": "dm",
                "reply_text": answer,
                "is_relevant": True,
                "sent_link": True,
                "status": "replied",
            })
        return {"answer": answer}
    except Exception as error:
        if is_retryable_ai_error(error):
            return JSONResponse({"error": "AI hazırda yüklüdür. 1 dəqiqə sonra yenidən yoxlayın."}, status_code=429)
        print("Shop AI xətası:", type(error).__name__, error)
        return JSONResponse({"error": "Cavab hazırlana bilmədi."}, status_code=500)