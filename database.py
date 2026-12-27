"""Supabase ilə bütün əlaqə bu fayldadır. Cədvəl dəyişsə, yalnız burada düzəliş edirsiniz."""
from datetime import datetime, timedelta, timezone
import random
import re
from functools import lru_cache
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
    result = client().table("users").select("*").eq("phone", phone).limit(1).execute()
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
    """Profil səhifəsi üçün istifadəçi məlumatları."""
    result = (client().table("users")
              .select(_STORE_COLS + ",created_at")
              .eq("id", user_id).limit(1).execute())
    return result.data[0] if result.data else None

def get_user_public(user_id: str):
    """Public mağaza səhifəsi üçün ad, telefon, slug və mağaza məlumatları."""
    result = (client().table("users")
              .select(_PUBLIC_COLS)
              .eq("id", user_id).limit(1).execute())
    return _visible(result.data)

def update_user_name(user_id: str, name: str):
    client().table("users").update({"name": name}).eq("id", user_id).execute()

def get_user_by_slug(slug: str):
    result = (client().table("users")
              .select(_PUBLIC_COLS)
              .eq("shop_slug", slug).limit(1).execute())
    return _visible(result.data)

def update_store_info(user_id: str, delivery_info: str, work_hours: str, bio: str,
                      telegram_url: str = "", shop_name: str = ""):
    client().table("users").update({
        "shop_name": shop_name or None,
        "delivery_info": delivery_info,
        "work_hours": work_hours,
        "bio": bio,
        "telegram_url": telegram_url,
    }).eq("id", user_id).execute()

def get_header_info(user_id: str):
    """Səhifə başlığı üçün: (istifadəçi adı, mağaza adı)."""
    result = client().table("users").select("name,shop_name").eq("id", user_id).limit(1).execute()
    if not result.data:
        return None, None
    return result.data[0]["name"], result.data[0].get("shop_name")

def save_message(user_id: str, message: str, answer: str):
    client().table("messages").insert(
        {"user_id": user_id, "message": message, "answer": answer}
    ).execute()

def get_history(user_id: str, limit: int = 50):
    result = (client().table("messages").select("message,answer")
              .eq("user_id", user_id)
              .order("id", desc=True)
              .limit(limit).execute())
    return result.data[::-1]

def clear_history(user_id: str):
    client().table("messages").delete().eq("user_id", user_id).execute()

def count_messages(user_id: str) -> int:
    try:
        result = (client().table("messages").select("id", count="exact")
                  .eq("user_id", user_id).execute())
        return result.count or 0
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
    return result.data[0] if result.data else None

def get_products(user_id: str, limit: int = 200):
    result = (client().table("products").select("*")
              .eq("user_id", user_id)
              .order("id", desc=True)
              .limit(limit).execute())
    return result.data

def get_public_product(product_id: int):
    """Public məhsul (satıcı məlumatı olmadan, yalnız məhsul)."""
    result = (client().table("products")
              .select("id,user_id,title,description,price,image_url,images,category,in_stock,created_at")
              .eq("id", product_id).limit(1).execute())
    product = result.data[0] if result.data else None
    # Bloklanmış satıcının məhsulu açıq səhifədə görünmür
    if product and is_user_blocked(product["user_id"]):
        return None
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

def update_product_stock(user_id: str, product_id: int, in_stock: bool):
    """Satıcı öz məhsulunun stok vəziyyətini dəyişir."""
    (client().table("products").update({"in_stock": in_stock})
     .eq("id", product_id).eq("user_id", user_id).execute())

def delete_product(user_id: str, product_id: int):
    (client().table("products").delete()
     .eq("id", product_id).eq("user_id", user_id).execute())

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
    
# ---------- Sosial mesajlar və webhook ----------
_SOCIAL_COLS = {
    "instagram": "instagram_id",
    "facebook": "facebook_id",
    "tiktok": "tiktok_id",
    "youtube": "youtube_id",
}


def get_user_by_social_id(platform: str, account_id: str) -> dict | None:
    """Qoşulmuş sosial hesab ID-sinə görə satıcını tapır."""
    col = _SOCIAL_COLS.get((platform or "").lower())
    if not col or not account_id:
        return None
    res = (
        client()
        .table("users")
        .select(_PUBLIC_COLS)
        .eq(col, str(account_id))
        .limit(1)
        .execute()
    )
    return _visible(res.data)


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
        .select("*")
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
# Şifrə hash-i heç vaxt admin səhifəsinə göndərilmir
_ADMIN_COLS = ("id,name,shop_name,phone,shop_slug,delivery_info,work_hours,bio,created_at,is_blocked,"
               "instagram_id,facebook_id,tiktok_id,youtube_id")


def admin_list_users() -> list[dict]:
    return (client().table("users").select(_ADMIN_COLS)
            .order("created_at", desc=True).limit(1000).execute()).data or []


def admin_get_user(user_id: str):
    result = client().table("users").select(_ADMIN_COLS).eq("id", user_id).limit(1).execute()
    return result.data[0] if result.data else None


def admin_product_counts() -> dict[str, int]:
    rows = client().table("products").select("user_id").limit(10000).execute().data or []
    counts: dict[str, int] = {}
    for row in rows:
        counts[str(row["user_id"])] = counts.get(str(row["user_id"]), 0) + 1
    return counts


def admin_count(table: str):
    try:
        return client().table(table).select("id", count="exact").limit(1).execute().count or 0
    except Exception as error:
        print("Say oxunmadı:", table, type(error).__name__)
        return "—"


def admin_set_blocked(user_id: str, blocked: bool):
    client().table("users").update({"is_blocked": blocked}).eq("id", user_id).execute()
    from security import forget_block_cache
    forget_block_cache(str(user_id))