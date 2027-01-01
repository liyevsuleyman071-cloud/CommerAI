"""Təhlükəsizlik funksiyaları: şifrə, sessiya cookie-si, cəhd limiti."""
import hashlib
import hmac
import os
import re
import threading
import time

import bcrypt
from fastapi import Request

from config import ADMIN_IDS, COOKIE_SECURE, SECRET_KEY

COOKIE_NAME = "gelivy_user"
SESSION_SECONDS = 86400 * 90  # 3 ay
_MAX_CACHE_KEYS = 10000
_BLOCK_CACHE_TTL = 30


# ---------- Şifrə ----------
def hash_password(password: str) -> str:
    """Şifrəni geri qaytarılması mümkün olmayan hash-ə çevirir."""
    data = password.encode("utf-8")
    if len(data) > 72:  # bcrypt 72 baytdan uzun şifrəni qəbul etmir
        raise ValueError("Şifrə 72 baytdan uzun ola bilməz.")
    return bcrypt.hashpw(data, bcrypt.gensalt()).decode("utf-8")


# İstifadəçi tapılmayanda da eyni qədər vaxt sərf etmək üçün saxta hash
_DUMMY_HASH = hash_password("saxta-sifre")


def verify_password(password: str, password_hash: str | None) -> bool:
    """
    Şifrəni yoxlayır. bcrypt hər dəfə fərqli hash yaratdığı üçün
    iki hash-i == ilə müqayisə etmək olmaz, checkpw istifadə olunmalıdır.
    """
    data = password.encode("utf-8")
    if len(data) > 72:
        return False
    try:
        matches = bcrypt.checkpw(data, (password_hash or _DUMMY_HASH).encode("utf-8"))
    except ValueError:  # bazadakı hash pozuqdursa
        return False
    return matches and password_hash is not None


# ---------- Fayl və URL təhlükəsizliyi ----------
def sniff_image_mime(data: bytes) -> str | None:
    """Faylın ilk baytlarına (magic bytes) görə real şəkil tipini qaytarır."""
    if not data or len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def is_safe_https_redirect(url: str) -> bool:
    """Yalnız təmiz HTTPS xarici yönləndirmələrə icazə verir (javascript:, http:, control chars bloklanır)."""
    raw = (url or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00")):
        return False
    return raw.startswith("https://") and len(raw) <= 2048


# ---------- Telefon ----------
def clean_phone(phone: str) -> str | None:
    """'050 123-45-67' -> '0501234567'. Səhv formatdırsa None."""
    phone = re.sub(r"[\s\-()]", "", phone)
    return phone if re.fullmatch(r"\+?[0-9]{9,15}", phone) else None


# ---------- Sessiya cookie-si ----------
def _sign(text: str) -> str:
    """Mətnin imzasını hesablayır. SECRET_KEY-i bilməyən bunu saxtalaşdıra bilməz."""
    return hmac.new(SECRET_KEY.encode("utf-8"), text.encode("utf-8"), hashlib.sha256).hexdigest()


def login_user(response, user_id):
    """Cookie yazır: 'id.bitmə_vaxtı.imza'."""
    data = f"{user_id}.{int(time.time()) + SESSION_SECONDS}"
    response.set_cookie(
        COOKIE_NAME,
        f"{data}.{_sign(data)}",
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
    )


# ---------- Admin və blok ----------
_blocked: dict[str, tuple[float, bool]] = {}  # user_id -> (yoxlanma vaxtı, bloklanıb?)
_blocked_lock = threading.Lock()


def is_admin(user_id) -> bool:
    return str(user_id) in ADMIN_IDS


def forget_block_cache(user_id: str):
    with _blocked_lock:
        _blocked.pop(user_id, None)


def _prune_blocked(now: float) -> None:
    if len(_blocked) <= _MAX_CACHE_KEYS:
        return
    expired = [k for k, (checked, _) in _blocked.items() if now - checked > _BLOCK_CACHE_TTL]
    for k in expired:
        _blocked.pop(k, None)
    if len(_blocked) > _MAX_CACHE_KEYS:
        for k in list(_blocked.keys())[: len(_blocked) - _MAX_CACHE_KEYS]:
            _blocked.pop(k, None)


def _is_blocked(user_id: str) -> bool:
    """Hər sorğuda bazaya getməmək üçün nəticə 30 saniyə yadda qalır.
    Baza xətası olduqda səhvən 'False' keşlənmir."""
    now = time.time()
    with _blocked_lock:
        entry = _blocked.get(user_id)
        if entry and now - entry[0] <= _BLOCK_CACHE_TTL:
            return entry[1]
        previous_blocked = entry[1] if entry else False

    try:
        from database import is_user_blocked
        blocked = bool(is_user_blocked(user_id))
    except Exception as error:
        print("Blok yoxlanmadı:", type(error).__name__)
        # Fail-safe: köhnə keş dəyərini saxla, False kimi 30 san. keşləmə
        return previous_blocked

    with _blocked_lock:
        _blocked[user_id] = (time.time(), blocked)
        _prune_blocked(time.time())
    return blocked


def get_user_id(request: Request) -> str | None:
    """Cookie düzgün və vaxtı keçməyibsə istifadəçi id-sini, əks halda None qaytarır."""
    raw = request.cookies.get(COOKIE_NAME, "")
    if not raw:
        return None
    try:
        user_id, expires, signature = raw.rsplit(".", 2)
        if not hmac.compare_digest(signature.encode("utf-8"), _sign(f"{user_id}.{expires}").encode("utf-8")):
            return None
        if int(expires) <= time.time() or _is_blocked(user_id):
            return None
        return user_id
    except ValueError:
        return None


_TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "1") != "0"


