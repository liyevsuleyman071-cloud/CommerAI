import os
from pathlib import Path

from fastapi.templating import Jinja2Templates

ZERNIO_API_KEY = os.getenv("ZERNIO_API_KEY", "")
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
SECRET_KEY = os.getenv("SECRET_KEY", "")
VERIFY_TOKEN = os.getenv("META_VERIFY_TOKEN", "")
APP_SECRET = os.getenv("META_APP_SECRET", "")

COOKIE_SECURE = os.getenv("COOKIE_SECURE", "1") != "0"

if len(SECRET_KEY) < 32:
    raise RuntimeError("SECRET_KEY ən azı 32 simvol olmalıdır")


_names: dict[str, tuple] = {}


def invalidate_name(user_id: str):
    """Ad dəyişəndə keşi təmizləyirik ki, yeni ad dərhal görünsün."""
    _names.pop(user_id, None)


def auth_context(request):
    """Hər şablona 'logged_in', 'user_name', 'shop_name' və 'unread_count' dəyişənlərini ötürür."""
    from database import count_unread_notifications, get_header_info
    from security import get_user_id

    user_id = get_user_id(request)
    if not user_id:
        return {"logged_in": False, "user_name": None, "shop_name": None, "unread_count": 0}

    if user_id not in _names:
        try:
            name, shop_name = get_header_info(user_id)
            _names[user_id] = (name or "İstifadəçi", shop_name)
        except Exception as error:
            print("Ad oxunmadı:", type(error).__name__)
            return {"logged_in": True, "user_name": "İstifadəçi", "shop_name": None, "unread_count": 0}

    user_name, shop_name = _names[user_id]
    return {
        "logged_in": True,
        "user_name": user_name,
        "shop_name": shop_name,
        "unread_count": count_unread_notifications(user_id),
    }


templates = Jinja2Templates(
    directory=str(Path(__file__).parent / "templates"),
    context_processors=[auth_context],
)