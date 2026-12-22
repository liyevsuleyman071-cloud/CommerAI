"""Instagram (Meta) webhook-u. HTML səhifəsi yoxdur."""
import hashlib
import hmac
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from config import APP_SECRET, VERIFY_TOKEN

router = APIRouter()


@router.get("/webhook")
def verify_webhook(request: Request):
    """Meta webhook-u qoşanda bir dəfə çağırır: token düzdürsə challenge-i geri qaytarırıq."""
    params = request.query_params
    token = params.get("hub.verify_token", "")
    challenge = params.get("hub.challenge")

    if (params.get("hub.mode") == "subscribe" and VERIFY_TOKEN and challenge
            and hmac.compare_digest(token.encode(), VERIFY_TOKEN.encode())):
        return PlainTextResponse(challenge)
    raise HTTPException(status_code=403, detail="Verification failed")


@router.post("/webhook")
async def receive_message(request: Request):
    """Gələn hadisələr. İmzası düz olmayan sorğu rədd edilir."""
    body = await request.body()  # imza xam baytlar üzərindən hesablanır
    expected = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    received = request.headers.get("x-hub-signature-256", "")

    if not APP_SECRET or not hmac.compare_digest(received.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Bad signature")

    try:
        data = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad JSON")

    # Şəxsi məlumat (mesaj mətni, id-lər) loglara yazılmır
    print("Webhook hadisəsi:", data.get("object"))
    return {"status": "received"}
