"""Satıcının sosial şəbəkə post/videolarını dəqiq seçən və analiz edən modul (Zernio API v2)."""
import difflib
import json
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import math

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from config import ZERNIO_API_KEY, ZERNIO_API_V2, ai_model_chain, build_llm, extract_ai_text, get_http_client, is_retryable_ai_error
from database import get_user_public

PLATFORMS = ("instagram", "facebook", "tiktok", "youtube")
BAKU = timezone(timedelta(hours=4))
WEEKDAYS_AZ = ("Bazar ertəsi", "Çərşənbə axşamı", "Çərşənbə", "Cümə axşamı", "Cümə", "Şənbə", "Bazar")

_POSTS_CACHE: dict[str, tuple[float, list[dict]]] = {}
_POSTS_LOCK = threading.Lock()
_CACHE_TTL = 300  # 5 dəqiqə
_CACHE_MAX = 2000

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
        f = float(val or 0)
        return f if math.isfinite(f) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _safe_url(val: str | None) -> str:
    url = str(val or "").strip()
    if url.startswith(("https://", "http://")):
        return url
    return ""


def _fmt_duration(seconds: float) -> str:
    sec = int(round(_safe_float(seconds)))
    if sec <= 0:
        return ""
    if sec < 60:
        return f"{sec} san"
    mins, rem = divmod(sec, 60)
    if rem == 0:
        return f"{mins} dəq"
    return f"{mins} dəq {rem} san"


def _media_label(media_type: str) -> str:
    mt = (media_type or "").lower().strip()
    if mt in ("video", "reel", "reels", "short", "shorts"):
        return "Video"
    if mt in ("image", "photo"):
        return "Şəkil"
    if mt in ("carousel", "album"):
        return "Albom"
    return ""


def _extract_thumbnail(post: dict, row: dict) -> str:
    thumb = _safe_url(post.get("thumbnailUrl") or row.get("thumbnailUrl"))
    if thumb:
        return thumb
    items = post.get("mediaItems") or row.get("mediaItems") or []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            cand = _safe_url(item.get("thumbnail") or item.get("thumbnailUrl") or item.get("url"))
            if cand:
                return cand
    return ""


def clear_posts_cache(platform: str | None = None, account_id: str | None = None) -> None:
    with _POSTS_LOCK:
        if platform and account_id:
            _POSTS_CACHE.pop(f"{platform}:{account_id}", None)
        elif platform:
            for key in [k for k in _POSTS_CACHE if k.startswith(f"{platform}:")]:
                _POSTS_CACHE.pop(key, None)
        else:
            _POSTS_CACHE.clear()


