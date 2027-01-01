"""Paketlər, limitlər və funksiya açarları. Qiymət, xüsusiyyət və limitlər admin panelindən idarə olunur."""
import copy
import threading
import time
from datetime import datetime, timedelta, timezone

from database import client

_PLANS_CACHE: tuple[float, dict] | None = None
_PLANS_TTL = 60.0
_USER_PLAN_CACHE: dict[str, tuple[float, dict]] = {}
_USER_PLAN_TTL = 30.0
_PLAN_CACHE_MAX = 5000
_PLAN_LOCK = threading.Lock()


def invalidate_plans_cache() -> None:
    global _PLANS_CACHE
    with _PLAN_LOCK:
        _PLANS_CACHE = None


def invalidate_user_plan_cache(user_id: str) -> None:
    with _PLAN_LOCK:
        _USER_PLAN_CACHE.pop(str(user_id), None)

BAKU = timezone(timedelta(hours=4))

PLAN_KEYS = ("free", "standard", "pro")

FEATURES = {
    "chat": "AI köməkçi (çat)",
    "social": "Sosial hesab qoşmaq",
    "auto_reply": "DM və şərhlərə AI cavabı",
    "comment_trigger": "Şərh → DM trigger söz (AI-sız)",
    "posting": "Planlı paylaşım",
    "shop_ai": "Mağazada AI köməkçi",
    "ai_link": "Link və şəkildən AI məhsul oxuma",
    "social_analyst": "AI video və sosial analitika",
    "orders": "AI sifariş qəbulu və bildirişlər",
}

# açar -> (ad, dövr). -1 limitsiz deməkdir
LIMITS = {
    "products": ("Məhsul sayı", "total"),
    "social_accounts": ("Qoşulan sosial hesab sayı", "total_social"),
    "chat_daily": ("AI çat mesajı (gündə)", "day"),
    "replies_monthly": ("Müştəriyə AI cavabı (ayda)", "month"),
    "triggers_monthly": ("Trigger DM cavabı (ayda)", "month"),
    "posts_monthly": ("Planlı paylaşım (ayda)", "month"),
    "ai_imports_monthly": ("AI link/şəkil oxuma (ayda)", "month"),
}

ALL_ON = {key: True for key in FEATURES}
ALL_OFF = {key: False for key in FEATURES}

DEFAULTS = {
    "free": {
        "name": "Başlanğıc",
        "price": 0,
        "features": {
            **ALL_ON,
            "social": False,
            "auto_reply": False,
            "comment_trigger": False,
            "posting": False,
            "social_analyst": False,
        },
        "limits": {
            "products": 15,
            "social_accounts": 0,
            "chat_daily": 15,
            "replies_monthly": 50,
            "triggers_monthly": 0,
            "posts_monthly": 0,
            "ai_imports_monthly": 10,
        },
    },
    "standard": {
        "name": "Standart",
        "price": 29,
        "features": ALL_ON,
        "limits": {
            "products": 150,
            "social_accounts": 2,
            "chat_daily": 80,
            "replies_monthly": 1000,
            "triggers_monthly": 2000,
            "posts_monthly": 60,
            "ai_imports_monthly": 100,
        },
    },
    "pro": {
        "name": "Pro",
        "price": 59,
        "features": ALL_ON,
        "limits": {
            "products": -1,
            "social_accounts": 4,
            "chat_daily": 200,
            "replies_monthly": 5000,
            "triggers_monthly": 10000,
            "posts_monthly": 200,
            "ai_imports_monthly": 500,
        },
    },
}


def all_plans(force: bool = False) -> dict[str, dict]:
    global _PLANS_CACHE
    now = time.time()
    if not force:
        with _PLAN_LOCK:
            if _PLANS_CACHE and (now - _PLANS_CACHE[0]) < _PLANS_TTL:
                return copy.deepcopy(_PLANS_CACHE[1])

    plans = {key: {**copy.deepcopy(DEFAULTS[key]), "key": key} for key in PLAN_KEYS}
    ok = True
    try:
        rows = client().table("plans").select("*").execute().data or []
    except Exception as error:
        print("Paketlər oxunmadı:", type(error).__name__)
        rows = []
        ok = False
    for row in rows:
        if row.get("key") in plans:
            base = plans[row["key"]]
            plans[row["key"]] = {
                "key": row["key"],
                "name": row.get("name") or base["name"],
                "price": row.get("price", 0),
                "features": {**base["features"], **(row.get("features") or {})},
                "limits": {**base["limits"], **(row.get("limits") or {})},
            }
    for plan in plans.values():
        price = float(plan["price"] or 0)
        plan["price"] = int(price) if price.is_integer() else price
    if ok:
        with _PLAN_LOCK:
            _PLANS_CACHE = (now, copy.deepcopy(plans))
    return plans


def save_plan(key: str, name: str, price: float, features: dict, limits: dict):
    client().table("plans").upsert(
        {"key": key, "name": name, "price": price, "features": features, "limits": limits}
    ).execute()
    invalidate_plans_cache()


def set_user_plan(user_id: str, plan: str, overrides: dict, limit_overrides: dict | None = None):
    payload = {"plan": plan, "feature_overrides": overrides}
    if limit_overrides is not None:
        payload["limit_overrides"] = limit_overrides
    client().table("users").update(payload).eq("id", user_id).execute()
    invalidate_user_plan_cache(str(user_id))


