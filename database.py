"""Supabase ilə bütün əlaqə bu fayldadır. Cədvəl dəyişsə, yalnız burada düzəliş edirsiniz."""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import random
import re
import threading
import time
import uuid

_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 3000
_SHOP_TTL = 45.0
_USER_TTL = 30.0
_SOCIAL_TTL = 60.0
_PRODUCTS_TTL = 30.0
_PRODUCT_TTL = 30.0
_COUNT_TTL = 30.0

_slug_cache: dict[str, tuple[float, dict | None]] = {}
_public_user_cache: dict[str, tuple[float, dict | None]] = {}
_user_cache: dict[str, tuple[float, dict | None]] = {}
_social_id_cache: dict[tuple[str, str], tuple[float, dict | None]] = {}
_products_cache: dict[tuple[str, int], tuple[float, list]] = {}
_public_product_cache: dict[int, tuple[float, dict | None]] = {}
_msg_count_cache: dict[str, tuple[float, int]] = {}
_prod_count_cache: dict[str, tuple[float, int]] = {}
_admin_stats_cache: dict[str, tuple[float, object]] = {}


def _cache_set(store: dict, key, value, now: float) -> None:
    with _CACHE_LOCK:
        # Botların təsadüfi açarlarla (None) real keşi təmizləməsinin qarşısını alırıq
        if value is None and len(store) >= _CACHE_MAX // 2:
            return
        store[key] = (now, value)
        if len(store) > _CACHE_MAX:
            for k in list(store.keys())[: len(store) - _CACHE_MAX]:
                store.pop(k, None)


def invalidate_user_shop_cache(user_id: str) -> None:
    uid = str(user_id)
    with _CACHE_LOCK:
        _public_user_cache.pop(uid, None)
        _user_cache.pop(uid, None)
        for k in [k for k in _slug_cache if str((_slug_cache[k][1] or {}).get("id") or "") == uid]:
            _slug_cache.pop(k, None)
        for k in [k for k in _social_id_cache if str((_social_id_cache[k][1] or {}).get("id") or "") == uid]:
            _social_id_cache.pop(k, None)


def invalidate_products_cache(user_id: str, product_id: int | None = None) -> None:
    uid = str(user_id)
    with _CACHE_LOCK:
        _prod_count_cache.pop(uid, None)
        for k in [k for k in _products_cache if k[0] == uid]:
            _products_cache.pop(k, None)
        if product_id is not None:
            _public_product_cache.pop(int(product_id), None)
        else:
            for pid in [pid for pid, (_, p) in _public_product_cache.items() if p and str(p.get("user_id") or "") == uid]:
                _public_product_cache.pop(pid, None)
from supabase import create_client
from config import SUPABASE_KEY, SUPABASE_URL


@lru_cache
def client():
    return create_client(SUPABASE_URL, SUPABASE_KEY)


def _visible(rows: list | None):
    """Açıq səhifələr üçün: bloklanmış istifadəçi tapılmamış sayılır."""
    user = rows[0] if rows else None
    return None if user and user.get("is_blocked") else user


def is_user_blocked(user_id) -> bool:
    result = client().table("users").select("is_blocked").eq("id", user_id).limit(1).execute()
    return bool(result.data and result.data[0].get("is_blocked"))


def find_user(phone: str):
    result = (client().table("users")
              .select('id,phone,name,"password-hash",is_blocked')
              .eq("phone", phone).limit(1).execute())
    return result.data[0] if result.data else None


def _generate_unique_slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9._-]+", "-", (name or "user").strip().lower())
    base = re.sub(r"-{2,}", "-", base).strip("-. ")[:40] or "user"
    for _ in range(10):
        slug = f"{base}-{random.randint(1000, 9999)}"
        res = client().table("users").select("id").eq("shop_slug", slug).limit(1).execute()
        if not res.data:
            return slug
    return f"{base}-{random.randint(10000, 99999)}"


def create_user(phone: str, name: str, password_hash: str, shop_name: str = ""):
    slug = _generate_unique_slug(name)
    # Qeyd: Supabase 'users' cədvəlindəki real sütun adının 'password-hash' olduğunu yoxlayın
    result = client().table("users").insert(
        {"phone": phone, "name": name, "password-hash": password_hash, "shop_slug": slug,
         "shop_name": shop_name or None}
    ).execute()
    return result.data[0]


