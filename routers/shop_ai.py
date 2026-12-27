"""Public mağaza AI balonu endpoint-i (agent.py istifadə edir)."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from groq import RateLimitError
from pydantic import BaseModel, Field

import plans
from agent import ask_buyer_agent
from database import get_user_by_slug
from security import too_many_attempts

router = APIRouter()


class ShopChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=500)


@router.post("/api/shop/{slug}/chat")
def shop_chat(request: Request, slug: str, body: ShopChatBody):
    client_ip = request.client.host if request.client else "unknown"
    if too_many_attempts(f"shop_ai:{client_ip}", limit=20, window=300):
        return JSONResponse({"error": "Çox tez-tez sorğu göndərdiniz. Bir az gözləyin."}, status_code=429)

    seller = get_user_by_slug(slug)
    if not seller:
        return JSONResponse({"error": "Mağaza tapılmadı."}, status_code=404)

    if not plans.has_feature(seller["id"], "shop_ai") or not plans.try_use(seller["id"], "replies_monthly"):
        return JSONResponse({"error": "AI köməkçi hazırda əlçatan deyil. Satıcıya birbaşa yazın."},
                            status_code=403)

    base_url = str(request.base_url).rstrip("/")
    try:
        answer = ask_buyer_agent(seller["id"], base_url, body.message.strip())
        return {"answer": answer}
    except RateLimitError:
        return JSONResponse({"error": "AI hazırda yüklüdür. 1 dəqiqə sonra yenidən yoxlayın."}, status_code=429)
    except Exception as error:
        print("Shop AI xətası:", type(error).__name__)
        return JSONResponse({"error": "Cavab hazırlana bilmədi."}, status_code=500)