def get_client_ip(request: Request) -> str:
    """Reverse proxy (Railway/Cloudflare) arxasında real müştəri IP-sini qaytarır.
    Birbaşa internetə açıq mühitdə .env-də TRUST_PROXY_HEADERS=0 təyin edin."""
    if _TRUST_PROXY_HEADERS:
        cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
        if cf_ip:
            return cf_ip[:64]
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first[:64]
    return request.client.host if request.client else "unknown"


# ---------- Cəhd limiti ----------
_attempts: dict[str, list[float]] = {}
_attempts_lock = threading.Lock()


def _prune_attempts(now: float) -> None:
    if len(_attempts) <= _MAX_CACHE_KEYS:
        return
    stale = [k for k, vals in _attempts.items() if not vals or now - max(vals) > 86400]
    for k in stale:
        _attempts.pop(k, None)
    if len(_attempts) > _MAX_CACHE_KEYS:
        for k in list(_attempts.keys())[: len(_attempts) - _MAX_CACHE_KEYS]:
            _attempts.pop(k, None)


def too_many_attempts(key: str, limit: int = 5, window: int = 300) -> bool:
    """Eyni açar üçün 'window' saniyədə 'limit'-dən çox cəhd olubsa True."""
    now = time.time()
    with _attempts_lock:
        recent = [t for t in _attempts.get(key, []) if now - t < window]
        limited = len(recent) >= limit
        if not limited:
            recent.append(now)
        if recent:
            _attempts[key] = recent
        else:
            _attempts.pop(key, None)
        _prune_attempts(now)
        return limited


def check_rate(key: str, limits: list[tuple[int, int]]) -> tuple[bool, str]:
    """Çoxpilləli rate limit."""
    now = time.time()
    with _attempts_lock:
        buckets = []
        for limit, window in limits:
            k = f"{key}:{window}"
            recent = [t for t in _attempts.get(k, []) if now - t < window]
            buckets.append((k, recent, limit, window))
        for k, recent, _, _ in buckets:
            if recent:
                _attempts[k] = recent
            else:
                _attempts.pop(k, None)
        for k, recent, limit, window in buckets:
            if len(recent) >= limit:
                if window <= 60:
                    reason = "minute"
                elif window <= 3600:
                    reason = "hour"
                elif window <= 86400:
                    reason = "day"
                else:
                    reason = "other"
                return True, reason
        for k, recent, _, _ in buckets:
            recent.append(now)
            _attempts[k] = recent
        _prune_attempts(now)
        return False, ""