_PUBLIC_COLS = (
    "id,name,shop_name,phone,shop_slug,delivery_info,work_hours,bio,"
    "telegram_url,"
    "instagram_id,facebook_id,tiktok_id,youtube_id,is_blocked"
)

_STORE_COLS = (
    "id,name,shop_name,phone,shop_slug,delivery_info,work_hours,bio,"
    "telegram_url,"
    "instagram_id,facebook_id,tiktok_id,youtube_id"
)


def get_user(user_id: str):
    """Profil səhifəsi üçün istifadəçi məlumatları (30 san keş)."""
    uid = str(user_id)
    now = time.time()
    with _CACHE_LOCK:
        hit = _user_cache.get(uid)
        if hit and (now - hit[0]) < _USER_TTL:
            return hit[1]
    result = (client().table("users")
              .select(_STORE_COLS + ",created_at")
              .eq("id", user_id).limit(1).execute())
    val = result.data[0] if result.data else None
    _cache_set(_user_cache, uid, val, now)
    return val


def get_user_public(user_id: str):
    """Public mağaza səhifəsi üçün ad, telefon, slug və mağaza məlumatları (45 san keş)."""
    uid = str(user_id)
    now = time.time()
    with _CACHE_LOCK:
        hit = _public_user_cache.get(uid)
        if hit and (now - hit[0]) < _SHOP_TTL:
            return hit[1]
    result = (client().table("users")
              .select(_PUBLIC_COLS)
              .eq("id", user_id).limit(1).execute())
    val = _visible(result.data)
    _cache_set(_public_user_cache, uid, val, now)
    return val


def update_user_name(user_id: str, name: str):
    client().table("users").update({"name": name}).eq("id", user_id).execute()
    invalidate_user_shop_cache(str(user_id))


def get_user_by_slug(slug: str):
    key = str(slug or "").strip()
    now = time.time()
    with _CACHE_LOCK:
        hit = _slug_cache.get(key)
        if hit and (now - hit[0]) < _SHOP_TTL:
            return hit[1]
    result = (client().table("users")
              .select(_PUBLIC_COLS)
              .eq("shop_slug", key).limit(1).execute())
    val = _visible(result.data)
    _cache_set(_slug_cache, key, val, now)
    return val


def update_store_info(user_id: str, delivery_info: str, work_hours: str, bio: str,
                      telegram_url: str = "", shop_name: str = ""):
    client().table("users").update({
        "shop_name": shop_name or None,
        "delivery_info": delivery_info,
        "work_hours": work_hours,
        "bio": bio,
        "telegram_url": telegram_url,
    }).eq("id", user_id).execute()
    invalidate_user_shop_cache(str(user_id))


def get_header_info(user_id: str):
    """Səhifə başlığı üçün: (istifadəçi adı, mağaza adı)."""
    uid = str(user_id)
    now = time.time()
    with _CACHE_LOCK:
        hit = _user_cache.get(uid)
        if hit and (now - hit[0]) < _USER_TTL and hit[1]:
            return hit[1].get("name"), hit[1].get("shop_name")
    result = client().table("users").select("name,shop_name").eq("id", user_id).limit(1).execute()
    if not result.data:
        return None, None
    return result.data[0]["name"], result.data[0].get("shop_name")


def save_message(user_id: str, message: str, answer: str):
    client().table("messages").insert(
        {"user_id": user_id, "message": message, "answer": answer}
    ).execute()
    with _CACHE_LOCK:
        _msg_count_cache.pop(str(user_id), None)


def get_history(user_id: str, limit: int = 50):
    result = (client().table("messages").select("message,answer")
              .eq("user_id", user_id)
              .order("id", desc=True)
              .limit(limit).execute())
    return result.data[::-1]


def clear_history(user_id: str):
    client().table("messages").delete().eq("user_id", user_id).execute()
    with _CACHE_LOCK:
        _msg_count_cache.pop(str(user_id), None)


def count_messages(user_id: str) -> int:
    uid = str(user_id)
    now = time.time()
    with _CACHE_LOCK:
        hit = _msg_count_cache.get(uid)
        if hit and (now - hit[0]) < _COUNT_TTL:
            return hit[1]
    try:
        result = (client().table("messages").select("id", count="exact")
                  .eq("user_id", user_id).limit(1).execute())
        val = result.count or 0
        _cache_set(_msg_count_cache, uid, val, now)
        return val
    except Exception:
        return 0


