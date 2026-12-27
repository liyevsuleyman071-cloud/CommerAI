"""Paylaşım növbəsi (Zernio). Həm platforma səhifəsi, həm çatdakı AI eyni funksiyaları işlədir."""
import io
import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from groq import RateLimitError
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from PIL import Image, ImageOps

import plans
from config import ZERNIO_API_KEY
from database import get_user

API = "https://api.zernio.com/v2"
BAKU = timezone(timedelta(hours=4))
PLATFORMS = ("instagram", "facebook", "tiktok", "youtube")
MAX_BYTES = 200 * 1024 * 1024
FILE_TYPES = {
    "image/jpeg": "image", "image/png": "image", "image/webp": "image",
    "video/mp4": "video", "video/quicktime": "video", "video/webm": "video",
}
TIKTOK_PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY")
TTL = 6 * 3600

# user_id -> yüklənmiş fayllar (server sönəndə silinir)
_files: dict[str, list[dict]] = {}
_cancels: dict[str, int] = {}


class PostError(Exception):
    """İstifadəçiyə göstərilə bilən xəta."""


def _friendly(reason: str) -> str:
    """Xidmətin cavabını istifadəçiyə göstərilən mətnə çevirir."""
    if "aspect ratio" in reason.lower():
        return "Şəklin və ya videonun ölçüsü uyğun deyil (çox enli və ya çox hündürdür). Faylı yenidən seçin."
    return "Paylaşım qəbul edilmədi: " + re.sub(r"(?i)zernio", "xidmət", reason)


def _fit_image(content_type: str, fileobj, size: int):
    """Çox enli/hündür şəkli kəsmədən ağ zolaqla uyğunlaşdırır (Instagram 0.5625–1.91 qəbul edir)."""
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
    except Exception as error:  # oxunmayan şəkil olduğu kimi gedir
        print("Şəkil uyğunlaşdırılmadı:", type(error).__name__)
        fileobj.seek(0)
        return content_type, fileobj, size
    size = output.tell()
    output.seek(0)
    return "image/jpeg", output, size


def _call(method: str, path: str, **kwargs) -> dict:
    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}", **kwargs.pop("headers", {})}
    try:
        response = httpx.request(method, API + path, headers=headers, timeout=30, **kwargs)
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
    _files[user_id] = [f for f in _files.get(user_id, []) if time.time() - f["at"] < TTL][-30:]
    return _files[user_id]


def upload_file(user_id: str, filename: str, content_type: str, fileobj, size: int) -> dict:
    """Faylı Zernio-ya yükləyir (presigned upload)."""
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

    try:
        httpx.put(upload["uploadUrl"], content=chunks(), timeout=600,
                  headers={"Content-Type": content_type, "Content-Length": str(size)}).raise_for_status()
    except httpx.HTTPError as error:
        raise PostError("Fayl yüklənmədi.") from error
    _call("POST", f"/media/uploads/{upload['id']}/complete",
          headers={"Idempotency-Key": str(uuid.uuid4())})

    item = {"file_id": uuid.uuid4().hex[:8], "name": filename, "type": FILE_TYPES[content_type],
            "url": upload["url"], "at": time.time()}
    user_files(user_id).append(item)
    return item


# ---------- Paylaşım ----------
def _parse_time(text: str) -> datetime:
    """Bakı vaxtı: 'YYYY-MM-DD HH:MM' və ya 'YYYY-MM-DDTHH:MM'."""
    try:
        when = datetime.strptime(text.strip().replace("T", " ")[:16], "%Y-%m-%d %H:%M")
    except ValueError as error:
        raise PostError("Vaxtı seçin.") from error
    when = when.replace(tzinfo=BAKU)
    # Keçmiş vaxt verilsə Zernio dərhal paylaşır, ona görə rədd edirik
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
    """Platformaya görə yoxlama və əlavə parametrlər."""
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
    by_id = {f["file_id"]: f for f in user_files(user_id)}
    if not file_ids or any(i not in by_id for i in file_ids):
        raise PostError("Fayl tapılmadı, yenidən yükləyin.")
    files = [by_id[i] for i in file_ids]
    when = _parse_time(publish_at)
    caption = (caption or "")[:2200]
    options = build_options(platform, files, caption, opts or {})
    target = {"platform": platform, "accountId": _account_id(user_id, platform)}
    if options:
        target["platformOptions"] = options
    body = {"content": caption, "platforms": [target], "scheduledFor": _utc(when),
            "mediaItems": [{"type": f["type"], "url": f["url"]} for f in files]}
    # Eyni sorğu 10 dəqiqə içində təkrarlansa ikinci post yaranmır
    seed = f"{user_id}|{_cancels.get(user_id, 0)}|{int(time.time()) // 600}|{json.dumps(body, sort_keys=True)}"
    if not plans.has_feature(user_id, "posting"):
        raise PostError("Sizin paketdə planlı paylaşım bağlıdır.")
    if not plans.try_use(user_id, "posts_monthly"):
        raise PostError("Bu ayın paylaşım limiti dolub.")
    try:
        return _call("POST", "/posts", json=body,
                     headers={"Idempotency-Key": str(uuid.uuid5(uuid.NAMESPACE_URL, seed))})
    except PostError:
        plans.give_back(user_id, "posts_monthly")
        raise


