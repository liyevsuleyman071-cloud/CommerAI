"""Paketlər, limitlər və funksiya açarları. Qiymət və limitlər admin panelindən dəyişdirilir."""
from datetime import datetime, timedelta, timezone

from database import client

BAKU = timezone(timedelta(hours=4))

PLAN_KEYS = ("free", "standard", "pro")
FEATURES = {
    "chat": "AI köməkçi (çat)",
    "social": "Sosial hesab qoşmaq",
    "auto_reply": "DM və şərhlərə AI cavabı",
    "posting": "Planlı paylaşım",
    "shop_ai": "Mağazada AI köməkçi",
}
# açar -> (ad, dövr). -1 limitsiz deməkdir
LIMITS = {
    "products": ("Məhsul sayı", "total"),
    "chat_daily": ("AI çat mesajı (gündə)", "day"),
    "replies_monthly": ("Müştəriyə AI cavabı (ayda)", "month"),
    "posts_monthly": ("Planlı paylaşım (ayda)", "month"),
}
ALL_ON = {key: True for key in FEATURES}
# Bazada paket yazılmayıbsa bunlar işlənir
DEFAULTS = {
    "free": {"name": "Başlanğıc", "price": 0, "features": ALL_ON,
             "limits": {"products": 20, "chat_daily": 20, "replies_monthly": 50, "posts_monthly": 5}},
    "standard": {"name": "Standart", "price": 19, "features": ALL_ON,
                 "limits": {"products": 200, "chat_daily": 100, "replies_monthly": 1000, "posts_monthly": 60}},
    "pro": {"name": "Pro", "price": 49, "features": ALL_ON,
            "limits": {"products": -1, "chat_daily": -1, "replies_monthly": -1, "posts_monthly": -1}},
}


def all_plans() -> dict[str, dict]:
    plans = {key: {**DEFAULTS[key], "key": key} for key in PLAN_KEYS}
    try:
        rows = client().table("plans").select("*").execute().data or []
    except Exception as error:
        print("Paketlər oxunmadı:", type(error).__name__)
        rows = []
    for row in rows:
        if row.get("key") in plans:
            base = plans[row["key"]]
            plans[row["key"]] = {
                "key": row["key"], "name": row.get("name") or base["name"], "price": row.get("price", 0),
                "features": {**base["features"], **(row.get("features") or {})},
                "limits": {**base["limits"], **(row.get("limits") or {})},
            }
    for plan in plans.values():
        price = float(plan["price"] or 0)
        plan["price"] = int(price) if price.is_integer() else price
    return plans


def save_plan(key: str, name: str, price: float, features: dict, limits: dict):
    client().table("plans").upsert(
        {"key": key, "name": name, "price": price, "features": features, "limits": limits}
    ).execute()


def set_user_plan(user_id: str, plan: str, overrides: dict):
    client().table("users").update({"plan": plan, "feature_overrides": overrides}).eq("id", user_id).execute()


def access(user_id) -> dict:
    """İstifadəçinin paketi, açıq funksiyaları və limitləri."""
    try:
        rows = client().table("users").select("plan,feature_overrides").eq("id", user_id).limit(1).execute().data
        row = rows[0] if rows else {}
    except Exception as error:
        # Baza oxunmasa sayt dayanmasın deyə heç nəyi bağlamırıq
        print("Paket yoxlanmadı:", type(error).__name__)
        return {"plan": {"key": "?", "name": "?", "price": 0}, "features": dict(ALL_ON),
                "limits": {k: -1 for k in LIMITS}, "overrides": {}}
    plans = all_plans()
    plan = plans.get(row.get("plan") or "free", plans["free"])
    overrides = {k: bool(v) for k, v in (row.get("feature_overrides") or {}).items() if k in FEATURES}
    return {"plan": plan, "features": {**plan["features"], **overrides},
            "limits": plan["limits"], "overrides": overrides}


def has_feature(user_id, feature: str) -> bool:
    return bool(access(user_id)["features"].get(feature))


def _period(kind: str) -> str:
    return datetime.now(BAKU).strftime("%Y-%m-%d" if LIMITS[kind][1] == "day" else "%Y-%m")


def try_use(user_id, kind: str) -> bool:
    """Limit dolmayıbsa bir istifadə yazır və True qaytarır."""
    limit = int(access(user_id)["limits"].get(kind, -1))
    try:
        return bool(client().rpc("try_use", {"p_user": str(user_id), "p_kind": kind,
                                             "p_period": _period(kind), "p_limit": limit}).execute().data)
    except Exception as error:
        print("Limit yazılmadı:", type(error).__name__)
        return limit != 0


def give_back(user_id, kind: str):
    """Əməliyyat alınmayanda istifadəni geri qaytarır."""
    try:
        client().rpc("give_back", {"p_user": str(user_id), "p_kind": kind, "p_period": _period(kind)}).execute()
    except Exception as error:
        print("Limit geri qaytarılmadı:", type(error).__name__)


def usage(user_id) -> list[dict]:
    """Paket səhifəsi üçün: hər limit üzrə istifadə."""
    limits = access(user_id)["limits"]
    result = []
    for kind, (label, period) in LIMITS.items():
        used = 0
        try:
            if period == "total":
                used = client().table("products").select("id", count="exact").eq(
                    "user_id", user_id).limit(1).execute().count or 0
            else:
                rows = client().table("usage_counters").select("count").eq("user_id", str(user_id)).eq(
                    "kind", kind).eq("period", _period(kind)).limit(1).execute().data
                used = rows[0]["count"] if rows else 0
        except Exception as error:
            print("İstifadə oxunmadı:", type(error).__name__)
        result.append({"label": label, "used": used, "limit": limits.get(kind, -1)})
    return result


def can_add_product(user_id) -> bool:
    limit = int(access(user_id)["limits"].get("products", -1))
    if limit < 0:
        return True
    try:
        count = client().table("products").select("id", count="exact").eq(
            "user_id", user_id).limit(1).execute().count or 0
    except Exception as error:
        print("Məhsul sayı oxunmadı:", type(error).__name__)
        return True
    return count < limit