# ---------- Məhsullar ----------
def create_product(user_id: str, title: str, description: str,
                   price, image_url: str, category: str, in_stock: bool = True,
                   images: list[str] | None = None):
    row = {
        "user_id": user_id,
        "title": title,
        "description": description,
        "image_url": image_url,
        "category": category,
        "in_stock": in_stock,
    }
    if price is not None:
        row["price"] = price
    if images is not None:
        row["images"] = images
    result = client().table("products").insert(row).execute()
    invalidate_products_cache(str(user_id))
    return result.data[0] if result.data else None


def count_products(user_id: str) -> int:
    uid = str(user_id)
    now = time.time()
    with _CACHE_LOCK:
        hit = _prod_count_cache.get(uid)
        if hit and (now - hit[0]) < _COUNT_TTL:
            return hit[1]
    try:
        res = (client().table("products").select("id", count="exact")
               .eq("user_id", user_id).limit(1).execute())
        val = res.count or 0
        _cache_set(_prod_count_cache, uid, val, now)
        return val
    except Exception:
        return 0


def get_products(user_id: str, limit: int = 200):
    key = (str(user_id), int(limit))
    now = time.time()
    with _CACHE_LOCK:
        hit = _products_cache.get(key)
        if hit and (now - hit[0]) < _PRODUCTS_TTL:
            return hit[1]
    result = (client().table("products").select("*")
              .eq("user_id", user_id)
              .order("id", desc=True)
              .limit(limit).execute())
    data = result.data or []
    _cache_set(_products_cache, key, data, now)
    return data


def get_public_product(product_id: int):
    """Public məhsul (satıcı məlumatı olmadan, 30 san keş)."""
    pid = int(product_id)
    now = time.time()
    with _CACHE_LOCK:
        hit = _public_product_cache.get(pid)
        if hit and (now - hit[0]) < _PRODUCT_TTL:
            return hit[1]
    result = (client().table("products")
              .select("id,user_id,title,description,price,image_url,images,category,in_stock,created_at")
              .eq("id", pid).limit(1).execute())
    product = result.data[0] if result.data else None
    if product:
        from security import _is_blocked
        if _is_blocked(str(product["user_id"])):
            product = None
    _cache_set(_public_product_cache, pid, product, now)
    return product


def get_user_product(user_id: str, product_id: int):
    """Satıcının öz məhsulu (redaktə üçün)."""
    result = (client().table("products").select("*")
              .eq("id", product_id).eq("user_id", user_id).limit(1).execute())
    return result.data[0] if result.data else None


def update_product(user_id: str, product_id: int, title: str, description: str,
                   price, image_url: str, category: str, in_stock: bool,
                   images: list[str] | None = None):
    row = {
        "title": title,
        "description": description,
        "image_url": image_url,
        "category": category,
        "in_stock": in_stock,
        "price": price,
    }
    if images is not None:
        row["images"] = images
    (client().table("products").update(row)
     .eq("id", product_id).eq("user_id", user_id).execute())
    invalidate_products_cache(str(user_id), int(product_id))


def update_product_stock(user_id: str, product_id: int, in_stock: bool):
    """Satıcı öz məhsulunun stok vəziyyətini dəyişir."""
    (client().table("products").update({"in_stock": in_stock})
     .eq("id", product_id).eq("user_id", user_id).execute())
    invalidate_products_cache(str(user_id), int(product_id))


def delete_product(user_id: str, product_id: int):
    existing = get_user_product(user_id, product_id)
    (client().table("products").delete()
     .eq("id", product_id).eq("user_id", user_id).execute())
    invalidate_products_cache(str(user_id), int(product_id))
    if existing:
        urls = [existing.get("image_url") or ""] + list(existing.get("images") or [])
        for u in urls:
            if u:
                delete_product_image(u)


def upload_product_image(data: bytes, ext: str) -> str:
    """Şəkli Supabase Storage-a yükləyir, public URL qaytarır."""
    ext = (ext or "jpg").lower().lstrip(".")
    if ext == "jpeg":
        ext = "jpg"
    if ext not in ("jpg", "png", "webp", "gif"):
        ext = "jpg"
    mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
    name = f"{uuid.uuid4().hex}.{ext}"
    bucket = client().storage.from_("products")
    bucket.upload(name, data, {"content-type": mime})
    return f"{SUPABASE_URL}/storage/v1/object/public/products/{name}"


