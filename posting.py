"""Paylaşım növbəsi (Zernio). Həm platforma səhifəsi, həm çatdakı AI eyni funksiyaları işlədir."""
import io
import json
import os
import re
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from PIL import Image, ImageOps

import plans
from config import ZERNIO_API_KEY, ZERNIO_API_V2, ai_model_chain, build_llm, extract_ai_text, get_http_client, is_retryable_ai_error
from database import get_user

API = ZERNIO_API_V2
BAKU = timezone(timedelta(hours=4))
PLATFORMS = ("instagram", "facebook", "tiktok", "youtube")
MAX_BYTES = 200 * 1024 * 1024
FILE_TYPES = {
    "image/jpeg": "image", "image/png": "image", "image/webp": "image",
    "video/mp4": "video", "video/quicktime": "video", "video/webm": "video",
}
TIKTOK_PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY")
TTL = 6 * 3600

_files: dict[str, list[dict]] = {}
_cancels: dict[str, int] = {}
_profile_cache: dict[str, tuple[float, str]] = {}
_PROFILE_TTL = 600.0
_files_lock = threading.Lock()
_MAX_USERS_MEM = 2000


class PostError(Exception):
    """İstifadəçiyə göstərilə bilən xəta."""


def _friendly(reason: str) -> str:
    if "aspect ratio" in reason.lower():
        return "Şəklin və ya videonun ölçüsü uyğun deyil (çox enli və ya çox hündürdür). Faylı yenidən seçin."
    return "Paylaşım qəbul edilmədi: " + re.sub(r"(?i)zernio", "xidmət", reason)


