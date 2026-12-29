"""Satıcının sosial şəbəkə post/videolarını dəqiq seçən və analiz edən modul (Zernio API v2)."""
import difflib
import json
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from config import ZERNIO_API_KEY, ZERNIO_API_V2, ai_model_chain, build_llm, is_retryable_ai_error
from database import get_user_public

PLATFORMS = ("instagram", "facebook", "tiktok", "youtube")
BAKU = timezone(timedelta(hours=4))
WEEKDAYS_AZ = ("Bazar ertəsi", "Çərşənbə axşamı", "Çərşənbə", "Cümə axşamı", "Cümə", "Şənbə", "Bazar")

_POSTS_CACHE: dict[str, tuple[float, list[dict]]] = {}
_CACHE_TTL = 300  # 5 dəqiqə

_AZ_MAP = str.maketrans({
    "ə": "e", "Ə": "e",
    "ı": "i", "I": "i", "İ": "i",
    "ş": "s", "Ş": "s",
    "ç": "c", "Ç": "c",
    "ğ": "g", "Ğ": "g",
    "ö": "o", "Ö": "o",
    "ü": "u", "Ü": "u",
})


def _norm(text: str) -> str:
    t = (text or "").translate(_AZ_MAP).lower()
    t = re.sub(r"[^a-z0-9\s]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BAKU)
    except ValueError:
        return None


def _safe_int(val) -> int:
    try:
        return int(val or 0)
    except (TypeError, ValueError):
        return 0


def _safe_float(val) -> float:
    try:
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0


def fetch_seller_posts(platform: str, account_id: str, force: bool = False) -> list[dict]:
    """Yalnız verilmiş satıcının hesabındakı post/videoları Zernio API v2-dən çəkir."""
    platform = (platform or "").lower().strip()
    account_id = str(account_id or "").strip()
    if not (platform in PLATFORMS and account_id and ZERNIO_API_KEY):
        return []

    cache_key = f"{platform}:{account_id}"
    if not force:
        cached = _POSTS_CACHE.get(cache_key)
        if cached and (time.time() - cached[0]) < _CACHE_TTL:
            return cached[1]

    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}"}
    rows = []
    try:
        r = httpx.get(
            f"{ZERNIO_API_V2}/metrics/posts",
            headers=headers,
            params={"accountId": account_id, "granularity": "total", "include": "post", "limit": 100},
            timeout=15,
        )
        if r.status_code == 200:
            body = r.json()
            rows = body.get("data") or body.get("posts") or body.get("rows") or []
        else:
            print(f"[Analyst] {platform} metrics/posts status:", r.status_code, r.text[:200])
    except Exception as e:
        print(f"[Analyst] {platform} posts xətası:", type(e).__name__, e)

    parsed: list[dict] = []
    for p in rows:
        row_acc = p.get("accountId")
        if isinstance(row_acc, dict):
            row_acc = row_acc.get("id") or row_acc.get("_id")
        if row_acc and str(row_acc) != account_id:
            continue

        m = p.get("metrics") or p.get("analytics") or p
        post = p.get("post") or {}
        raw_title = str(post.get("title") or p.get("title") or "").strip()
        raw_caption = str(post.get("content") or p.get("content") or p.get("caption") or p.get("description") or "").strip()
        full_text = f"{raw_title} {raw_caption}".strip()

        dt = _parse_dt(p.get("publishedAt") or p.get("createdAt"))
        views = m.get("views")
        if views is None:
            views = m.get("reach") if m.get("reach") is not None else m.get("impressions")

        parsed.append({
            "id": str(p.get("postId") or p.get("id") or p.get("platformPostId") or ""),
            "platform": platform,
            "title": raw_title[:120],
            "caption": raw_caption[:180],
            "search_text": _norm(full_text),
            "views": _safe_int(views),
            "reach": _safe_int(m.get("reach")),
            "likes": _safe_int(m.get("likes")),
            "comments": _safe_int(m.get("comments")),
            "shares": _safe_int(m.get("shares")),
            "saves": _safe_int(m.get("saves")),
            "engagement_rate": round(_safe_float(m.get("engagementRate")), 2),
            "published_at": dt.strftime("%Y-%m-%d %H:%M") if dt else "",
            "weekday": WEEKDAYS_AZ[dt.weekday()] if dt else "",
            "hour": dt.hour if dt else None,
            "ts": dt.timestamp() if dt else 0.0,
            "url": str(p.get("platformPostUrl") or p.get("permalink") or p.get("url") or ""),
        })

    _POSTS_CACHE[cache_key] = (time.time(), parsed)
    return parsed