def delete_product_image(url: str) -> None:
    """URL-dən fayl adını çıxarıb Storage-dan silir. Path traversal qorumalıdır."""
    if not url:
        return
    marker = "/storage/v1/object/public/products/"
    if marker not in url:
        return
    try:
        name = url.split(marker)[-1].split("?")[0].strip()
        if not name or "/" in name or "\\" in name or ".." in name:
            return
        client().storage.from_("products").remove([name])
    except Exception as error:
        print("Storage silmə xətası:", type(error).__name__)


def update_zernio_connection(user_id: str, platform: str, connection_id: str):
    """Zernio bağlantı ID-sini bazaya yazır."""
    column_map = {
        "instagram": "instagram_id",
        "facebook": "facebook_id",
        "tiktok": "tiktok_id",
        "youtube": "youtube_id",
    }
    column = column_map.get(platform)
    if not column:
        return
    (
        client()
        .table("users")
        .update({column: connection_id})
        .eq("id", user_id)
        .execute()
    )
    invalidate_user_shop_cache(str(user_id))


# ---------- Sosial mesajlar və webhook ----------
_SOCIAL_COLS = {
    "instagram": "instagram_id",
    "facebook": "facebook_id",
    "tiktok": "tiktok_id",
    "youtube": "youtube_id",
}


def get_user_by_social_id(platform: str, account_id: str) -> dict | None:
    """Qoşulmuş sosial hesab ID-sinə görə satıcını tapır (60 san keş)."""
    plat = (platform or "").lower()
    col = _SOCIAL_COLS.get(plat)
    acc = str(account_id or "").strip()
    if not col or not acc:
        return None
    key = (plat, acc)
    now = time.time()
    with _CACHE_LOCK:
        hit = _social_id_cache.get(key)
        if hit and (now - hit[0]) < _SOCIAL_TTL:
            return hit[1]
    res = (
        client()
        .table("users")
        .select(_PUBLIC_COLS)
        .eq(col, acc)
        .limit(1)
        .execute()
    )
    val = _visible(res.data)
    _cache_set(_social_id_cache, key, val, now)
    return val


def social_event_exists(event_id: str) -> bool:
    """Eyni webhook hadisəsinin təkrar emal edilməsinin qarşısını alır."""
    if not event_id:
        return False
    res = (
        client()
        .table("social_messages")
        .select("id")
        .eq("event_id", event_id)
        .limit(1)
        .execute()
    )
    return bool(res.data)


def comment_answered(seller_id: str, platform: str, comment_id: str) -> bool:
    """Bu şərhə artıq cavab verilibmi (webhook və ya poller tərəfindən)?"""
    if not comment_id:
        return False
    res = (
        client()
        .table("social_messages")
        .select("id")
        .eq("seller_id", str(seller_id))
        .eq("platform", platform)
        .eq("comment_id", str(comment_id))
        .eq("status", "replied")
        .limit(1)
        .execute()
    )
    return bool(res.data)


def has_sent_store_link(seller_id: str, platform: str, sender_id: str) -> bool:
    """Bu alıcıya həmin platformada mağaza linki əvvəl göndərilibmi?"""
    res = (
        client()
        .table("social_messages")
        .select("id")
        .eq("seller_id", str(seller_id))
        .eq("platform", platform)
        .eq("sender_id", str(sender_id))
        .eq("sent_link", True)
        .limit(1)
        .execute()
    )
    return bool(res.data)


def get_dm_chat(seller_id: str, platform: str, sender_id: str, limit: int = 6) -> list[dict]:
    """
    Alıcı ilə davam edən DM söhbəti (köhnədən yeniyə). Boş siyahı: söhbət yoxdur,
    24 saatdan köhnədir və ya AI onu bağlayıb (is_relevant=False).
    """
    rows = (
        client()
        .table("social_messages")
        .select("incoming_text,reply_text,is_relevant,created_at")
        .eq("seller_id", str(seller_id))
        .eq("platform", platform)
        .eq("sender_id", str(sender_id))
        .eq("reply_channel", "dm")
        .eq("status", "replied")
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    ).data or []
    chat = []
    for row in rows:
        if not row.get("is_relevant"):
            break
        chat.append(row)
    if chat:
        last = datetime.fromisoformat(str(chat[0]["created_at"]).replace("Z", "+00:00"))
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - last > timedelta(hours=24):
            return []
    return chat[::-1]