def _profile_id(user_id: str) -> str | None:
    data = _call("GET", "/profiles", params={"externalId": f"commerai-{user_id}"}).get("data") or []
    return data[0]["id"] if data else None


def list_posts(user_id: str, platform: str) -> list[dict]:
    """Bu satıcının, bu platformadakı növbəsi və son paylaşımları."""
    account = _account_id(user_id, platform)
    profile = _profile_id(user_id)
    if not profile:
        return []
    found: dict[str, dict] = {}
    # Növbədəkilər köhnə paylaşımların arasında itməsin deyə ayrıca da istəyirik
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
    # Əvvəl növbədəkilər (yaxın vaxt birinci), sonra keçmiş
    queued = sorted((p for p in result if p["status"] == "scheduled"), key=lambda p: p["time"])
    past = sorted((p for p in result if p["status"] != "scheduled"), key=lambda p: p["time"], reverse=True)
    return queued + past[:10]


def _own_scheduled(user_id: str, platform: str, post_id: str):
    if not any(p["id"] == post_id and p["status"] == "scheduled" for p in list_posts(user_id, platform)):
        raise PostError("Bu paylaşım növbədə tapılmadı.")


def cancel_post(user_id: str, platform: str, post_id: str):
    _own_scheduled(user_id, platform, post_id)
    _call("DELETE", f"/posts/{post_id}")
    _cancels[user_id] = _cancels.get(user_id, 0) + 1


def reschedule_post(user_id: str, platform: str, post_id: str, publish_at: str):
    when = _parse_time(publish_at)
    _own_scheduled(user_id, platform, post_id)
    _call("PATCH", f"/posts/{post_id}", json={"scheduledFor": _utc(when)},
          headers={"Idempotency-Key": str(uuid.uuid4())})


def ai_caption(platform: str, hint: str) -> str:
    prompt = (f"Sən kiçik mağaza üçün {platform} paylaşım mətni yazırsan. Azərbaycan dilində, qısa, "
              "canlı 2-4 cümlə və 3-5 heşteq yaz. Verilməyən qiymət, endirim və xüsusiyyət uydurma. "
              "Yalnız mətni qaytar.")
    messages = [SystemMessage(content=prompt), HumanMessage(content=hint[:1000])]
    models = [os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b"), os.getenv("GROQ_FALLBACK_MODEL")]
    for model in dict.fromkeys(m for m in models if m):
        try:
            llm = ChatGroq(model=model, temperature=0.7, timeout=30, max_retries=1)
            reply = llm.invoke(messages)
        except RateLimitError:
            print("AI limiti dolub:", model)
            continue
        return re.sub(r"<think>.*?</think>", "", str(reply.content), flags=re.S).strip()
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
        """Yüklənmiş şəkil/videonu BİR platformada vaxta qoyur. platform: instagram, facebook,
        tiktok, youtube. publish_at: Bakı vaxtı 'YYYY-MM-DD HH:MM'. tiktok_confirmed yalnız satıcı
        TikTok-da hamıya açıq paylaşımı açıq təsdiqləyibsə True."""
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
        """Növbədəki paylaşımı ləğv edir. post_id list_scheduled_posts-dan götürülür."""
        def run():
            cancel_post(user_id, platform.lower(), post_id)
            return {"ok": True}
        return safe(run)

    return [schedule_post, list_scheduled_posts, cancel_scheduled_post]