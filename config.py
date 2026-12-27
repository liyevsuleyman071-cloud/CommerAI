import os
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

# ---------- Təhlükəsizlik / Admin ----------
SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "1") != "0"
ADMIN_IDS = {x.strip() for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}

if len(SECRET_KEY) < 32:
    raise RuntimeError("SECRET_KEY ən azı 32 simvol olmalıdır")

# ---------- AI (provayderdən asılı deyil: groq | gemini | openai | anthropic) ----------
AI_PROVIDER = os.getenv("AI_PROVIDER", "groq").strip().lower()
AI_MODEL = (os.getenv("AI_MODEL") or os.getenv("GROQ_MODEL") or "qwen/qwen3.8-27b").strip()
AI_VISION_MODEL = (
    os.getenv("AI_VISION_MODEL") or os.getenv("GROQ_VISION_MODEL") or AI_MODEL
).strip()
AI_FALLBACK_MODEL = (
    os.getenv("AI_FALLBACK_MODEL") or os.getenv("GROQ_FALLBACK_MODEL") or ""
).strip()
AI_FALLBACK_MODELS = [
    m.strip()
    for m in (os.getenv("AI_FALLBACK_MODELS") or os.getenv("GROQ_FALLBACK_MODELS") or "").split(",")
    if m.strip()
]
# .env-də ehtiyat model yazılmayıbsa, Groq üçün bunlar işlənir
if AI_PROVIDER == "groq" and not (AI_FALLBACK_MODEL or AI_FALLBACK_MODELS):
    AI_FALLBACK_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]

# API açarları
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()

# Köhnə importlarla uyğunluq üçün alias-lar
MODEL = AI_MODEL
GROQ_MODEL = AI_MODEL
GROQ_VISION_MODEL = AI_VISION_MODEL
GROQ_FALLBACK_MODEL = AI_FALLBACK_MODEL
GROQ_FALLBACK_MODELS = AI_FALLBACK_MODELS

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
    prov = (provider or AI_PROVIDER or "groq").strip().lower()
    model = (model_name or AI_MODEL).strip()

    if prov == "groq":
        from langchain_groq import ChatGroq
        return ChatGroq(
            model=model,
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
            google_api_key=GEMINI_API_KEY or None,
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
            api_key=OPENAI_API_KEY or None,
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
            api_key=ANTHROPIC_API_KEY or None,
        )

    raise RuntimeError(f"Naməlum AI_PROVIDER: {prov}")


def is_retryable_ai_error(err: Exception) -> bool:
    """Limit, kvota, timeout və müvəqqəti server xətalarını bütün provayderlərdə tutur."""
    status = getattr(err, "status_code", None)
    if status in (404, 429, 500, 502, 503, 504):
        return True
    msg = str(err).lower()
    keywords = (
        "rate limit", "rate_limit", "429", "quota", "resource_exhausted",
        "tokens per", "over capacity", "service unavailable", "timeout",
        "timed out", "decommissioned", "model_not_found", "does not exist",
        "connection error",
    )
    return any(k in msg for k in keywords)


# ---------- Zernio / Sosial ----------
ZERNIO_API_KEY = os.getenv("ZERNIO_API_KEY", "").strip()
ZERNIO_API_V2 = os.getenv("ZERNIO_API_V2", "https://api.zernio.com/v2").strip().rstrip("/")
ZERNIO_API_V1 = os.getenv("ZERNIO_API_V1", "https://zernio.com/api/v1").strip().rstrip("/")
ZERNIO_WEBHOOK_SECRET = os.getenv("ZERNIO_WEBHOOK_SECRET", "").strip()

# ---------- Sayt / Poller ----------
SITE_BASE_URL = os.getenv("SITE_BASE_URL", "").strip().rstrip("/")
SOCIAL_POLL_INTERVAL = int(os.getenv("SOCIAL_POLL_INTERVAL", "120"))

# ---------- Köhnə Meta dəyişənləri ----------
VERIFY_TOKEN = os.getenv("META_VERIFY_TOKEN", "").strip()
APP_SECRET = os.getenv("META_APP_SECRET", "").strip()


# ---------- Şablon konteksti və ad keşi ----------
_names: dict[str, tuple] = {}


def invalidate_name(user_id: str):
    """Ad dəyişəndə keşi təmizləyirik ki, yeni ad dərhal görünsün."""
    _names.pop(user_id, None)


def auth_context(request):
    """Hər şablona 'logged_in', 'user_name', 'shop_name' və 'unread_count' ötürür."""
    from database import get_header_info
    from security import get_user_id

    user_id = get_user_id(request)
    if not user_id:
        return {"logged_in": False, "user_name": None, "shop_name": None, "unread_count": 0}

    if user_id not in _names:
        try:
            name, shop = get_header_info(user_id)
            _names[user_id] = (name or "İstifadəçi", shop or "")
        except Exception as error:
            print("Ad oxunmadı:", type(error).__name__)
            return {"logged_in": True, "user_name": "İstifadəçi", "shop_name": "", "unread_count": 0}

    try:
        from database import count_unread_notifications
        unread = count_unread_notifications(user_id)
    except Exception:
        unread = 0

    name, shop = _names[user_id]
    return {"logged_in": True, "user_name": name, "shop_name": shop, "unread_count": unread}


templates = Jinja2Templates(
    directory=str(Path(__file__).parent / "templates"),
    context_processors=[auth_context],
)