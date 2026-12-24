"""Ekran şəklindən (screenshot) Vision AI ilə məhsul məlumatı oxuyur. Şəkil kəsilmir, UI-da seçilir."""
import base64
import io
import json
import os
import re

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from PIL import Image

VISION_MODEL = os.getenv(
    "GROQ_VISION_MODEL",
    "qwen/qwen3.8-27b",
)

PROMPT = (
    "Sən onlayn mağaza məhsul səhifəsinin ekran şəklindən məlumat oxuyan köməkçisən. "
    "YALNIZ JSON qaytar, başqa heç nə yazma:\n"
    '{"title": "...", "description": "...", "price": 12.34, "currency": "AZN", '
    '"category": "...", "bbox": [xmin, ymin, xmax, ymax]}\n'
    "QAYDALAR:\n"
    "1. DİL: title, description, category Azərbaycan dilində olsun.\n"
    "2. SAYT ADI YAZMA: title/description/category-də Faberlic, Trendyol, Temu, Amazon və s. adlarını yazma.\n"
    "3. QİYMƏT: cari satış qiymətini götür (üzündən xətt çəkilmiş köhnə qiyməti YOX). "
    "Məsələn, '9.09 ₼' varsa, price=9.09, currency='AZN'. Yalnız rəqəm.\n"
    "4. AÇIQLAMA: məhsulun öz təsvirindən 2-5 cümləlik Azərbaycanca qısa mətn yaz. "
    "Naviqasiya, 'Səbət', 'Çatdırılma', 'Qeydiyyat' kimi hissələri yazma.\n"
    "5. KATEQORİYA: qısa, ümumi ad (məs. 'Saç qulluğu', 'Makiyaj', 'Parfümeriya', 'Ayaqqabı').\n"
    "6. bbox: [xmin, ymin, xmax, ymax] 0..1000 arası, əsas böyük məhsulun təxmini yeri "
    "(istifadəçi saytda özü də dəqiqləşdirə bilər). Əsas məhsulun bütövünü götür.\n"
    "7. Tapılmayan sahəni boş string və ya null qoy."
)


def _parse_json(raw: str):
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        return json.loads(raw)
    except Exception:
        pass
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(raw[start:end + 1])
        except Exception:
            pass
    for match in re.finditer(r"\{.*?\}", raw, re.S):
        try:
            return json.loads(match.group(0))
        except Exception:
            continue
    return None


def _to_price(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 2) if value >= 0 else None
    s = re.sub(r"[^0-9.,]", "", str(value).strip())
    if not s:
        return None
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        s = (parts[0] + "." + parts[1]) if len(parts) == 2 and 1 <= len(parts[1]) <= 2 else s.replace(",", "")
    try:
        num = float(s)
        return round(num, 2) if num >= 0 else None
    except ValueError:
        return None


def _prepare_image(data: bytes) -> str:
    img = Image.open(io.BytesIO(data)).convert("RGB")
    width, height = img.size
    if width > 1600:
        ratio = 1600 / width
        img = img.resize((1600, int(height * ratio)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _extract_bbox_xyxy(data_json: dict, width: int, height: int):
    """bbox-ı [xmin, ymin, xmax, ymax] 0..1000 kimi qaytarır və ya None."""
    bbox = data_json.get("bbox") or data_json.get("image_bbox")
    if not (isinstance(bbox, list) and len(bbox) == 4):
        return None
    try:
        xmin, ymin, xmax, ymax = [float(v) for v in bbox]
    except (TypeError, ValueError):
        return None

    max_val = max(abs(xmin), abs(ymin), abs(xmax), abs(ymax))
    if max_val <= 1.0:
        xmin, ymin, xmax, ymax = xmin * 1000, ymin * 1000, xmax * 1000, ymax * 1000
    elif max_val > 1000.0:
        xmin = xmin / width * 1000
        xmax = xmax / width * 1000
        ymin = ymin / height * 1000
        ymax = ymax / height * 1000

    xmin, xmax = sorted((max(0, xmin), min(1000, xmax)))
    ymin, ymax = sorted((max(0, ymin), min(1000, ymax)))
    if xmax - xmin < 30 or ymax - ymin < 30:
        return None
    return [int(round(xmin)), int(round(ymin)), int(round(xmax)), int(round(ymax))]


def read_product_screenshot(data: bytes, upload_dir=None) -> dict:
    if not data:
        return {"error": "Şəkil boşdur"}

    try:
        b64 = _prepare_image(data)
    except Exception:
        return {"error": "Şəkil oxunmadı. JPEG/PNG formatında yükləyin."}

    try:
        llm = ChatGroq(model=VISION_MODEL, temperature=0, timeout=45, max_retries=2)
        reply = llm.invoke([
            SystemMessage(content=PROMPT),
            HumanMessage(content=[
                {"type": "text", "text": "Bu ekran şəklindən məlumatı çıxar."},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]),
        ])
    except Exception as error:
        print("Vision AI xətası:", type(error).__name__, error)
        return {"error": "Vision AI şəkli oxuya bilmədi. Model adını və ya limiti yoxlayın."}

    content = reply.content
    if isinstance(content, list):
        content = "".join(
            str(p.get("text") if isinstance(p, dict) else p) for p in content
        )
    data_json = _parse_json(str(content or ""))
    if not data_json:
        return {"error": "AI cavabı JSON kimi oxunmadı. Yenidən yoxlayın."}

    # Şəklin ölçüsünü alırıq ki, bbox normalizasiya edilsin
    try:
        img = Image.open(io.BytesIO(data))
        width, height = img.size
    except Exception:
        width, height = 1000, 1000

    bbox = _extract_bbox_xyxy(data_json, width, height)

    result = {
        "title": str(data_json.get("title") or "").strip()[:200],
        "description": str(data_json.get("description") or "").strip()[:2000],
        "price": _to_price(data_json.get("price")),
        "currency": str(data_json.get("currency") or "").strip()[:10],
        "category": str(data_json.get("category") or "").strip()[:50],
        "image_url": "",
        "bbox": bbox,
    }
    print(
        "Vision nəticə:",
        "title=" + (result["title"][:40] or "(boş)"),
        "| price=" + str(result["price"]),
        "| bbox=" + str(bbox),
    )
    return result