def _get_seller_all_posts(user_id: str, platform: str = "all", days: int = 0, force: bool = False) -> tuple[list[dict], list[str]]:
    """Satıcının qoşulmuş hesablarından postları yığır."""
    user = get_user_public(user_id) or {}
    want = [platform.lower()] if platform.lower() in PLATFORMS else list(PLATFORMS)
    connected = []
    posts = []
    for plat in want:
        acc_id = str(user.get(f"{plat}_id") or "").strip()
        if not acc_id:
            continue
        connected.append(plat)
        posts.extend(fetch_seller_posts(plat, acc_id, force=force))

    if days and days > 0:
        cutoff = (datetime.now(BAKU) - timedelta(days=days)).timestamp()
        posts = [p for p in posts if p["ts"] >= cutoff]

    return posts, connected


def _match_score(query_norm: str, post_norm: str) -> float:
    """Azərbaycan dilində şəkilçi/səhv yazılışa dözümlü dəqiq uyğunluq balı."""
    if not query_norm:
        return 1.0
    if not post_norm:
        return 0.0
    if query_norm in post_norm:
        return 1.0

    q_tokens = [t for t in query_norm.split() if len(t) >= 2]
    if not q_tokens:
        return 0.0
    p_tokens = post_norm.split()

    hits = 0.0
    for qt in q_tokens:
        if any(qt == pt or pt.startswith(qt) or qt.startswith(pt[:4]) for pt in p_tokens if len(pt) >= 3):
            hits += 1.0
        elif p_tokens:
            best = max(difflib.SequenceMatcher(None, qt, pt).ratio() for pt in p_tokens)
            if best >= 0.78:
                hits += best
    return hits / len(q_tokens)


def find_seller_posts(
    user_id: str,
    query: str = "",
    platform: str = "all",
    sort_by: str = "recent",
    days: int = 0,
    limit: int = 10,
    force: bool = False,
) -> dict:
    """Satıcının videolarını/postlarını dəqiq axtarır, sıralayır və yığcam siyahı qaytarır."""
    posts, connected = _get_seller_all_posts(user_id, platform=platform, days=days, force=force)
    if not connected:
        return {"error": "Qoşulmuş sosial hesab tapılmadı.", "items": []}

    limit = max(1, min(int(limit or 10), 20))
    q_norm = _norm(query)

    if q_norm:
        scored = []
        for p in posts:
            score = _match_score(q_norm, p["search_text"])
            if score >= 0.55:
                scored.append((score, p))
        scored.sort(key=lambda x: (round(x[0], 2), x[1]["views"], x[1]["ts"]), reverse=True)
        matched = [p for _, p in scored]
    else:
        matched = list(posts)

    sort_map = {
        "views": lambda x: x["views"],
        "reach": lambda x: x["reach"],
        "likes": lambda x: x["likes"],
        "comments": lambda x: x["comments"],
        "shares": lambda x: x["shares"],
        "engagement": lambda x: x["engagement_rate"],
        "recent": lambda x: x["ts"],
    }
    if not q_norm or sort_by != "recent":
        matched.sort(key=sort_map.get(sort_by, sort_map["recent"]), reverse=True)

    clean_items = [
        {k: v for k, v in p.items() if k not in ("search_text", "ts")}
        for p in matched[:limit]
    ]
    return {
        "connected_platforms": connected,
        "total_posts_checked": len(posts),
        "total_matched": len(matched),
        "returned": len(clean_items),
        "items": clean_items,
    }


