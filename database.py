"""Supabase ilə bütün əlaqə bu fayldadır. Cədvəl dəyişsə, yalnız burada düzəliş edirsiniz."""
import random
import re
from functools import lru_cache

from supabase import create_client

from config import SUPABASE_KEY, SUPABASE_URL


@lru_cache
def client():
    return create_client(SUPABASE_URL, SUPABASE_KEY)


def find_user(phone: str):
    result = client().table("users").select("*").eq("phone", phone).limit(1).execute()
    return result.data[0] if result.data else None


def _generate_unique_slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9._-]+", "-", (name or "user").strip().lower())
    base = re.sub(r"-{2,}", "-", base).strip("-._")[:40] or "user"
    for _ in range(10):
        slug = f"{base}-{random.randint(1000, 9999)}"
        res = client().table("users").select("id").eq("shop_slug", slug).limit(1).execute()
        if not res.data:
            return slug
    return f"{base}-{random.randint(10000, 99999)}"


def create_user(phone: str, name: str, password_hash: str):
    slug = _generate_unique_slug(name)
    result = client().table("users").insert(
        {"phone": phone, "name": name, "password-hash": password_hash, "shop_slug": slug}
    ).execute()
    return result.data[0]

_PUBLIC_COLS = (
    "id,name,phone,shop_slug,delivery_info,work_hours,bio,"
    "instagram_url,tiktok_url,youtube_url,telegram_url,"
    "youtube_channel"
)

_STORE_COLS = (
    "id,name,phone,shop_slug,delivery_info,work_hours,bio,"
    "instagram_url,tiktok_url,youtube_url,telegram_url,"
    "youtube_channel,youtube_api_key"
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
    return result.data[0] if result.data else None


def update_user_name(user_id: str, name: str):
    client().table("users").update({"name": name}).eq("id", user_id).execute()


def get_user_by_slug(slug: str):
    result = (client().table("users")
              .select(_PUBLIC_COLS)
              .eq("shop_slug", slug).limit(1).execute())
    return result.data[0] if result.data else None

def update_store_info(user_id: str, delivery_info: str, work_hours: str, bio: str,
                      instagram_url: str = "", tiktok_url: str = "",
                      youtube_url: str = "", telegram_url: str = ""):
    client().table("users").update({
        "delivery_info": delivery_info,
        "work_hours": work_hours,
        "bio": bio,
        "instagram_url": instagram_url,
        "tiktok_url": tiktok_url,
        "youtube_url": youtube_url,
        "telegram_url": telegram_url,
    }).eq("id", user_id).execute()


def get_user_name(user_id: str):
    result = client().table("users").select("name").eq("id", user_id).limit(1).execute()
    return result.data[0]["name"] if result.data else None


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
    return result.data[0] if result.data else None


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


def get_youtube_account(user_id: str):
    """İstifadəçinin ümumi YouTube kanal və API açarı məlumatlarını oxuyur."""
    result = (
        client()
        .table("users")
        .select("id,youtube_channel,youtube_api_key")
        .eq("id", user_id)
        .limit(1)
        .execute()
    )
    return result.data[0] if result.data else None


def update_youtube_account(user_id: str, youtube_channel: str | None, youtube_api_key: str | None):
    """İstifadəçinin ümumi YouTube kanal və API açarı məlumatlarını yeniləyir."""
    (
        client()
        .table("users")
        .update({
            "youtube_channel": youtube_channel,
            "youtube_api_key": youtube_api_key,
        })
        .eq("id", user_id)
        .execute()
    )