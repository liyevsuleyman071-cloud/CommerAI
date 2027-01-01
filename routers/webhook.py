"""Zernio webhook (API v2 + v1 uyğunluq): IG/FB trigger söz ($0 AI) → DM + şərh altına bildiriş, TikTok/YouTube public link."""
import base64
import hashlib
import hmac
import ipaddress
import json
import re
import threading
import time
import urllib.parse
import uuid

import httpx
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import plans
from agent import OFFTOPIC_MARK, ask_webhook_agent, is_seller_or_product_question
from config import (
    SITE_BASE_URL,
    ZERNIO_API_KEY,
    ZERNIO_API_V1,
    ZERNIO_API_V2,
    ZERNIO_WEBHOOK_SECRET,
    get_http_client,
    is_retryable_ai_error,
)
from database import (
    _norm_kw,
    client,
    comment_answered,
    create_seller_notification,
    get_dm_chat,
    get_user_by_social_id,
    has_sent_store_link,
    save_social_message,
    social_event_exists,
)

router = APIRouter()

if not ZERNIO_WEBHOOK_SECRET:
    print("XƏBƏRDARLIQ: ZERNIO_WEBHOOK_SECRET boşdur; təhlükəsizlik üçün webhook sorğuları rədd ediləcək.")
_in_progress: set[str] = set()
_recent_events: dict[str, float] = {}
_RECENT_TTL = 300.0
_RECENT_MAX = 5000
_lock = threading.Lock()

PRIVATE_REPLY_PLATFORMS = {"instagram", "facebook"}
PUBLIC_REPLY_PLATFORMS = {"tiktok", "youtube"}

# DM vasitəsilə göndəriləndən sonra şərhin altına yazılan qısa bildiriş
DM_NOTICE_TEXT = "DM-dən göndərildi 📩"

_PERSON = r"(sahib\w*|satici\w*|operator\w*|menec?er\w*|(canli|real) (insan|adam)\w*|insanla|adamla)"
_TALK = r"(danis|yaz|elaqe|zeng|baglan|cagir)\w*"
_OWNER_RE = re.compile(rf"\b{_PERSON}\b.{{0,30}}\b{_TALK}|\b{_TALK}\b.{{0,30}}\b{_PERSON}\b|^\s*operator\W*$")


def _wants_owner(text: str) -> bool:
    plain = text.lower().replace("\u0307", "").translate(str.maketrans("əışçöüğ", "eiscoug"))
    return bool(_OWNER_RE.search(plain))


def _owner_reply(seller: dict, shop_url: str) -> str:
    phone = (seller.get("phone") or "").strip()
    if phone:
        return f"Əlbəttə! Satıcının özü ilə bu nömrədən (zəng və ya WhatsApp) əlaqə saxlaya bilərsiniz: {phone}"
    return f"Əlbəttə! Satıcının əlaqə məlumatları mağaza səhifəsindədir:\n{shop_url}"


def _verify_standard_webhook(
    raw_body: bytes,
    wh_id: str | None,
    wh_ts: str | None,
    wh_sig: str | None,
    max_skew: int = 300,
) -> bool:
    """Zernio API v2 Standard Webhooks (webhook-id, webhook-timestamp, webhook-signature) yoxlaması."""
    if not (ZERNIO_WEBHOOK_SECRET and wh_id and wh_ts and wh_sig):
        return False
    try:
        ts_int = int(wh_ts.strip())
    except ValueError:
        return False
    if abs(int(time.time()) - ts_int) > max_skew:
        return False
    secret_str = ZERNIO_WEBHOOK_SECRET.strip()
    if secret_str.startswith("whsec_"):
        try:
            key = base64.b64decode(secret_str[len("whsec_"):])
        except Exception:
            return False
    else:
        key = secret_str.encode("utf-8")
    signed = f"{wh_id.strip()}.{ts_int}.".encode("utf-8") + raw_body
    expected_b64 = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode("ascii")
    for part in wh_sig.strip().split():
        if part.startswith("v1,"):
            sig_val = part[3:].strip()
            if hmac.compare_digest(expected_b64, sig_val):
                return True
    return False