def _fit_image(content_type: str, fileobj, size: int):
    if FILE_TYPES[content_type] != "image":
        return content_type, fileobj, size
    try:
        image = ImageOps.exif_transpose(Image.open(fileobj))
        width, height = image.size
        ratio = width / height
        if 0.5625 <= ratio <= 1.91:
            fileobj.seek(0)
            return content_type, fileobj, size
        if ratio > 1.91:
            box = (width, round(width / 1.9))
        else:
            box = (round(height * 0.57), height)
        canvas = Image.new("RGB", box, "white")
        picture = image.convert("RGBA")
        canvas.paste(picture, ((box[0] - width) // 2, (box[1] - height) // 2), picture)
        canvas.thumbnail((1920, 1920))
        output = io.BytesIO()
        canvas.save(output, "JPEG", quality=92)
    except Exception as error:
        print("Şəkil uyğunlaşdırılmadı:", type(error).__name__)
        fileobj.seek(0)
        return content_type, fileobj, size
    size = output.tell()
    output.seek(0)
    return "image/jpeg", output, size


def _call(method: str, path: str, **kwargs) -> dict:
    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}", **kwargs.pop("headers", {})}
    try:
        response = get_http_client().request(method, API + path, headers=headers, timeout=30, **kwargs)
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        print("Zernio paylaşım xətası:", error.response.status_code, error.response.text[:300])
        try:
            reason = str(error.response.json()["error"]["message"])[:300]
        except Exception:
            reason = f"kod {error.response.status_code}"
        raise PostError(_friendly(reason)) from error
    except httpx.HTTPError as error:
        raise PostError("Paylaşım xidməti ilə əlaqə alınmadı.") from error
    return response.json() if response.content else {}


# ---------- Fayllar ----------
def user_files(user_id: str) -> list[dict]:
    now = time.time()
    with _files_lock:
        items = [f for f in _files.get(user_id, []) if now - f["at"] < TTL][-30:]
        if items:
            _files[user_id] = items
        else:
            _files.pop(user_id, None)
        if len(_files) > _MAX_USERS_MEM:
            for k in list(_files.keys())[: len(_files) - _MAX_USERS_MEM]:
                _files.pop(k, None)
        return list(items)


def upload_file(user_id: str, filename: str, content_type: str, fileobj, size: int) -> dict:
    original_type = content_type
    content_type, fileobj, size = _fit_image(content_type, fileobj, size)
    if content_type != original_type:
        filename = os.path.splitext(filename)[0] + ".jpg"
    upload = _call("POST", "/media/uploads",
                   json={"filename": filename, "contentType": content_type, "size": size},
                   headers={"Idempotency-Key": str(uuid.uuid4())})

    def chunks():
        while part := fileobj.read(1024 * 1024):
            yield part

    upload_url = str(upload.get("uploadUrl") or "")
    if not upload_url.startswith("https://"):
        raise PostError("Yükləmə ünvanı etibarsızdır.")
    try:
        httpx.put(upload_url, content=chunks(), timeout=600,
                  headers={"Content-Type": content_type, "Content-Length": str(size)}).raise_for_status()
    except httpx.HTTPError as error:
        raise PostError("Fayl yüklənmədi.") from error
    upload_id = urllib.parse.quote(str(upload["id"]), safe="")
    _call("POST", f"/media/uploads/{upload_id}/complete",
          headers={"Idempotency-Key": str(uuid.uuid4())})

    item = {"file_id": uuid.uuid4().hex[:12], "name": filename, "type": FILE_TYPES[content_type],
            "url": upload["url"], "at": time.time()}
    with _files_lock:
        lst = [f for f in _files.get(user_id, []) if time.time() - f["at"] < TTL][-29:]
        lst.append(item)
        _files[user_id] = lst
    return item


# ---------- Paylaşım ----------
def _parse_time(text: str) -> datetime:
    try:
        when = datetime.strptime(text.strip().replace("T", " ")[:16], "%Y-%m-%d %H:%M")
    except ValueError as error:
        raise PostError("Vaxtı seçin.") from error
    when = when.replace(tzinfo=BAKU)
    if when < datetime.now(BAKU) + timedelta(minutes=5):
        raise PostError("Vaxt ən azı 5 dəqiqə sonra olmalıdır.")
    return when


def _utc(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _account_id(user_id: str, platform: str) -> str:
    if platform not in PLATFORMS:
        raise PostError("Platforma tanınmadı.")
    account = (get_user(user_id) or {}).get(f"{platform}_id")
    if not account:
        raise PostError("Bu hesab qoşulmayıb.")
    return str(account)


def build_options(platform: str, files: list[dict], caption: str, opts: dict) -> dict:
    kinds = {f["type"] for f in files}
    story = bool(opts.get("story")) and platform in ("instagram", "facebook")
    if story and len(files) > 1:
        raise PostError("Story-də hər fayl ayrı paylaşılır.")
    if len(files) > 1:
        if platform == "youtube":
            raise PostError("YouTube-da bir paylaşıma bir video qoyulur.")
        if platform == "instagram" and len(files) > 10:
            raise PostError("Bir paylaşımda ən çox 10 fayl ola bilər.")
        if platform in ("facebook", "tiktok") and kinds != {"image"}:
            raise PostError("Bir paylaşımda birlikdə yalnız şəkillər ola bilər.")
    if platform == "youtube":
        if kinds != {"video"}:
            raise PostError("YouTube yalnız video qəbul edir.")
        title = (opts.get("title") or "").strip() or (caption.strip().splitlines() or [""])[0]
        if not title:
            raise PostError("Videonun başlığını yazın.")
        visibility = opts.get("visibility") or "public"
        if visibility not in ("public", "unlisted", "private"):
            raise PostError("Görünüş seçimi yanlışdır.")
        return {"title": title[:100], "visibility": visibility}
    if platform == "tiktok":
        if not opts.get("consent"):
            raise PostError("TikTok üçün təsdiq qutusunu işarələyin.")
        privacy = opts.get("privacy") or "PUBLIC_TO_EVERYONE"
        if privacy not in TIKTOK_PRIVACY:
            raise PostError("Məxfilik seçimi yanlışdır.")
        return {"privacyLevel": privacy, "allowComment": bool(opts.get("comment", True)),
                "allowDuet": bool(opts.get("duet")), "allowStitch": bool(opts.get("stitch")),
                "contentPreviewConfirmed": True, "expressConsentGiven": True}
    return {"contentType": "story"} if story else {}


def create_post(user_id: str, platform: str, file_ids: list[str], caption: str,
                publish_at: str, opts: dict | None = None) -> dict:
    if not plans.has_feature(user_id, "posting"):
        raise PostError("Sizin paketdə planlı paylaşım bağlıdır.")
    by_id = {f["file_id"]: f for f in user_files(user_id)}
    if not file_ids or any(i not in by_id for i in file_ids):
        raise PostError("Fayl tapılmadı, yenidən yükləyin.")
    files = [by_id[i] for i in file_ids]
    when = _parse_time(publish_at)
    opts_dict = opts or {}
    caption = (caption or "")[:2200]
    if platform == "youtube" and opts_dict.get("video_format") == "shorts":
        if "#short" not in caption.lower():
            suffix = "\n#Shorts" if caption.strip() else "#Shorts"
            caption = (caption.rstrip() + suffix)[:2200]
    options = build_options(platform, files, caption, opts_dict)
    target = {"platform": platform, "accountId": _account_id(user_id, platform)}
    if options:
        target["platformOptions"] = options
    body = {"content": caption, "platforms": [target], "scheduledFor": _utc(when),
            "mediaItems": [{"type": f["type"], "url": f["url"]} for f in files]}
    with _files_lock:
        cancel_count = _cancels.get(user_id, 0)
    seed = f"{user_id}|{cancel_count}|{int(time.time()) // 600}|{json.dumps(body, sort_keys=True)}"
    if not plans.try_use(user_id, "posts_monthly"):
        raise PostError("Bu ayın paylaşım limiti dolub.")
    try:
        return _call("POST", "/posts", json=body,
                     headers={"Idempotency-Key": str(uuid.uuid5(uuid.NAMESPACE_URL, seed))})
    except PostError:
        plans.give_back(user_id, "posts_monthly")
        raise


def _profile_id(user_id: str) -> str | None:
    now = time.time()
    with _files_lock:
        cached = _profile_cache.get(user_id)
        if cached and (now - cached[0]) < _PROFILE_TTL:
            return cached[1]
    data = _call("GET", "/profiles", params={"externalId": f"commerai-{user_id}"}).get("data") or []
    pid = data[0]["id"] if data else None
    if pid:
        with _files_lock:
            _profile_cache[user_id] = (now, pid)
            if len(_profile_cache) > _MAX_USERS_MEM:
                for k in list(_profile_cache.keys())[: len(_profile_cache) - _MAX_USERS_MEM]:
                    _profile_cache.pop(k, None)
    return pid


def list_posts(user_id: str, platform: str) -> list[dict]:
    account = _account_id(user_id, platform)
    profile = _profile_id(user_id)
    if not profile:
        return []
    found: dict[str, dict] = {}
    for params in ({"status": "scheduled", "limit": 100}, {"limit": 30}):
        for post in _call("GET", "/posts", params={"profileId": profile, **params}).get("data") or []:
            found[post["id"]] = post

    result = []
    for post in found.values():
        targets = post.get("platforms") or []
        mine = next((t for t in targets if t.get("platform") == platform), None)
        if not mine or post.get("status") == "draft":
            continue
        other = mine.get("accountId")
        if isinstance(other, dict):
            other = other.get("id") or other.get("_id")
        if other and str(other) != account:
            continue
        try:
            when = datetime.fromisoformat((post.get("scheduledFor") or post.get("createdAt") or "")
                                          .replace("Z", "+00:00")).astimezone(BAKU)
        except ValueError:
            when = None
        media = post.get("mediaItems") or []
        result.append({
            "id": post["id"], "status": post.get("status") or "",
            "time": when.strftime("%Y-%m-%dT%H:%M") if when else "",
            "caption": (post.get("content") or "")[:100], "files": len(media),
            "others": [t.get("platform") for t in targets if t.get("platform") != platform],
        })
    queued = sorted((p for p in result if p["status"] == "scheduled"), key=lambda p: p["time"])
    past = sorted((p for p in result if p["status"] != "scheduled"), key=lambda p: p["time"], reverse=True)
    return queued + past[:10]


def _own_scheduled(user_id: str, platform: str, post_id: str):
    if not any(p["id"] == post_id and p["status"] == "scheduled" for p in list_posts(user_id, platform)):
        raise PostError("Bu paylaşım növbədə tapılmadı.")


def cancel_post(user_id: str, platform: str, post_id: str):
    _own_scheduled(user_id, platform, post_id)
    _call("DELETE", f"/posts/{urllib.parse.quote(str(post_id), safe='')}")
    with _files_lock:
        _cancels[user_id] = _cancels.get(user_id, 0) + 1
        if len(_cancels) > _MAX_USERS_MEM:
            for k in list(_cancels.keys())[: len(_cancels) - _MAX_USERS_MEM]:
                _cancels.pop(k, None)


def reschedule_post(user_id: str, platform: str, post_id: str, publish_at: str):
    when = _parse_time(publish_at)
    _own_scheduled(user_id, platform, post_id)
    _call("PATCH", f"/posts/{urllib.parse.quote(str(post_id), safe='')}", json={"scheduledFor": _utc(when)},
          headers={"Idempotency-Key": str(uuid.uuid4())})


def ai_caption(platform: str, hint: str) -> str:
    prompt = (f"Sən kiçik mağaza üçün {platform} paylaşım mətni yazırsan. Azərbaycan dilində, qısa, "
              "canlı 2-4 cümlə və 3-5 heşteq yaz. Verilməyən qiymət, endirim və xüsusiyyət uydurma. "
              "Yalnız mətni qaytar.")
    messages = [SystemMessage(content=prompt), HumanMessage(content=hint[:1000])]
    for model in ai_model_chain():
        try:
            llm = build_llm(model_name=model, temperature=0.7, timeout=30, max_retries=1)
            reply = llm.invoke(messages)
            return re.sub(r"<think>.*?</think>", "", extract_ai_text(reply.content), flags=re.S).strip()
        except Exception as err:
            if not is_retryable_ai_error(err):
                raise
            print("AI limiti dolub / keçid:", model, type(err).__name__)
    raise PostError("AI hazırda məşğuldur (limit dolub). Bir az sonra yenidən yoxlayın və ya mətni özünüz yazın.")


# ---------- Çatdakı AI üçün ----------
def context_for_agent(user_id: str) -> str:
    now = datetime.now(BAKU).strftime("%Y-%m-%d %H:%M")
    files = ", ".join(f"{f['file_id']} ({f['type']}: {f['name']})" for f in user_files(user_id)[-10:])
    return f"\n\n[Sistem məlumatı. Bakı vaxtı: {now}. Yüklənmiş fayllar: {files or 'yoxdur'}]"


def make_post_tools(user_id: str):
    def dump(data) -> str:
        return json.dumps(data, ensure_ascii=False)

    def safe(action):
        try:
            return dump(action())
        except PostError as error:
            return dump({"error": str(error)})
        except Exception as error:
            print("Paylaşım aləti xətası:", type(error).__name__)
            return dump({"error": "Əməliyyat alınmadı."})

    @tool
    def schedule_post(platform: str, file_ids: list[str], caption: str, publish_at: str,
                      as_story: bool = False, tiktok_confirmed: bool = False) -> str:
        """Yüklənmiş şəkil/videonu BİR platformada vaxta qoyur."""
        def run():
            post = create_post(user_id, platform.lower(), file_ids, caption, publish_at,
                               {"story": as_story, "consent": tiktok_confirmed})
            return {"ok": True, "post_id": post.get("id"), "time_baku": publish_at}
        return safe(run)

    @tool
    def list_scheduled_posts(platform: str) -> str:
        """Bir platformanın paylaşım növbəsi və son paylaşımları."""
        return safe(lambda: {"items": list_posts(user_id, platform.lower())})

    @tool
    def cancel_scheduled_post(platform: str, post_id: str) -> str:
        """Növbədəki paylaşımı ləğv edir."""
        def run():
            cancel_post(user_id, platform.lower(), post_id)
            return {"ok": True}
        return safe(run)

    return [schedule_post, list_scheduled_posts, cancel_scheduled_post]