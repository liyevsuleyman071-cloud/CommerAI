"""YouTube yorumlarını hər 2 dəqiqədən bir Zernio API v2 ilə yoxlayıb cavablandıran fon taskı."""
import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
import urllib.parse
import uuid

import httpx

import plans
from agent import is_seller_or_product_question
from config import SITE_BASE_URL, SOCIAL_POLL_INTERVAL, ZERNIO_API_KEY, ZERNIO_API_V2, get_http_client
from database import comment_answered, get_sellers_with_social, save_social_message, social_event_exists

POLL_INTERVAL_SECONDS = max(10, int(SOCIAL_POLL_INTERVAL or 120))
POLL_PLATFORMS = ("youtube",)


def _v2_comment_id(account_id: str, post_id: str, raw_comment_id: str) -> str:
    """v2 üçün composite commentId: ikiqat encoding olmadan təhlükəsiz kodlayır."""
    raw = raw_comment_id if ":" in raw_comment_id else f"{account_id}:{post_id}:{raw_comment_id}"
    return urllib.parse.quote(raw, safe="")


def _poll_account_once(seller: dict, platform: str) -> None:
    account_id = str(seller.get(f"{platform}_id") or "").strip()
    seller_id = str(seller.get("id") or "").strip()
    if not (account_id and seller_id and ZERNIO_API_KEY):
        return

    base_url = (SITE_BASE_URL or "").rstrip("/")
    if not base_url:
        print("[Poller] SITE_BASE_URL boşdur, YouTube şərhlərinə cavab verilmir.")
        return
    if not plans.has_feature(seller_id, "auto_reply"):
        return
    slug = seller.get("shop_slug") or seller_id
    shop_url = f"{base_url}/shop/{slug}"
    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}"}

    try:
        posts_res = get_http_client().get(
            f"{ZERNIO_API_V2}/comments/posts",
            headers=headers,
            params={"accountId": account_id, "limit": 10},
            timeout=15,
        )
        if posts_res.status_code != 200:
            print(f"[Poller] {platform} v2 posts status:", posts_res.status_code, posts_res.text[:200])
            return
        posts = posts_res.json().get("data") or []
    except Exception as error:
        print(f"[Poller] {platform} v2 posts xətası:", type(error).__name__)
        return

    for post in posts:
        post_id = str(post.get("id") or post.get("platformPostId") or "")
        if not post_id or not (post.get("commentCount") or 0):
            continue

        try:
            c_res = get_http_client().get(
                f"{ZERNIO_API_V2}/comments",
                headers=headers,
                params={"accountId": account_id, "postId": post_id},
                timeout=15,
            )
            if c_res.status_code != 200:
                print(f"[Poller] {platform} v2 comments status:", c_res.status_code)
                continue
            body = c_res.json()
            comments = body.get("data") or body.get("comments") or []
        except Exception as error:
            print(f"[Poller] {platform} v2 comments xətası:", type(error).__name__)
            continue

        for c in comments:
            raw_id = str(c.get("id") or c.get("platformCommentId") or "")
            plat_comment_id = str(c.get("platformCommentId") or raw_id)
            text = (c.get("message") or c.get("text") or "").strip()
            sender_info = c.get("from") or c.get("author") or {}
            sender_id = str(sender_info.get("id") or sender_info.get("name") or "")

            if not raw_id or not text:
                continue
            if sender_info.get("isOwner") or sender_info.get("isOwnAccount"):
                continue
            if c.get("canReply") is False or (c.get("replyCount") or 0) > 0:
                continue

            event_id = f"poll:{platform}:{plat_comment_id}"
            if social_event_exists(event_id) or (plat_comment_id and comment_answered(seller_id, platform, plat_comment_id)):
                continue

            base_row = {
                "event_id": event_id,
                "seller_id": seller_id,
                "platform": platform,
                "event_type": "comment",
                "account_id": account_id,
                "post_id": post_id,
                "comment_id": plat_comment_id,
                "sender_id": sender_id,
                "incoming_text": text,
            }

            try:
                relevant = is_seller_or_product_question(text)
            except Exception as error:
                print("[Poller] AI yoxlaması alınmadı:", type(error).__name__)
                continue
            if not relevant:
                save_social_message({**base_row, "is_relevant": False, "sent_link": False, "status": "skipped"})
                continue

            reply_text = f"Salam! Sualınızın cavabı və məhsul məlumatları üçün bu linkə keçid edin:\n{shop_url}"
            if not plans.try_use(seller_id, "replies_monthly"):
                save_social_message({**base_row, "is_relevant": True, "sent_link": False, "status": "skipped"})
                continue
            cid_enc = _v2_comment_id(account_id, post_id, raw_id)
            try:
                r = get_http_client().post(
                    f"{ZERNIO_API_V2}/comments/{cid_enc}/replies",
                    headers={
                        **headers,
                        "Idempotency-Key": str(uuid.uuid4()),
                    },
                    json={"text": reply_text},
                    timeout=15,
                )
                r.raise_for_status()
            except Exception as error:
                plans.give_back(seller_id, "replies_monthly")
                print(f"[Poller v2] Cavab xətası ({plat_comment_id}):", type(error).__name__, error)
                # Keçici xətada sonrakı dövrdə təkrar cəhd edə bilmək üçün event_id=None yazılır
                try:
                    save_social_message({
                        **base_row,
                        "event_id": None,
                        "is_relevant": True,
                        "sent_link": False,
                        "status": "failed",
                    })
                except Exception as db_err:
                    print(f"[Poller v2] Failed status yazılmadı ({plat_comment_id}):", type(db_err).__name__)
                continue

            print(f"[Poller v2] Cavablandı: {platform} comment={plat_comment_id}")
            try:
                save_social_message({
                    **base_row,
                    "reply_channel": "public_comment",
                    "reply_text": reply_text,
                    "is_relevant": True,
                    "sent_link": True,
                    "status": "replied",
                })
            except Exception as db_err:
                # Cavab artıq göndərilib — kvotanı geri qaytarmırıq və status="failed" yazmırıq
                print(f"[Poller v2] Cavab göndərildi, amma bazaya yazılmadı ({plat_comment_id}):", type(db_err).__name__, db_err)


def run_poll_cycle() -> None:
    print("[Poller] yoxlama başladı...")
    for platform in POLL_PLATFORMS:
        try:
            sellers = get_sellers_with_social(platform)
            print(f"[Poller] {platform}: {len(sellers)} qoşulmuş satıcı tapıldı")
        except Exception as error:
            print(f"[Poller] {platform} satıcılar oxunmadı:", type(error).__name__, error)
            continue
        if not sellers:
            continue
        workers = min(8, len(sellers))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_poll_account_once, s, platform): s.get("id") for s in sellers}
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception as error:
                    print(f"[Poller] {platform} satıcı ({futs[fut]}) xətası:", type(error).__name__, error)
    print("[Poller] yoxlama bitdi.")


async def start_social_poller() -> None:
    print(f"[Poller] işə düşdü (interval: {POLL_INTERVAL_SECONDS}s)")
    await asyncio.sleep(5)
    while True:
        try:
            await asyncio.to_thread(run_poll_cycle)
        except Exception as error:
            print("[Poller] ümumi xəta:", type(error).__name__, error)
        await asyncio.sleep(POLL_INTERVAL_SECONDS)