def _verify_signature(raw_body: bytes, signature: str | None) -> bool:
    # Köhnə v1 X-Zernio-Signature (fail-closed)
    if not ZERNIO_WEBHOOK_SECRET or not signature:
        return False
    expected = hmac.new(
        ZERNIO_WEBHOOK_SECRET.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def _is_safe_https_url(url: str) -> bool:
    if not url.startswith("https://"):
        return False
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except ValueError:
        pass
    return True


def _zernio_post(url: str, payload: dict) -> dict:
    response = get_http_client().post(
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


def _v2_comment_id(account_id: str, post_id: str, comment_id: str) -> str:
    raw = str(comment_id)
    if ":" not in raw and account_id and post_id:
        raw = f"{account_id}:{post_id}:{raw}"
    return urllib.parse.quote(raw, safe="")


def _reply_to_comment(post_id: str, comment_id: str, account_id: str, message: str) -> None:
    """Zernio API v2: POST /v2/comments/{commentId}/replies (fallback: v1)."""
    cid_enc = _v2_comment_id(account_id, post_id, comment_id)
    try:
        _zernio_post(
            f"{ZERNIO_API_V2}/comments/{cid_enc}/replies",
            {"text": message},
        )
    except httpx.HTTPStatusError as err:
        if err.response.status_code not in (404, 405, 422):
            raise
        post_enc = urllib.parse.quote(str(post_id), safe="")
        _zernio_post(
            f"{ZERNIO_API_V1}/inbox/comments/{post_enc}",
            {"accountId": account_id, "commentId": str(comment_id), "message": message},
        )


def _notify_under_comment(post_id: str, comment_id: str, account_id: str, mention: str = "") -> None:
    """Şərhin altına qısa bildiriş yazır: '@username DM-dən göndərildi 📩'."""
    try:
        final_text = f"{mention}{DM_NOTICE_TEXT}".strip() if mention else DM_NOTICE_TEXT
        _reply_to_comment(post_id, comment_id, account_id, final_text)
    except httpx.HTTPStatusError as error:
        print("Şərh altına yazılmadı:", error.response.status_code, error.response.text[:200])
    except Exception as error:
        print("Şərh altına yazılmadı:", type(error).__name__)


def _send_reply(
    event_name: str,
    platform: str,
    account_id: str,
    text: str,
    conversation_id: str | None = None,
    post_id: str | None = None,
    comment_id: str | None = None,
    mention: str = "",
) -> str:
    if not ZERNIO_API_KEY:
        raise RuntimeError("ZERNIO_API_KEY yoxdur")

    # DM mesajı → Zernio API v2: POST /v2/conversations/{conversationId}/messages (fallback: v1)
    if event_name == "message.received" and conversation_id:
        conv_enc = urllib.parse.quote(str(conversation_id), safe="")
        try:
            _zernio_post(
                f"{ZERNIO_API_V2}/conversations/{conv_enc}/messages",
                {"text": text},
            )
        except httpx.HTTPStatusError as err:
            if err.response.status_code not in (404, 405, 422):
                raise
            _zernio_post(
                f"{ZERNIO_API_V1}/inbox/conversations/{conv_enc}/messages",
                {"accountId": account_id, "message": text},
            )
        return "dm"

    if event_name == "comment.received" and post_id and comment_id:
        post_enc = urllib.parse.quote(str(post_id), safe="")
        comment_enc = urllib.parse.quote(str(comment_id), safe="")

        # Instagram / Facebook → Zernio API v2: POST /v2/comments/{commentId}/private-replies (fallback: v1)
        if platform in PRIVATE_REPLY_PLATFORMS:
            cid_v2 = _v2_comment_id(account_id, post_id, comment_id)
            try:
                _zernio_post(
                    f"{ZERNIO_API_V2}/comments/{cid_v2}/private-replies",
                    {"text": text},
                )
            except httpx.HTTPStatusError as err:
                if err.response.status_code not in (404, 405, 422):
                    raise
                _zernio_post(
                    f"{ZERNIO_API_V1}/inbox/comments/{post_enc}/{comment_enc}/private-reply",
                    {"accountId": account_id, "message": text},
                )
            _notify_under_comment(post_id, comment_id, account_id, mention)
            return "dm"

        # TikTok / YouTube → cavab birbaşa şərhin altına (@username ilə)
        if platform in PUBLIC_REPLY_PLATFORMS:
            final_text = f"{mention}{text}".strip() if mention else text
            _reply_to_comment(post_id, comment_id, account_id, final_text)
            return "public_comment"

    raise ValueError("Uyğun cavab kanalı tapılmadı")


@router.post("/webhook/social")
async def social_webhook(request: Request):
    raw_body = await request.body()
    if len(raw_body) > 1024 * 1024:
        return JSONResponse({"error": "payload_too_large"}, status_code=413)
    wh_id = request.headers.get("webhook-id")
    wh_ts = request.headers.get("webhook-timestamp")
    wh_sig = request.headers.get("webhook-signature")
    v1_sig = request.headers.get("X-Zernio-Signature") or request.headers.get("X-Late-Signature")

    if wh_sig:
        if not _verify_standard_webhook(raw_body, wh_id, wh_ts, wh_sig):
            return JSONResponse({"error": "invalid_signature"}, status_code=401)
    elif not _verify_signature(raw_body, v1_sig):
        return JSONResponse({"error": "invalid_signature"}, status_code=401)

    event_name = request.headers.get("X-Zernio-Event") or request.headers.get("X-Late-Event") or ""
    event_id = wh_id or request.headers.get("X-Zernio-Event-Id") or request.headers.get("X-Late-Event-Id") or ""

    try:
        body = json.loads(raw_body)
    except ValueError:
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid_json"}, status_code=400)

    event_name = (event_name or str(body.get("type") or body.get("event") or "")).strip()[:64]
    event_id = re.sub(r"[^A-Za-z0-9_.:-]", "", (event_id or str(body.get("id") or "")).strip())[:128]
    # v2 webhook payload data.object içində gələ bilər — düz struktur ilə birləşdiririk
    v2_data = body.get("data")
    if isinstance(v2_data, dict) and isinstance(v2_data.get("object"), dict):
        body = {**v2_data["object"], **body}
    if event_name == "webhook.test":
        return {"ok": True, "event": "webhook.test"}

    now = time.time()
    with _lock:
        if event_id:
            ts = _recent_events.get(event_id)
            if event_id in _in_progress or (ts and (now - ts) < _RECENT_TTL):
                return {"ok": True, "skipped": "duplicate"}
            _in_progress.add(event_id)
    try:
        res = await run_in_threadpool(_handle_event, request, event_name, event_id, body)
        if event_id and not (isinstance(res, JSONResponse) and res.status_code >= 500):
            with _lock:
                _recent_events[event_id] = time.time()
                if len(_recent_events) > _RECENT_MAX:
                    for k in list(_recent_events.keys())[: len(_recent_events) - _RECENT_MAX]:
                        _recent_events.pop(k, None)
        return res
    finally:
        if event_id:
            with _lock:
                _in_progress.discard(event_id)


def _extract_image_urls(obj: dict) -> list[str]:
    """Webhook mesaj/şərhindəki təhlükəsiz HTTPS şəkil linklərini çıxarır (maks 3)."""
    urls: list[str] = []
    if not isinstance(obj, dict):
        return urls

    def _add(val):
        u = str(val or "").strip()
        if _is_safe_https_url(u) and u not in urls:
            urls.append(u)

    for key in ("imageUrl", "image_url", "mediaUrl", "media_url"):
        _add(obj.get(key))

    single = obj.get("attachment")
    if isinstance(single, dict):
        payload = single.get("payload") if isinstance(single.get("payload"), dict) else {}
        _add(single.get("url") or single.get("src") or payload.get("url"))

    for list_key in ("attachments", "media"):
        items = obj.get(list_key)
        if isinstance(items, list):
            for it in items:
                if isinstance(it, str):
                    _add(it)
                elif isinstance(it, dict):
                    kind = str(it.get("type") or it.get("mimeType") or "").lower()
                    if not kind or "image" in kind or "photo" in kind:
                        payload = it.get("payload") if isinstance(it.get("payload"), dict) else {}
                        _add(it.get("url") or it.get("src") or payload.get("url"))
    return urls[:3]


def _handle_event(request: Request, event_name: str, event_id: str, body: dict):
    if event_id and social_event_exists(event_id):
        return {"ok": True, "skipped": "duplicate"}

    image_urls: list[str] = []
    post_ref_ids: set[str] = set()
    mention = ""

    if event_name == "comment.received":
        comment = body.get("comment") or {}
        post = body.get("post") or {}
        account = body.get("account") or {}
        author = comment.get("author") or {}

        if author.get("isOwnAccount") is True or DM_NOTICE_TEXT in (comment.get("text") or ""):
            return {"ok": True, "skipped": "own_account"}

        platform = (comment.get("platform") or account.get("platform") or "").lower()
        account_id = str(account.get("accountId") or account.get("id") or "")
        conversation_id = None
        post_id = str(comment.get("platformPostId") or post.get("platformPostId") or "")

        for val in (
            comment.get("platformPostId"),
            post.get("platformPostId"),
            comment.get("postId"),
            post.get("id"),
        ):
            s = str(val or "").strip()
            if s:
                post_ref_ids.add(s)

        comment_id = str(comment.get("id") or "")
        sender_id = str(author.get("id") or "")
        text = (comment.get("text") or "").strip()
        image_urls = _extract_image_urls(comment)

        author_username = (author.get("username") or author.get("name") or "").strip()
        if author_username:
            mention = f"@{author_username} "

        if platform in PUBLIC_REPLY_PLATFORMS and not text:
            return {"ok": True, "skipped": "empty_public_comment"}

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
        image_urls = _extract_image_urls(message)

    else:
        return {"ok": True, "skipped": "ignored_event"}

    if not (platform and account_id and (text or image_urls)):
        return {"ok": True, "skipped": "missing_fields"}

    seller = get_user_by_social_id(platform, account_id)
    if not seller:
        return {"ok": True, "skipped": "seller_not_found"}

    seller_id = str(seller["id"])
    event_type = "dm" if event_name == "message.received" else "comment"
    if event_type == "comment" and comment_id and comment_answered(seller_id, platform, comment_id):
        return {"ok": True, "skipped": "duplicate"}
    display_text = text or "[Şəkil göndərildi]"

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
        "incoming_text": display_text,
    }

    # ──────────────────────────────────────────────────────────────
    # TRIGGER YOXLAMASI (Instagram & Facebook şərhləri)
    # ──────────────────────────────────────────────────────────────
    if event_type == "comment" and platform in PRIVATE_REPLY_PLATFORMS and text and plans.has_feature(seller_id, "comment_trigger"):
        try:
            rows = (
                client()
                .table("comment_triggers")
                .select("keyword,reply_text,dm_text,post_id,match_mode")
                .eq("seller_id", seller_id)
                .in_("platform", [platform, "all"])
                .eq("is_active", True)
                .execute()
                .data
                or []
            )
            clean_text = _norm_kw(text)
            words = set(clean_text.split())

            def _post_matches(row: dict) -> bool:
                rp = str(row.get("post_id") or "").strip()
                return (not rp) or (rp in post_ref_ids)

            def _kw_matches(row: dict) -> bool:
                kw = _norm_kw(row.get("keyword") or "")
                reply_val = str(row.get("reply_text") or row.get("dm_text") or "").strip()
                if not (kw and reply_val and clean_text):
                    return False
                mode = str(row.get("match_mode") or "word").lower()
                if mode == "exact":
                    return clean_text == kw
                if mode == "contains":
                    return kw in clean_text
                return kw in words or f" {kw} " in f" {clean_text} "

            rows.sort(key=lambda r: 0 if str(r.get("post_id") or "").strip() else 1)
            matched = next((r for r in rows if _post_matches(r) and _kw_matches(r)), None)
            if matched:
                trigger_reply = str(matched.get("reply_text") or matched.get("dm_text") or "").strip()
                if not plans.try_use(seller_id, "triggers_monthly"):
                    save_social_message({**base_row, "is_relevant": True, "sent_link": False, "status": "skipped"})
                    return {"ok": True, "skipped": "trigger_limit"}
                try:
                    channel = _send_reply(
                        event_name=event_name,
                        platform=platform,
                        account_id=account_id,
                        text=trigger_reply,
                        conversation_id=conversation_id,
                        post_id=post_id,
                        comment_id=comment_id,
                        mention=mention,
                    )
                except Exception as err:
                    plans.give_back(seller_id, "triggers_monthly")
                    print("Trigger göndərilmədi:", type(err).__name__, err)
                    try:
                        save_social_message({**base_row, "event_id": None, "is_relevant": True, "sent_link": False, "status": "failed"})
                    except Exception as db_err:
                        print("Trigger failed status yazılmadı:", type(db_err).__name__)
                    return JSONResponse({"ok": False, "error": "trigger_send_failed"}, status_code=500)

                try:
                    save_social_message({
                        **base_row,
                        "reply_channel": channel,
                        "reply_text": trigger_reply,
                        "is_relevant": True,
                        "sent_link": True,
                        "status": "replied",
                    })
                except Exception as db_err:
                    print("Trigger göndərildi, amma bazaya yazılmadı:", type(db_err).__name__, db_err)
                return {"ok": True, "event": event_name, "channel": channel, "trigger": matched["keyword"]}
        except Exception as err:
            print("Trigger oxunmadı:", type(err).__name__, err)

    # ──────────────────────────────────────────────────────────────
    # AI MƏNTİQİ
    # ──────────────────────────────────────────────────────────────
    if not plans.has_feature(seller_id, "auto_reply"):
        save_social_message({**base_row, "is_relevant": False, "sent_link": False, "status": "skipped"})
        return {"ok": True, "skipped": "feature_off"}

    chat = []
    if event_type == "dm":
        try:
            chat = get_dm_chat(seller_id, platform, sender_id)
        except Exception as error:
            print("DM tarixçəsi oxunmadı:", type(error).__name__)

    wants_owner = bool(text) and _wants_owner(text) and (event_type == "dm" or platform in PRIVATE_REPLY_PLATFORMS)

    try:
        relevant = (
            bool(chat)
            or bool(image_urls)
            or wants_owner
            or is_seller_or_product_question(text, dm=event_type == "dm")
        )
    except Exception as error:
        print("AI yoxlaması alınmadı:", type(error).__name__)
        return JSONResponse({"ok": False, "error": "ai_unavailable"}, status_code=503)

    if not relevant:
        save_social_message({**base_row, "is_relevant": False, "sent_link": False, "status": "skipped"})
        return {"ok": True, "skipped": "not_relevant"}

    base_url = (SITE_BASE_URL or str(request.base_url)).rstrip("/")
    slug = seller.get("shop_slug") or seller_id
    shop_url = f"{base_url}/shop/{slug}"

    is_relevant = True
    is_public_comment = event_type == "comment" and platform in PUBLIC_REPLY_PLATFORMS

    if not plans.try_use(seller_id, "replies_monthly"):
        save_social_message({**base_row, "is_relevant": True, "sent_link": False, "status": "skipped"})
        return {"ok": True, "skipped": "limit"}

    try:
        if wants_owner:
            reply_text = _owner_reply(seller, shop_url)
            include_link, is_relevant = shop_url in reply_text, False
        elif is_public_comment:
            reply_text = f"Salam! Sualınızın cavabı və məhsul məlumatları üçün bu linkə keçid edin:\n{shop_url}"
            include_link = True
        else:
            include_link = not has_sent_store_link(seller_id, platform, sender_id)
            reply_text = ask_webhook_agent(
                user_id=seller_id,
                base_url=base_url,
                message=text or "Alıcı bu şəkli göndərdi. Şəklə baxıb mağazada uyğun məhsul varsa göstər.",
                shop_url=shop_url,
                include_link=include_link,
                platform=platform,
                sender_id=sender_id,
                history=[{"message": m["incoming_text"], "answer": m["reply_text"]} for m in chat],
                images=image_urls,
            )
            if reply_text == OFFTOPIC_MARK:
                reply_text = f"Bu mövzuda kömək edə bilmirəm 😊 Məhsullarımıza buradan baxa bilərsiniz, sualınız olsa yazın:\n{shop_url}"
                include_link, is_relevant = True, False

        channel = _send_reply(
            event_name=event_name,
            platform=platform,
            account_id=account_id,
            text=reply_text,
            conversation_id=conversation_id,
            post_id=post_id,
            comment_id=comment_id,
            mention=mention,
        )
    except Exception as error:
        plans.give_back(seller_id, "replies_monthly")
        try:
            save_social_message({**base_row, "event_id": None, "is_relevant": True, "sent_link": False, "status": "failed"})
        except Exception as db_err:
            print("Webhook failed status yazılmadı:", type(db_err).__name__)
        if is_retryable_ai_error(error):
            return JSONResponse({"ok": False, "error": "rate_limit"}, status_code=429)
        print("Webhook v2 xətası:", type(error).__name__, error)
        return JSONResponse({"ok": False, "error": "send_failed"}, status_code=500)

    # Cavab artıq göndərilib: baza/bildiriş xətası olarsa kvotanı geri qaytarmırıq və 500 qaytarmırıq (təkrar DM olmasın)
    try:
        save_social_message({
            **base_row,
            "reply_channel": channel,
            "reply_text": reply_text,
            "is_relevant": is_relevant,
            "sent_link": include_link,
            "status": "replied",
        })
    except Exception as db_err:
        print("Webhook v2 cavab göndərildi, amma bazaya yazılmadı:", type(db_err).__name__, db_err)

    if wants_owner:
        try:
            create_seller_notification(
                seller_id=seller_id,
                kind="ai_note",
                platform=platform,
                sender_id=sender_id,
                title=f"Alıcı sizinlə danışmaq istəyir ({platform.upper()})",
                body=display_text,
            )
        except Exception as notif_err:
            print("Webhook bildirişi yazılmadı:", type(notif_err).__name__, notif_err)

    return {"ok": True, "event": event_name, "channel": channel, "sent_link": include_link}
