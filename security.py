"""Təhlükəsizlik funksiyaları: şifrə, sessiya cookie-si, cəhd limiti."""
import hashlib
import hmac
import os
import re
import time

import bcrypt
from fastapi import Request

from config import COOKIE_SECURE, SECRET_KEY

COOKIE_NAME = "commerai_user"
SESSION_SECONDS = 86400 * 90  # 3 ay


# ---------- Şifrə ----------
def hash_password(password: str) -> str:
    """Şifrəni geri qaytarılması mümkün olmayan hash-ə çevirir."""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


# İstifadəçi tapılmayanda da eyni qədər vaxt sərf etmək üçün saxta hash
_DUMMY_HASH = hash_password("saxta-sifre")


def verify_password(password: str, password_hash: str | None) -> bool:
    """
    Şifrəni yoxlayır. bcrypt hər dəfə fərqli hash yaratdığı üçün
    iki hash-i == ilə müqayisə etmək olmaz, checkpw istifadə olunmalıdır.
    """
    data = password.encode()
    if len(data) > 72:  # bcrypt 72 baytdan uzun şifrəni qəbul etmir
        return False
    try:
        matches = bcrypt.checkpw(data, (password_hash or _DUMMY_HASH).encode())
    except ValueError:  # bazadakı hash pozuqdursa
        return False
    return matches and password_hash is not None


# ---------- Telefon ----------
def clean_phone(phone: str) -> str | None:
    """'050 123-45-67' -> '0501234567'. Səhv formatdırsa None."""
    phone = re.sub(r"[\s\-()]", "", phone)
    return phone if re.fullmatch(r"\+?[0-9]{9,15}", phone) else None


# ---------- Sessiya cookie-si ----------
def _sign(text: str) -> str:
    """Mətnin imzasını hesablayır. SECRET_KEY-i bilməyən bunu saxtalaşdıra bilməz."""
    return hmac.new(SECRET_KEY.encode(), text.encode(), hashlib.sha256).hexdigest()


def login_user(response, user_id):
    """Cookie yazır: 'id.bitmə_vaxtı.imza'."""
    data = f"{user_id}.{int(time.time()) + SESSION_SECONDS}"
    response.set_cookie(
        COOKIE_NAME,
        f"{data}.{_sign(data)}",
        max_age=SESSION_SECONDS,
        httponly=True,         # JavaScript cookie-ni oxuya bilməz
        secure=COOKIE_SECURE,  # yalnız HTTPS
        samesite="lax",        # başqa saytdan POST ilə göndərilmir
    )


# ---------- Admin və blok ----------
ADMIN_IDS = {x.strip() for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
_blocked: dict[str, tuple[float, bool]] = {}  # user_id -> (yoxlanma vaxtı, bloklanıb?)


def is_admin(user_id) -> bool:
    return str(user_id) in ADMIN_IDS


def forget_block_cache(user_id: str):
    _blocked.pop(user_id, None)


def _is_blocked(user_id: str) -> bool:
    """Hər sorğuda bazaya getməmək üçün nəticə 30 saniyə yadda qalır."""
    checked, blocked = _blocked.get(user_id, (0, False))
    if time.time() - checked > 30:
        try:
            from database import is_user_blocked
            blocked = is_user_blocked(user_id)
        except Exception as error:
            print("Blok yoxlanmadı:", type(error).__name__)
        _blocked[user_id] = (time.time(), blocked)
    return blocked


def get_user_id(request: Request) -> str | None:
    """Cookie düzgün və vaxtı keçməyibsə istifadəçi id-sini, əks halda None qaytarır."""
    try:
        user_id, expires, signature = request.cookies.get(COOKIE_NAME, "").split(".")
        if not hmac.compare_digest(signature.encode(), _sign(f"{user_id}.{expires}").encode()):
            return None
        if int(expires) <= time.time() or _is_blocked(user_id):
            return None
        return user_id
    except ValueError:  # cookie yoxdur və ya formatı səhvdir
        return None


# ---------- Cəhd limiti (şifrəni təxmin etməyə qarşı) ----------
_attempts: dict[str, list[float]] = {}


def too_many_attempts(key: str, limit: int = 5, window: int = 300) -> bool:
    """Eyni açar üçün 'window' saniyədə 'limit'-dən çox cəhd olubsa True."""
    now = time.time()
    recent = [t for t in _attempts.get(key, []) if now - t < window]
    limited = len(recent) >= limit
    if not limited:
        recent.append(now)
    _attempts[key] = recent
    return limited


# ---------- Çoxpilləli limit (chat üçün) ----------
def check_rate(key: str, limits: list[tuple[int, int]]) -> tuple[bool, str]:
    """
    Çoxpilləli rate limit.
    limits: [(limit, window), ...] — hər element (mesaj sayı, saniyə).
    Bütün limitlər keçərsə → qeyd edir və (False, "") qaytarır.
    Hər hansı limit dolubsa → (True, reason) qaytarır.
    reason: "minute" | "hour" | "day" | "other".
    """
    now = time.time()
    buckets = []
    for limit, window in limits:
        k = f"{key}:{window}"
        recent = [t for t in _attempts.get(k, []) if now - t < window]
        buckets.append((k, recent, limit, window))
    # Hamısı üçün köhnəlmişləri təmizlə
    for k, recent, _, _ in buckets:
        _attempts[k] = recent
    # İndi yoxla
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
    # Hamısı keçdi — indi qeyd et
    for k, recent, _, _ in buckets:
        recent.append(now)
        _attempts[k] = recent
    return False, ""