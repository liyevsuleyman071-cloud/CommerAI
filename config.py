import os
import threading
from pathlib import Path

import httpx

from dotenv import load_dotenv
from fastapi.templating import Jinja2Templates

# .env faylını bir dəfə, bütün importlardan əvvəl yüklə
load_dotenv(Path(__file__).resolve().parent / ".env")

# ---------- Supabase ----------
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_PUB_KEY = os.getenv("SUPABASE_PUB_KEY", "").strip()
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "").strip()
SUPABASE_JWKS_URL = os.getenv("SUPABASE_JWKS_URL", "").strip()

if not SUPABASE_URL or not SUPABASE_KEY:
    print("XƏBƏRDARLIQ: SUPABASE_URL və ya SUPABASE_KEY boşdur.")

# ---------- Təhlükəsizlik / Admin ----------
SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "1") != "0"
ADMIN_IDS = {x.strip() for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}

if len(SECRET_KEY) < 32:
    raise RuntimeError("SECRET_KEY ən azı 32 simvol olmalıdır")

# ---------- AI (provayderdən asılı deyil: openrouter | groq | gemini | openai | anthropic) ----------
AI_PROVIDER = os.getenv("AI_PROVIDER", "openrouter").strip().lower()
AI_MODEL = os.getenv("AI_MODEL", "openrouter/free").strip()
AI_VISION_MODEL = (os.getenv("AI_VISION_MODEL") or AI_MODEL).strip()
AI_FALLBACK_MODEL = os.getenv("AI_FALLBACK_MODEL", "").strip()
AI_FALLBACK_MODELS = [
    m.strip() for m in os.getenv("AI_FALLBACK_MODELS", "").split(",") if m.strip()
]
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
AI_BASE_URL = os.getenv("AI_BASE_URL", "").strip()

# .env-də ayrı provayder açarı yazılıbsa avtomatik götürülür
MODEL = AI_MODEL


def _resolve_api_key(prov: str) -> str:
    if AI_API_KEY and prov == (AI_PROVIDER or "openrouter").strip().lower():
        return AI_API_KEY
    env_map = {
        "openrouter": "OPENROUTER_API_KEY",
        "groq": "GROQ_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "google": "GEMINI_API_KEY",
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
    }
    key_name = env_map.get(prov, "")
    val = os.getenv(key_name, "").strip() if key_name else ""
    if not val and prov in ("gemini", "google"):
        val = os.getenv("GOOGLE_API_KEY", "").strip()
    return val


def ai_model_chain(prefer_fast: bool = False) -> list[str]:
    """Boş dəyərləri təmizləyib unikal model növbəsini qaytarır."""
    raw = (
        [AI_FALLBACK_MODEL, *AI_FALLBACK_MODELS, AI_MODEL]
        if prefer_fast
        else [AI_MODEL, AI_FALLBACK_MODEL, *AI_FALLBACK_MODELS]
    )
    return list(dict.fromkeys(m for m in raw if m))


def build_llm(
    model_name: str | None = None,
    temperature: float = 0.3,
    timeout: int = 30,
    max_retries: int = 0,
    provider: str | None = None,
):
    """Seçilmiş provayderə uyğun LangChain chat modelini qaytarır."""
    prov = (provider or AI_PROVIDER or "openrouter").strip().lower()
    model = (model_name or AI_MODEL).strip()
    api_key = _resolve_api_key(prov)

    if prov == "openrouter":
        try:
            from langchain_openai import ChatOpenAI
        except ImportError as exc:
            raise RuntimeError("OpenRouter üçün: pip install langchain-openai") from exc
        if not api_key:
            raise RuntimeError("AI_API_KEY (və ya OPENROUTER_API_KEY) tapılmadı")
        return ChatOpenAI(
            model=model,
            api_key=api_key,
            base_url=AI_BASE_URL or "https://openrouter.ai/api/v1",
            temperature=temperature,
            timeout=timeout,
            max_retries=max_retries,
            default_headers={
                "HTTP-Referer": SITE_BASE_URL or "http://localhost:8000",
                "X-Title": "Gelivy",
            },
        )

    if prov == "groq":
        try:
            from langchain_groq import ChatGroq
        except ImportError as exc:
            raise RuntimeError("Groq üçün: pip install langchain-groq") from exc
        return ChatGroq(
            model=model,
            api_key=api_key or None,
            temperature=temperature,
            timeout=timeout,
            max_retries=max_retries,
        )

    if prov in ("gemini", "google"):
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
        except ImportError as exc:
            raise RuntimeError("Gemini üçün: pip install langchain-google-genai") from exc
        return ChatGoogleGenerativeAI(
            model=model,
            temperature=temperature,
            timeout=timeout,
            max_retries=max_retries,
            google_api_key=api_key or None,
        )

    if prov == "openai":
        try:
            from langchain_openai import ChatOpenAI
        except ImportError as exc:
            raise RuntimeError("OpenAI üçün: pip install langchain-openai") from exc
        return ChatOpenAI(
            model=model,
            temperature=temperature,
            timeout=timeout,
            max_retries=max_retries,
            api_key=api_key or None,
            base_url=AI_BASE_URL or None,
        )

    if prov == "anthropic":
        try:
            from langchain_anthropic import ChatAnthropic
        except ImportError as exc:
            raise RuntimeError("Anthropic üçün: pip install langchain-anthropic") from exc
        return ChatAnthropic(
            model=model,
            temperature=temperature,
            timeout=timeout,
            max_retries=max_retries,
            api_key=api_key or None,
        )

    raise RuntimeError(f"Naməlum AI_PROVIDER: {prov}")