def save_social_message(row: dict) -> None:
    """Gələn koment/DM və verilən cavabı Supabase-də saxlayır."""
    try:
        client().table("social_messages").insert(row).execute()
    except Exception as error:
        print("social_messages insert xətası:", type(error).__name__, error)


def get_social_history(seller_id: str, platform: str | None = None, limit: int = 50) -> list[dict]:
    """Satıcının saxlanmış koment/DM tarixçəsini qaytarır."""
    q = (
        client()
        .table("social_messages")
        .select("id,platform,event_type,account_id,conversation_id,post_id,comment_id,sender_id,incoming_text,reply_channel,reply_text,is_relevant,sent_link,status,created_at")
        .eq("seller_id", str(seller_id))
        .order("created_at", desc=True)
        .limit(limit)
    )
    if platform:
        q = q.eq("platform", platform.lower())
    return q.execute().data or []


def get_sellers_with_social(platform: str) -> list[dict]:
    """Verilən platformanı qoşmuş bütün satıcıları qaytarır."""
    col = _SOCIAL_COLS.get((platform or "").lower())
    if not col:
        return []
    res = (
        client()
        .table("users")
        .select(_PUBLIC_COLS)
        .not_.is_(col, "null")
        .execute()
    )
    return [u for u in res.data or [] if not u.get("is_blocked")]


# ---------- Admin ----------
ADMIN_PLATFORMS = ("instagram", "facebook", "tiktok", "youtube")
_ADMIN_COLS = (
    "id,name,shop_name,phone,shop_slug,delivery_info,work_hours,bio,created_at,is_blocked,"
    "instagram_id,facebook_id,tiktok_id,youtube_id"
)


def admin_list_users() -> list[dict]:
    return (client().table("users").select(_ADMIN_COLS)
            .order("created_at", desc=True).limit(1000).execute()).data or []


def admin_get_user(user_id):
    result = client().table("users").select(_ADMIN_COLS).eq("id", user_id).limit(1).execute()
    return result.data[0] if result.data else None


def admin_product_counts() -> dict[str, int]:
    now = time.time()
    with _CACHE_LOCK:
        hit = _admin_stats_cache.get("prod_counts")
        if hit and (now - hit[0]) < 20.0:
            return hit[1]
    rows = client().table("products").select("user_id").limit(10000).execute().data or []
    counts: dict[str, int] = {}
    for row in rows:
        counts[str(row["user_id"])] = counts.get(str(row["user_id"]), 0) + 1
    _cache_set(_admin_stats_cache, "prod_counts", counts, now)
    return counts


def admin_count(table: str):
    key = f"count:{table}"
    now = time.time()
    with _CACHE_LOCK:
        hit = _admin_stats_cache.get(key)
        if hit and (now - hit[0]) < 20.0:
            return hit[1]
    try:
        val = client().table(table).select("id", count="exact").limit(1).execute().count or 0
        _cache_set(_admin_stats_cache, key, val, now)
        return val
    except Exception as error:
        print("Say oxunmadı:", table, type(error).__name__)
        return "—"


def admin_set_blocked(user_id, blocked: bool):
    client().table("users").update({"is_blocked": blocked}).eq("id", user_id).execute()
    from security import forget_block_cache
    forget_block_cache(str(user_id))
    invalidate_user_shop_cache(str(user_id))
    invalidate_products_cache(str(user_id))


# ---------- Sifarişlər, AI qeydləri və bildirişlər ----------
def create_order(
    seller_id: str,
    platform: str,
    sender_id: str,
    customer_name: str,
    customer_phone: str,
    delivery_address: str,
    items_text: str,
    total_price=None,
    note: str = "",
) -> dict | None:
    clean_items = (items_text or "").strip()
    if not clean_items:
        raise ValueError("Sifariş mətni boş ola bilməz.")
    row = {
        "seller_id": str(seller_id),
        "platform": (platform or "shop").lower(),
        "sender_id": str(sender_id) if sender_id else None,
        "customer_name": (customer_name or "").strip() or None,
        "customer_phone": (customer_phone or "").strip() or None,
        "delivery_address": (delivery_address or "").strip() or None,
        "items_text": clean_items,
        "note": (note or "").strip() or None,
        "status": "new",
    }
    if total_price is not None:
        row["total_price"] = total_price
    res = client().table("orders").insert(row).execute()
    return res.data[0] if res.data else None