def _compute_stats(posts: list[dict]) -> dict:
    """Bütün postlar üzrə dəqiq Python statistikası (AI rəqəm uydurmasın)."""
    if not posts:
        return {"total_posts": 0}

    by_platform: dict[str, list[dict]] = defaultdict(list)
    by_weekday: dict[str, list[int]] = defaultdict(list)
    by_hour: dict[int, list[int]] = defaultdict(list)

    for p in posts:
        by_platform[p["platform"]].append(p)
        if p["weekday"]:
            by_weekday[p["weekday"]].append(p["views"])
        if p["hour"] is not None:
            by_hour[p["hour"]].append(p["views"])

    platform_summary = {}
    for plat, items in by_platform.items():
        views_sum = sum(i["views"] for i in items)
        eng_vals = [i["engagement_rate"] for i in items if i["engagement_rate"] > 0]
        platform_summary[plat] = {
            "posts": len(items),
            "total_views": views_sum,
            "avg_views": round(views_sum / len(items)),
            "total_likes": sum(i["likes"] for i in items),
            "total_comments": sum(i["comments"] for i in items),
            "avg_engagement_rate": round(sum(eng_vals) / len(eng_vals), 2) if eng_vals else 0,
        }

    best_day = max(by_weekday.items(), key=lambda x: sum(x[1]) / len(x[1]), default=(None, []))[0]
    best_hour = max(by_hour.items(), key=lambda x: sum(x[1]) / len(x[1]), default=(None, []))[0]

    ranked = sorted(posts, key=lambda x: x["views"], reverse=True)
    trim = lambda p: {
        "platform": p["platform"],
        "title": p["title"] or p["caption"][:80],
        "views": p["views"],
        "likes": p["likes"],
        "comments": p["comments"],
        "engagement_rate": p["engagement_rate"],
        "published_at": p["published_at"],
        "url": p["url"],
    }

    total_views = sum(p["views"] for p in posts)
    eng_all = [p["engagement_rate"] for p in posts if p["engagement_rate"] > 0]

    return {
        "total_posts": len(posts),
        "total_views": total_views,
        "avg_views": round(total_views / len(posts)),
        "avg_engagement_rate": round(sum(eng_all) / len(eng_all), 2) if eng_all else 0,
        "best_weekday": best_day,
        "best_hour_baku": f"{best_hour:02d}:00" if best_hour is not None else None,
        "by_platform": platform_summary,
        "top_5": [trim(p) for p in ranked[:5]],
        "bottom_3": [trim(p) for p in ranked[-3:]] if len(ranked) >= 4 else [],
    }


def analyze_social_performance(
    user_id: str,
    question: str = "",
    platform: str = "all",
    days: int = 30,
) -> dict:
    """Satıcının sosial performansını Python-da hesablayır və AI analistlə Azərbaycanca şərh yazır."""
    posts, connected = _get_seller_all_posts(user_id, platform=platform, days=days)
    if not connected:
        return {"error": "Qoşulmuş sosial hesab tapılmadı."}
    if not posts:
        return {"error": f"Seçilmiş dövrdə ({days} gün) post/video tapılmadı.", "connected_platforms": connected}

    stats = _compute_stats(posts)
    prompt = (
        "Sən kiçik bizneslər üçün təcrübəli sosial media analistisən. "
        "Yalnız verilən JSON statistikasına əsaslan; rəqəm uydurma. "
        "Azərbaycan dilində qısa, konkret və praktiki cavab ver (markdown işarələri işlətmə): "
        "1) Ümumi vəziyyət; 2) Ən yaxşı işləyən kontentlər; 3) Zəif tərəf; 4) Növbəti 3 konkret addım."
    )
    user_msg = (
        f"Sual: {question or 'Ümumi analiz et'}\n"
        f"Statistika JSON:\n{json.dumps(stats, ensure_ascii=False)}"
    )

    for model in ai_model_chain():
        try:
            llm = build_llm(model_name=model, temperature=0.3, timeout=30, max_retries=0)
            res = llm.invoke([SystemMessage(content=prompt), HumanMessage(content=user_msg)])
            clean = re.sub(r"<think>.*?</think>", "", str(res.content), flags=re.S).strip()
            return {"stats": stats, "analysis": clean}
        except Exception as err:
            if not is_retryable_ai_error(err):
                break
            print(f"[Analyst] model keçidi ({model}):", type(err).__name__, err)

    return {"stats": stats, "analysis": ""}