def is_retryable_ai_error(err: Exception) -> bool:
    """Limit, kvota, timeout və müvəqqəti server xətalarını bütün provayderlərdə tutur."""
    status = getattr(err, "status_code", None)
    if status in (429, 500, 502, 503, 504):
        return True
    msg = str(err).lower()
    keywords = (
        "rate limit", "rate_limit", "429", "quota", "resource_exhausted",
        "tokens per", "over capacity", "service unavailable", "timeout",
        "timed out", "decommissioned", "model_not_found", "does not exist",
        "connection error",
    )
    return any(k in msg for k in keywords)


def extract_ai_text(content) -> str:
    """LangChain cavabını (str və ya blok siyahısı — Gemini/Anthropic) təmiz mətnə çevirir."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in (None, "text"):
                val = item.get("text")
                if val is not None:
                    parts.append(str(val))
        return "".join(parts)
    return str(content)


# ---------- Sosial API ----------
ZERNIO_API_KEY = os.getenv("ZERNIO_API_KEY", "").strip()
ZERNIO_API_V2 = os.getenv("ZERNIO_API_V2", "https://api.zernio.com/v2").strip().rstrip("/")
ZERNIO_API_V1 = os.getenv("ZERNIO_API_V1", "https://zernio.com/api/v1").strip().rstrip("/")
ZERNIO_WEBHOOK_SECRET = os.getenv("ZERNIO_WEBHOOK_SECRET", "").strip()

# ---------- Sayt / Poller ----------
SITE_BASE_URL = os.getenv("SITE_BASE_URL", "").strip().rstrip("/")
try:
    SOCIAL_POLL_INTERVAL = max(10, int(os.getenv("SOCIAL_POLL_INTERVAL", "120")))
except ValueError:
    SOCIAL_POLL_INTERVAL = 120

# ---------- Köhnə Meta dəyişənləri ----------
VERIFY_TOKEN = os.getenv("META_VERIFY_TOKEN", "").strip()
APP_SECRET = os.getenv("META_APP_SECRET", "").strip()


# ---------- Şablon konteksti, ad və oxunmamış bildiriş keşi ----------
_names: dict[str, tuple[str, str]] = {}
_names_lock = threading.Lock()
_NAMES_MAX = 5000

_unread_cache: dict[str, tuple[float, int]] = {}
_unread_lock = threading.Lock()
_UNREAD_TTL = 30.0


def invalidate_name(user_id: str):
    """Ad dəyişəndə keşi təmizləyirik ki, yeni ad dərhal görünsün."""
    with _names_lock:
        _names.pop(user_id, None)


def invalidate_unread(user_id: str):
    """Bildiriş oxunanda və ya yenisi gələndə say keşini sıfırlayır."""
    with _unread_lock:
        _unread_cache.pop(str(user_id), None)


def auth_context(request):
    """Hər şablona 'logged_in', 'user_name', 'shop_name', 'plan_name' və 'unread_count' ötürür."""
    from database import get_header_info
    from security import get_user_id

    user_id = get_user_id(request)
    if not user_id:
        return {"logged_in": False, "user_name": None, "shop_name": None, "plan_name": None, "unread_count": 0}

    with _names_lock:
        cached = _names.get(user_id)

    if cached is None:
        try:
            name, shop = get_header_info(user_id)
            cached = (name or "İstifadəçi", shop or "")
            with _names_lock:
                _names[user_id] = cached
                if len(_names) > _NAMES_MAX:
                    for k in list(_names.keys())[: len(_names) - _NAMES_MAX]:
                        _names.pop(k, None)
        except Exception as error:
            print("Ad oxunmadı:", type(error).__name__)
            return {"logged_in": True, "user_name": "İstifadəçi", "shop_name": "", "plan_name": "", "unread_count": 0}

    try:
        import time as _t
        now = _t.time()
        with _unread_lock:
            u_entry = _unread_cache.get(str(user_id))
        if u_entry and (now - u_entry[0]) < _UNREAD_TTL:
            unread = u_entry[1]
        else:
            from database import count_unread_notifications
            unread = count_unread_notifications(user_id)
            with _unread_lock:
                _unread_cache[str(user_id)] = (now, unread)
                if len(_unread_cache) > _NAMES_MAX:
                    for k in list(_unread_cache.keys())[: len(_unread_cache) - _NAMES_MAX]:
                        _unread_cache.pop(k, None)
    except Exception:
        unread = 0

    try:
        import plans
        plan_name = plans.access(user_id)["plan"].get("name") or ""
        if plan_name == "?":
            plan_name = ""
    except Exception:
        plan_name = ""

    name, shop = cached
    return {
        "logged_in": True,
        "user_name": name,
        "shop_name": shop,
        "plan_name": plan_name,
        "unread_count": unread,
    }


# ---------- Paylaşılan Keep-Alive HTTP Client (100-500 istifadəçi üçün) ----------
_http_client: httpx.Client | None = None
_http_lock = threading.Lock()


def get_http_client() -> httpx.Client:
    """Bütün Zernio və daxili HTTP çağırışları üçün tək TLS/TCP pool."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        with _http_lock:
            if _http_client is None or _http_client.is_closed:
                _http_client = httpx.Client(
                    timeout=httpx.Timeout(connect=5.0, read=25.0, write=25.0, pool=10.0),
                    limits=httpx.Limits(max_connections=120, max_keepalive_connections=40, keepalive_expiry=30.0),
                )
    return _http_client


def close_http_client() -> None:
    global _http_client
    with _http_lock:
        if _http_client is not None and not _http_client.is_closed:
            try:
                _http_client.close()
            except Exception:
                pass
        _http_client = None


templates = Jinja2Templates(
    directory=str(Path(__file__).parent / "templates"),
    context_processors=[auth_context],
)