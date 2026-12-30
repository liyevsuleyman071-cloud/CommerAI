import os
import threading
from pathlib import Path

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
    if AI_API_KEY:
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


# ---------- Şablon konteksti və ad keşi ----------
_names: dict[str, tuple[str, str]] = {}
_names_lock = threading.Lock()
_NAMES_MAX = 5000


def invalidate_name(user_id: str):
    """Ad dəyişəndə keşi təmizləyirik ki, yeni ad dərhal görünsün."""
    with _names_lock:
        _names.pop(user_id, None)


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
        from database import count_unread_notifications
        unread = count_unread_notifications(user_id)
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


templates = Jinja2Templates(
    directory=str(Path(__file__).parent / "templates"),
    context_processors=[auth_context],
)