def access(user_id) -> dict:
    """İstifadəçinin paketi, açıq funksiyaları, limitləri və fərdi istisnaları.
    Baza xətası olduqda fail-closed (funksiyalar bağlı, limitlər 0) qaytarır."""
    uid = str(user_id)
    now = time.time()
    with _PLAN_LOCK:
        cached = _USER_PLAN_CACHE.get(uid)
        row = cached[1] if cached and (now - cached[0]) < _USER_PLAN_TTL else None

    if row is None:
        try:
            rows = (
                client()
                .table("users")
                .select("plan,feature_overrides,limit_overrides")
                .eq("id", user_id)
                .limit(1)
                .execute()
                .data
            )
            row = rows[0] if rows else {}
        except Exception:
            try:
                rows = (
                    client()
                    .table("users")
                    .select("plan,feature_overrides")
                    .eq("id", user_id)
                    .limit(1)
                    .execute()
                    .data
                )
                row = rows[0] if rows else {}
            except Exception as error:
                print("Paket yoxlanmadı:", type(error).__name__)
                return {
                    "plan": {"key": "?", "name": "?", "price": 0},
                    "features": dict(ALL_OFF),
                    "limits": {k: 0 for k in LIMITS},
                    "overrides": {},
                    "limit_overrides": {},
                }
        with _PLAN_LOCK:
            _USER_PLAN_CACHE[uid] = (now, row)
            if len(_USER_PLAN_CACHE) > _PLAN_CACHE_MAX:
                for k in list(_USER_PLAN_CACHE.keys())[: len(_USER_PLAN_CACHE) - _PLAN_CACHE_MAX]:
                    _USER_PLAN_CACHE.pop(k, None)

    plans = all_plans()
    plan = plans.get(row.get("plan") or "free", plans["free"])
    overrides = {k: bool(v) for k, v in (row.get("feature_overrides") or {}).items() if k in FEATURES}
    limit_overrides = {}
    for k, v in (row.get("limit_overrides") or {}).items():
        if k in LIMITS and v is not None and v != "":
            try:
                limit_overrides[k] = max(-1, int(v))
            except (TypeError, ValueError):
                pass
    return {
        "plan": plan,
        "features": {**plan["features"], **overrides},
        "limits": {**plan["limits"], **limit_overrides},
        "overrides": overrides,
        "limit_overrides": limit_overrides,
    }


def has_feature(user_id, feature: str) -> bool:
    return bool(access(user_id)["features"].get(feature))


def _period(kind: str) -> str:
    return datetime.now(BAKU).strftime("%Y-%m-%d" if LIMITS[kind][1] == "day" else "%Y-%m")


def try_use(user_id, kind: str) -> bool:
    limit = int(access(user_id)["limits"].get(kind, 0))
    if limit == 0:
        return False
    try:
        return bool(client().rpc("try_use", {
            "p_user": str(user_id), "p_kind": kind,
            "p_period": _period(kind), "p_limit": limit,
        }).execute().data)
    except Exception as error:
        print("Limit yazılmadı:", type(error).__name__)
        return False  # fail-closed


def give_back(user_id, kind: str, period: str | None = None):
    try:
        client().rpc("give_back", {
            "p_user": str(user_id), "p_kind": kind, "p_period": period or _period(kind),
        }).execute()
    except Exception as error:
        print("Limit geri qaytarılmadı:", type(error).__name__)


def _social_count(user_id) -> int | None:
    try:
        rows = (
            client()
            .table("users")
            .select("instagram_id,facebook_id,tiktok_id,youtube_id")
            .eq("id", user_id)
            .limit(1)
            .execute()
            .data
        )
        u = rows[0] if rows else {}
        return sum(1 for p in ("instagram_id", "facebook_id", "tiktok_id", "youtube_id") if u.get(p))
    except Exception as error:
        print("Sosial hesab sayı oxunmadı:", type(error).__name__)
        return None


def usage(user_id) -> list[dict]:
    from database import count_products
    limits = access(user_id)["limits"]
    day_p = datetime.now(BAKU).strftime("%Y-%m-%d")
    month_p = datetime.now(BAKU).strftime("%Y-%m")
    counters: dict[tuple[str, str], int] = {}
    try:
        rows = (
            client()
            .table("usage_counters")
            .select("kind,period,count")
            .eq("user_id", str(user_id))
            .in_("period", [day_p, month_p])
            .execute()
            .data
            or []
        )
        for r in rows:
            counters[(str(r.get("kind") or ""), str(r.get("period") or ""))] = int(r.get("count") or 0)
    except Exception as error:
        print("İstifadə oxunmadı:", type(error).__name__)

    prod_count = None
    social_count = None
    result = []
    for kind, (label, period) in LIMITS.items():
        used = 0
        try:
            if period == "total":
                if prod_count is None:
                    prod_count = count_products(str(user_id))
                used = prod_count
            elif period == "total_social":
                if social_count is None:
                    social_count = _social_count(user_id) or 0
                used = social_count
            else:
                p_val = day_p if period == "day" else month_p
                used = counters.get((kind, p_val), 0)
        except Exception as error:
            print("İstifadə oxunmadı:", type(error).__name__)
        result.append({"label": label, "used": used, "limit": limits.get(kind, 0)})
    return result


def can_add_product(user_id) -> bool:
    limit = int(access(user_id)["limits"].get("products", 0))
    if limit == 0:
        return False
    if limit < 0:
        return True
    try:
        from database import count_products
        count = count_products(str(user_id))
    except Exception as error:
        print("Məhsul sayı oxunmadı:", type(error).__name__)
        return False  # fail-closed
    return count < limit


def can_connect_social(user_id) -> bool:
    limit = int(access(user_id)["limits"].get("social_accounts", 0))
    if limit == 0:
        return False
    if limit < 0:
        return True
    count = _social_count(user_id)
    if count is None:
        return False  # fail-closed
    return count < limit