def get_orders(seller_id: str, limit: int = 100) -> list[dict]:
    res = (
        client()
        .table("orders")
        .select("*")
        .eq("seller_id", str(seller_id))
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    return res.data or []


def update_order_status(seller_id: str, order_id: int, status: str) -> None:
    if status not in ("new", "confirmed", "delivered", "cancelled"):
        return
    (
        client()
        .table("orders")
        .update({"status": status})
        .eq("id", int(order_id))
        .eq("seller_id", str(seller_id))
        .execute()
    )


def create_seller_notification(
    seller_id: str,
    title: str,
    body: str,
    kind: str = "order",
    platform: str | None = None,
    sender_id: str | None = None,
    order_id: int | None = None,
) -> bool:
    clean_title = (title or "").strip()[:200]
    clean_body = (body or "").strip()[:2000]
    if not clean_title and not clean_body:
        return False
    row = {
        "seller_id": str(seller_id),
        "kind": kind if kind in ("order", "ai_note") else "ai_note",
        "title": clean_title or "Bildiriş",
        "body": clean_body,
        "platform": (platform or "").lower() or None,
        "sender_id": str(sender_id) if sender_id else None,
        "order_id": order_id,
        "is_read": False,
    }
    try:
        client().table("seller_notifications").insert(row).execute()
        from config import invalidate_unread
        invalidate_unread(str(seller_id))
        return True
    except Exception as error:
        print("seller_notifications insert xətası:", type(error).__name__, error)
        return False


def get_seller_notifications(seller_id: str, limit: int = 100) -> list[dict]:
    try:
        res = (
            client()
            .table("seller_notifications")
            .select("*")
            .eq("seller_id", str(seller_id))
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )
        return res.data or []
    except Exception as error:
        print("seller_notifications oxunmadı:", type(error).__name__, error)
        return []


def count_unread_notifications(seller_id: str) -> int:
    try:
        res = (
            client()
            .table("seller_notifications")
            .select("id", count="exact")
            .eq("seller_id", str(seller_id))
            .eq("is_read", False)
            .limit(1)
            .execute()
        )
        return res.count or 0
    except Exception:
        return 0


def mark_notifications_read(seller_id: str) -> None:
    try:
        (
            client()
            .table("seller_notifications")
            .update({"is_read": True})
            .eq("seller_id", str(seller_id))
            .eq("is_read", False)
            .execute()
        )
        from config import invalidate_unread
        invalidate_unread(str(seller_id))
    except Exception as error:
        print("seller_notifications update xətası:", type(error).__name__, error)


def get_buyer_conversations(seller_id: str, limit: int = 300) -> list[dict]:
    """social_messages cədvəlindən alıcı söhbətlərini (platform, sender_id) üzrə qruplaşdırır."""
    try:
        rows = get_social_history(seller_id, limit=limit)
    except Exception as error:
        print("Alıcı söhbətləri oxunmadı:", type(error).__name__, error)
        return []

    grouped: dict[tuple[str, str], dict] = {}
    for row in rows:
        if row.get("status") == "skipped":
            continue
        platform = (row.get("platform") or "sosial").lower()
        sender_id = str(row.get("sender_id") or row.get("conversation_id") or "alıcı")
        key = (platform, sender_id)
        if key not in grouped:
            grouped[key] = {
                "key": f"{platform}:{sender_id}",
                "platform": platform,
                "sender_id": sender_id,
                "last_text": row.get("incoming_text") or "",
                "last_at": row.get("created_at") or "",
                "messages": [],
            }
        grouped[key]["messages"].append({
            "event_type": row.get("event_type") or "dm",
            "incoming": row.get("incoming_text") or "",
            "reply": row.get("reply_text") or "",
            "channel": row.get("reply_channel") or "",
            "created_at": row.get("created_at") or "",
        })

    conversations = []
    for conv in grouped.values():
        conv["messages"].reverse()
        conv["count"] = len(conv["messages"])
        conversations.append(conv)
    return conversations


# ---------- Açar sözlü şərh -> DM (Comment-to-DM) ----------
_AZ_TR = str.maketrans("əışçöüğ", "eiscoug")


def _norm_kw(text: str) -> str:
    t = (text or "").lower().replace("\u0307", "").translate(_AZ_TR)
    return re.sub(r"[^a-z0-9\s]+", " ", t).strip()


def find_comment_trigger(seller_id: str, platform: str, text: str, post_id: str = "") -> dict | None:
    """Şərh mətni satıcının aktiv açar söz qaydasına düşürsə onu qaytarır."""
    try:
        rows = (
            client()
            .table("comment_triggers")
            .select("*")
            .eq("seller_id", str(seller_id))
            .eq("is_active", True)
            .execute()
        ).data or []
    except Exception as error:
        print("comment_triggers oxunmadı:", type(error).__name__, error)
        return None

    clean_text = _norm_kw(text)
    if not clean_text:
        return None
    words = set(clean_text.split())
    plat = (platform or "").lower()

    rows.sort(key=lambda r: (0 if r.get("post_id") else 1, -(r.get("id") or 0)))

    for r in rows:
        r_plat = (r.get("platform") or "all").lower()
        if r_plat not in ("all", plat):
            continue
        r_post = (r.get("post_id") or "").strip()
        if r_post and r_post != str(post_id or "").strip():
            continue

        kw = _norm_kw(r.get("keyword") or "")
        if not kw:
            continue
        mode = (r.get("match_mode") or "word").lower()

        if mode == "exact" and clean_text == kw:
            return r
        if mode == "contains" and kw in clean_text:
            return r
        if mode == "word" and (kw in words or f" {kw} " in f" {clean_text} "):
            return r
    return None


def list_comment_triggers(seller_id: str, platform: str | None = None) -> list[dict]:
    """Satıcının açar sözlü Comment-to-DM qaydalarını qaytarır."""
    try:
        rows = (
            client()
            .table("comment_triggers")
            .select("*")
            .eq("seller_id", str(seller_id))
            .order("id", desc=True)
            .execute()
        ).data or []
    except Exception as error:
        print("comment_triggers siyahı xətası:", type(error).__name__, error)
        return []
    if not platform:
        return rows
    plat = platform.lower()
    return [r for r in rows if (r.get("platform") or "all").lower() in ("all", plat)]


def create_comment_trigger(
    seller_id: str,
    platform: str,
    keyword: str,
    dm_text: str,
    match_mode: str = "word",
    post_id: str = "",
    public_reply: str = "",
) -> dict | None:
    kw = (keyword or "").strip()[:60]
    msg = (dm_text or "").strip()[:1000]
    if not (kw and msg):
        return None
    mode = (match_mode or "word").lower()
    if mode not in ("word", "exact", "contains"):
        mode = "word"
    plat = (platform or "all").lower()
    if plat not in ("all", "instagram", "facebook", "tiktok", "youtube"):
        plat = "all"
    row = {
        "seller_id": str(seller_id),
        "platform": plat,
        "post_id": (post_id or "").strip()[:120] or None,
        "keyword": kw,
        "match_mode": mode,
        "dm_text": msg,
        "public_reply": (public_reply or "").strip()[:300] or None,
        "is_active": True,
    }
    res = client().table("comment_triggers").insert(row).execute()
    return res.data[0] if res.data else None


def delete_comment_trigger(seller_id: str, trigger_id: int) -> None:
    (
        client()
        .table("comment_triggers")
        .delete()
        .eq("id", int(trigger_id))
        .eq("seller_id", str(seller_id))
        .execute()
    )


def delete_notification(seller_id: str, note_id: str) -> None:
    (client().table("seller_notifications").delete()
     .eq("id", note_id).eq("seller_id", str(seller_id)).execute())
    from config import invalidate_unread
    invalidate_unread(str(seller_id))


def clear_notes(seller_id: str) -> None:
    """Bütün AI qeydlərini silir (sifarişlərə toxunmur)."""
    (client().table("seller_notifications").delete()
     .eq("seller_id", str(seller_id)).eq("kind", "ai_note").execute())
    from config import invalidate_unread
    invalidate_unread(str(seller_id))


def delete_order(seller_id: str, order_id: int) -> None:
    (client().table("seller_notifications").delete()
     .eq("order_id", int(order_id)).eq("seller_id", str(seller_id)).execute())
    (client().table("orders").delete()
     .eq("id", int(order_id)).eq("seller_id", str(seller_id)).execute())
    from config import invalidate_unread
    invalidate_unread(str(seller_id))