def fetch_seller_posts_result(
    platform: str,
    account_id: str,
    force: bool = False,
) -> tuple[list[dict], str | None]:
    """Satıcının hesabındakı post/videoları Zernio API v2-dən çəkir və (siyahı, xəta) qaytarır."""
    platform = (platform or "").lower().strip()
    account_id = str(account_id or "").strip()
    if platform not in PLATFORMS or not account_id:
        return [], "Sosial hesab məlumatı tapılmadı."
    if not ZERNIO_API_KEY:
        return [], "Sosial hesab bağlantısı hələ qurulmayıb."

    cache_key = f"{platform}:{account_id}"
    if not force:
        with _POSTS_LOCK:
            cached = _POSTS_CACHE.get(cache_key)
            if cached and (time.time() - cached[0]) < _CACHE_TTL:
                return cached[1], None

    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}"}
    rows = []
    try:
        r = get_http_client().get(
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
            return [], "Məlumatları indi gətirmək mümkün olmadı. Bir az sonra yenidən yoxlayın."
    except Exception as e:
        print(f"[Analyst] {platform} posts xətası:", type(e).__name__, e)
        return [], "Sosial şəbəkəyə qoşulmaq mümkün olmadı. Bir az sonra yenidən yoxlayın."

    parsed: list[dict] = []
    for p in rows:
        if not isinstance(p, dict):
            continue
        row_acc = p.get("accountId")
        if isinstance(row_acc, dict):
            row_acc = row_acc.get("id") or row_acc.get("_id")
        if row_acc and str(row_acc) != account_id:
            continue

        m = p.get("metrics") or p.get("analytics") or p
        post = p.get("post") or {}
        if not isinstance(m, dict):
            m = {}
        if not isinstance(post, dict):
            post = {}

        raw_title = str(post.get("title") or p.get("title") or "").strip()
        raw_caption = str(
            post.get("content") or p.get("content") or p.get("caption") or p.get("description") or ""
        ).strip()
        full_text = f"{raw_title} {raw_caption}".strip()

        dt = _parse_dt(
            p.get("publishedAt") or post.get("publishedAt") or p.get("createdAt") or post.get("createdAt")
        )
        sync_dt = _parse_dt(p.get("lastSyncedAt"))

        views = m.get("views")
        if views is None:
            views = m.get("reach") if m.get("reach") is not None else m.get("impressions")

        media_type = str(post.get("mediaType") or p.get("mediaType") or "").lower().strip()
        raw_avg_watch = _safe_float(m.get("averageWatchTime"))
        if platform == "instagram" and raw_avg_watch > 120:
            raw_avg_watch = raw_avg_watch / 1000.0
        avg_watch = round(raw_avg_watch, 1)
        raw_total_watch = _safe_float(m.get("totalWatchTime"))
        if platform == "instagram" and raw_total_watch > 10000:
            raw_total_watch = raw_total_watch / 1000.0
        total_watch = raw_total_watch
        comp_raw = m.get("completionRate")
        completion_rate = round(_safe_float(comp_raw), 1) if comp_raw is not None else None

        parsed.append({
            "id": str(p.get("postId") or p.get("id") or p.get("platformPostId") or ""),
            "platform": platform,
            "media_type": media_type,
            "media_label": _media_label(media_type),
            "thumbnail_url": _extract_thumbnail(post, p),
            "title": raw_title[:120],
            "caption": raw_caption[:180],
            "search_text": _norm(full_text),
            "views": _safe_int(views),
            "reach": _safe_int(m.get("reach")),
            "impressions": _safe_int(m.get("impressions")),
            "likes": _safe_int(m.get("likes")),
            "comments": _safe_int(m.get("comments")),
            "shares": _safe_int(m.get("shares")),
            "saves": _safe_int(m.get("saves")),
            "follows": _safe_int(m.get("follows")),
            "profile_views": _safe_int(m.get("profileViews")),
            "reposts": _safe_int(m.get("reposts")),
            "replays": _safe_int(m.get("replays")),
            "engagement": _safe_int(m.get("engagement")),
            "engagement_rate": round(_safe_float(m.get("engagementRate")), 2),
            "avg_watch_time": avg_watch,
            "avg_watch_label": _fmt_duration(avg_watch),
            "total_watch_time": round(total_watch, 1),
            "total_watch_label": _fmt_duration(total_watch),
            "skip_rate": round(_safe_float(m.get("skipRate")), 1),
            "completion_rate": completion_rate,
            "sync_status": str(p.get("syncStatus") or ""),
            "last_synced_at": sync_dt.strftime("%Y-%m-%d %H:%M") if sync_dt else "",
            "last_synced_hm": sync_dt.strftime("%H:%M") if sync_dt else "",
            "published_at": dt.strftime("%Y-%m-%d %H:%M") if dt else "",
            "weekday": WEEKDAYS_AZ[dt.weekday()] if dt else "",
            "hour": dt.hour if dt else None,
            "ts": dt.timestamp() if dt else 0.0,
            "url": _safe_url(p.get("platformPostUrl") or p.get("permalink") or p.get("url")),
        })

    parsed.sort(key=lambda x: x["ts"], reverse=True)

    with _POSTS_LOCK:
        _POSTS_CACHE[cache_key] = (time.time(), parsed)
        if len(_POSTS_CACHE) > _CACHE_MAX:
            for k in list(_POSTS_CACHE.keys())[: len(_POSTS_CACHE) - _CACHE_MAX]:
                _POSTS_CACHE.pop(k, None)

    return parsed, None


def fetch_seller_posts(platform: str, account_id: str, force: bool = False) -> list[dict]:
    """Yalnız verilmiş satıcının hesabındakı post/videoları Zernio API v2-dən çəkir."""
    posts, _ = fetch_seller_posts_result(platform, account_id, force=force)
    return posts


def _get_seller_all_posts(
    user_id: str,
    platform: str = "all",
    days: int = 0,
    force: bool = False,
) -> tuple[list[dict], list[str], str | None]:
    """Satıcının qoşulmuş hesablarından postları paralel yığır."""
    user = get_user_public(user_id) or {}
    want = [platform.lower()] if platform.lower() in PLATFORMS else list(PLATFORMS)
    targets: list[tuple[str, str]] = []
    for plat in want:
        acc_id = str(user.get(f"{plat}_id") or "").strip()
        if acc_id:
            targets.append((plat, acc_id))

    connected = [plat for plat, _ in targets]
    posts: list[dict] = []
    first_error: str | None = None

    if len(targets) == 1:
        plat, acc_id = targets[0]
        items, err = fetch_seller_posts_result(plat, acc_id, force=force)
        first_error = err
        posts.extend(items)
    elif targets:
        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            futs = [pool.submit(fetch_seller_posts_result, plat, acc_id, force) for plat, acc_id in targets]
            for fut in futs:
                items, err = fut.result()
                if err and not first_error:
                    first_error = err
                posts.extend(items)

    if days and days > 0:
        cutoff = (datetime.now(BAKU) - timedelta(days=days)).timestamp()
        posts = [p for p in posts if p["ts"] >= cutoff]

    return posts, connected, first_error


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
    posts, connected, err = _get_seller_all_posts(user_id, platform=platform, days=days, force=force)
    if not connected:
        return {"error": "Qoşulmuş sosial hesab tapılmadı.", "items": []}
    if err and not posts:
        return {"error": err, "connected_platforms": connected, "items": []}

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
        {k: v for k, v in p.items() if k not in ("search_text", "ts", "thumbnail_url", "avg_watch_label", "total_watch_label", "last_synced_hm")}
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
        watch_vals = [i["avg_watch_time"] for i in items if i["avg_watch_time"] > 0]
        platform_summary[plat] = {
            "posts": len(items),
            "total_views": views_sum,
            "avg_views": round(views_sum / len(items)),
            "total_likes": sum(i["likes"] for i in items),
            "total_comments": sum(i["comments"] for i in items),
            "total_shares": sum(i["shares"] for i in items),
            "total_saves": sum(i["saves"] for i in items),
            "total_follows": sum(i["follows"] for i in items),
            "total_profile_views": sum(i["profile_views"] for i in items),
            "avg_watch_time_sec": round(sum(watch_vals) / len(watch_vals), 1) if watch_vals else 0,
            "avg_engagement_rate": round(sum(eng_vals) / len(eng_vals), 2) if eng_vals else 0,
        }

    best_day = max(by_weekday.items(), key=lambda x: sum(x[1]) / len(x[1]), default=(None, []))[0]
    best_hour = max(by_hour.items(), key=lambda x: sum(x[1]) / len(x[1]), default=(None, []))[0]

    ranked = sorted(posts, key=lambda x: (x["views"], x["likes"] + x["comments"] + x["shares"]), reverse=True)
    trim = lambda p: {
        "platform": p["platform"],
        "media_type": p["media_type"],
        "title": p["title"] or p["caption"][:80],
        "views": p["views"],
        "likes": p["likes"],
        "comments": p["comments"],
        "shares": p["shares"],
        "saves": p["saves"],
        "follows": p["follows"],
        "profile_views": p["profile_views"],
        "avg_watch_time_sec": p["avg_watch_time"],
        "engagement_rate": p["engagement_rate"],
        "published_at": p["published_at"],
        "url": p["url"],
    }

    total_views = sum(p["views"] for p in posts)
    eng_all = [p["engagement_rate"] for p in posts if p["engagement_rate"] > 0]
    watch_all = [p["avg_watch_time"] for p in posts if p["avg_watch_time"] > 0]

    return {
        "total_posts": len(posts),
        "total_views": total_views,
        "avg_views": round(total_views / len(posts)),
        "total_likes": sum(p["likes"] for p in posts),
        "total_comments": sum(p["comments"] for p in posts),
        "total_shares": sum(p["shares"] for p in posts),
        "total_saves": sum(p["saves"] for p in posts),
        "total_follows": sum(p["follows"] for p in posts),
        "total_profile_views": sum(p["profile_views"] for p in posts),
        "avg_watch_time_sec": round(sum(watch_all) / len(watch_all), 1) if watch_all else 0,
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
    posts, connected, err = _get_seller_all_posts(user_id, platform=platform, days=days)
    if not connected:
        return {"error": "Qoşulmuş sosial hesab tapılmadı."}
    if err and not posts:
        return {"error": err, "connected_platforms": connected}
    if not posts:
        msg = (
            f"Seçilmiş dövrdə ({days} gün) paylaşım və ya video tapılmadı."
            if days and days > 0
            else "Hələ paylaşım və ya video tapılmadı."
        )
        return {"error": msg, "connected_platforms": connected}

    stats = _compute_stats(posts)
    prompt = (
        "Sən kiçik bizneslər üçün təcrübəli sosial media analistisən. "
        "Yalnız verilən JSON statistikasına əsaslan; rəqəm uydurma. "
        "Sadə, aydın Azərbaycan dilində qısa və praktiki cavab ver (markdown işarələri və ingilis terminləri işlətmə): "
        "1) Ümumi vəziyyət; 2) Ən yaxşı işləyən paylaşımlar; 3) Zəif tərəf; 4) Növbəti 3 konkret addım."
    )
    user_msg = (
        f"Sual: {question or 'Ümumi analiz et'}\n"
        f"Statistika JSON:\n{json.dumps(stats, ensure_ascii=False)}"
    )

    for model in ai_model_chain():
        try:
            llm = build_llm(model_name=model, temperature=0.3, timeout=30, max_retries=0)
            res = llm.invoke([SystemMessage(content=prompt), HumanMessage(content=user_msg)])
            clean = re.sub(r"<think>.*?</think>", "", extract_ai_text(res.content), flags=re.S).strip()
            return {"stats": stats, "analysis": clean}
        except Exception as err_ai:
            if not is_retryable_ai_error(err_ai):
                break
            print(f"[Analyst] model keçidi ({model}):", type(err_ai).__name__, err_ai)

    return {"stats": stats, "analysis": ""}