"""Zernio webhook (API v2): rəsmi payload formatı, IG/FB üçün DM, TikTok/YouTube üçün yorum altı link."""
import hashlib
import hmac
import urllib.parse
import uuid

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agent import ask_webhook_agent, is_seller_or_product_question
from config import (
    ZERNIO_API_KEY,
    ZERNIO_API_V1,
    ZERNIO_API_V2,
    ZERNIO_WEBHOOK_SECRET,
    is_retryable_ai_error,
)
from database import (
    get_user,
    get_user_by_social_id,
    has_sent_store_link,
    save_social_message,
    social_event_exists,
)

router = APIRouter()

PRIVATE_REPLY_PLATFORMS = {"instagram", "facebook"}
PUBLIC_REPLY_PLATFORMS = {"tiktok", "youtube"}


def _verify_signature(raw_body: bytes, signature: str | None) -> bool:
    if not ZERNIO_WEBHOOK_SECRET:
        return True
    if not signature:
        return False
    expected = hmac.new(
        ZERNIO_WEBHOOK_SECRET.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def _v2_comment_id(account_id: str, post_id: str, raw_comment_id: str) -> str:
    if ":" in raw_comment_id:
        return urllib.parse.quote(raw_comment_id, safe="")
    composite = ":".join([
        urllib.parse.quote(account_id, safe=""),
        urllib.parse.quote(post_id, safe=""),
        urllib.parse.quote(raw_comment_id, safe=""),
    ])
    return urllib.parse.quote(composite, safe="")


def _zernio_post(url: str, payload: dict) -> dict:
    response = httpx.post(
        url,
        headers={
            "Authorization": f"Bearer {ZERNIO_API_KEY}",
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json=payload,
        timeout=15,
    )
    response.raise_for_status()
    return response.json()


def _send_reply(
    event_name: str,
    platform: str,
    account_id: str,
    text: str,
    conversation_id: str | None = None,
    post_id: str | None = None,
    comment_id: str | None = None,
) -> str:
    if not ZERNIO_API_KEY:
        raise RuntimeError("ZERNIO_API_KEY yoxdur")

    if event_name == "message.received" and conversation_id:
        _zernio_post(
            f"{ZERNIO_API_V1}/inbox/conversations/{conversation_id}/messages",
            {"accountId": account_id, "message": text},
        )
        return "dm"

    if event_name == "comment.received" and post_id and comment_id:
        cid_enc = _v2_comment_id(account_id, post_id, comment_id)
        if platform in PRIVATE_REPLY_PLATFORMS:
            _zernio_post(
                f"{ZERNIO_API_V2}/comments/{cid_enc}/private-replies",
                {"accountId": account_id, "text": text},
            )
            try:
                _zernio_post(
                    f"{ZERNIO_API_V2}/comments/{cid_enc}/replies",
                    {"accountId": account_id, "text": "Salam! Cavabınızı şəxsi mesajdan (DM) göndərdik."},
                )
            except Exception as err:
                print("DM bildiriş şərhi xətası:", type(err).__name__, err)
            return "dm"
        if platform in PUBLIC_REPLY_PLATFORMS:
            _zernio_post(
                f"{ZERNIO_API_V2}/comments/{cid_enc}/replies",
                {"accountId": account_id, "text": text},
            )
            return "public_comment"

    raise ValueError("Uyğun cavab kanalı tapılmadı")


@router.post("/webhook/social")
async def social_webhook(request: Request):
    raw_body = await request.body()
    sig = request.headers.get("X-Zernio-Signature") or request.headers.get("X-Late-Signature")
    if not _verify_signature(raw_body, sig):
        return JSONResponse({"error": "invalid_signature"}, status_code=401)

    event_name = request.headers.get("X-Zernio-Event") or request.headers.get("X-Late-Event") or ""
    event_id = request.headers.get("X-Zernio-Event-Id") or request.headers.get("X-Late-Event-Id") or ""

    if event_name == "webhook.test":
        return {"ok": True, "event": "webhook.test"}

    if event_id and social_event_exists(event_id):
        return {"ok": True, "skipped": "duplicate"}

    body = await request.json()

    if event_name == "comment.received":
        comment = body.get("comment") or {}
        post = body.get("post") or {}
        account = body.get("account") or {}
        author = comment.get("author") or {}

        if author.get("isOwnAccount") is True:
            return {"ok": True, "skipped": "own_account"}

        platform = (comment.get("platform") or account.get("platform") or "").lower()
        account_id = str(account.get("accountId") or account.get("id") or "")
        conversation_id = None
        post_id = str(comment.get("platformPostId") or post.get("platformPostId") or "")
        comment_id = str(comment.get("id") or "")
        sender_id = str(author.get("id") or "")
        text = (comment.get("text") or "").strip()

    elif event_name == "message.received":
        message = body.get("message") or {}
        conversation = body.get("conversation") or {}
        account = body.get("account") or {}
        sender = message.get("sender") or {}

        if message.get("direction") == "outgoing":
            return {"ok": True, "skipped": "outgoing"}

        platform = (message.get("platform") or account.get("platform") or "").lower()
        account_id = str(account.get("accountId") or account.get("id") or "")
        conversation_id = str(message.get("conversationId") or conversation.get("id") or "")
        post_id = None
        comment_id = None
        sender_id = str(sender.get("id") or conversation_id or "")
        text = (message.get("text") or "").strip()

    else:
        return {"ok": True, "skipped": "ignored_event"}

    if not (platform and account_id and text):
        return {"ok": True, "skipped": "missing_fields"}

    seller = get_user_by_social_id(platform, account_id)
    if not seller:
        fallback_uid = body.get("userId") or body.get("sellerId")
        seller = get_user(fallback_uid) if fallback_uid else None
    if not seller:
        return {"ok": True, "skipped": "seller_not_found"}

    seller_id = str(seller["id"])
    event_type = "dm" if event_name == "message.received" else "comment"

    base_row = {
        "event_id": event_id or None,
        "seller_id": seller_id,
        "platform": platform,
        "event_type": event_type,
        "account_id": account_id,
        "conversation_id": conversation_id,
        "post_id": post_id,
        "comment_id": comment_id,
        "sender_id": sender_id,
        "incoming_text": text,
    }

    if not is_seller_or_product_question(text):
        save_social_message({**base_row, "is_relevant": False, "sent_link": False, "status": "skipped"})
        return {"ok": True, "skipped": "not_relevant"}

    base_url = str(request.base_url).rstrip("/")
    slug = seller.get("shop_slug") or seller_id
    shop_url = f"{base_url}/shop/{slug}"

    is_public_comment = event_type == "comment" and platform in PUBLIC_REPLY_PLATFORMS

    try:
        if is_public_comment:
            reply_text = f"Salam! Sualınızın cavabı və məhsul məlumatları üçün bu linkə keçid edin:\n{shop_url}"
            include_link = True
        else:
            include_link = not has_sent_store_link(seller_id, platform, sender_id)
            reply_text = ask_webhook_agent(
                user_id=seller_id,
                base_url=base_url,
                message=text,
                shop_url=shop_url,
                include_link=include_link,
                platform=platform,
                sender_id=sender_id,
            )

        channel = _send_reply(
            event_name=event_name,
            platform=platform,
            account_id=account_id,
            text=reply_text,
            conversation_id=conversation_id,
            post_id=post_id,
            comment_id=comment_id,
        )
        save_social_message({
            **base_row,
            "reply_channel": channel,
            "reply_text": reply_text,
            "is_relevant": True,
            "sent_link": include_link,
            "status": "replied",
        })
    except Exception as error:
        save_social_message({**base_row, "is_relevant": True, "sent_link": False, "status": "failed"})
        if is_retryable_ai_error(error):
            return JSONResponse({"ok": False, "error": "rate_limit"}, status_code=429)
        print("Webhook v2 xətası:", type(error).__name__, error)
        return JSONResponse({"ok": False, "error": "send_failed"}, status_code=500)

    return {"ok": True, "event": event_name, "channel": channel, "sent_link": include_link}