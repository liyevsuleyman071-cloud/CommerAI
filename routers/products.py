"""Məhsullar: satıcının öz məhsulları, AI ilə link/şəkil oxuma, redaktə və public mağaza."""
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse

from config import templates
from database import (create_product, delete_product, get_public_product,
                      get_products, get_user_by_slug, get_user_product,
                      get_user_public, update_product, update_product_stock,
                      upload_product_image)
from product_ai import read_product_link
from product_image_ai import read_product_screenshot
import plans
from security import get_user_id, too_many_attempts

router = APIRouter()

UPLOAD_DIR = Path(__file__).resolve().parent.parent / "static" / "uploads" / "products"
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024


def _parse_price(raw: str):
    if raw is None:
        return None
    value = str(raw).strip().replace(",", ".")
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return round(number, 2) if number >= 0 else None


def _save_image(file: UploadFile) -> str | None:
    if not file or not file.filename:
        return None
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise ValueError("Şəkil formatı dəstəklənmir (jpg, png, webp, gif)")
    data = file.file.read(MAX_IMAGE_BYTES + 1)
    if not data:
        return None
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Şəkil 5 MB-dan böyükdür")
    try:
        return upload_product_image(data, ext.lstrip("."))
    except Exception as error:
        print("Storage upload xətası:", type(error).__name__, error)
        raise ValueError("Şəkil yüklənmədi, yenidən yoxlayın")

def _download_and_upload_image(url: str) -> str:
    """Xarici URL → endir → Supabase Storage-a yüklə → Storage URL qaytar.
    Uğursuz olarsa, köhnə URL-i qaytarır."""
    if not url:
        return ""
    # Artıq bizim Storage / local static-dirsə, toxunma
    if "/storage/v1/object/public/products/" in url or url.startswith("/static/"):
        return url

    try:
        r = httpx.get(url, timeout=10, follow_redirects=True, headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
            "Accept": "image/*,*/*;q=0.8",
        })
        if r.status_code != 200:
            return url
        ct = (r.headers.get("content-type") or "").lower()
        if ct and not ct.startswith("image/"):
            return url
        data = r.content
        if not data or len(data) > MAX_IMAGE_BYTES:
            return url

        # Ext müəyyənləşdir
        ext = "jpg"
        if "png" in ct:
            ext = "png"
        elif "webp" in ct:
            ext = "webp"
        elif "gif" in ct:
            ext = "gif"
        elif "jpeg" in ct or "jpg" in ct:
            ext = "jpg"
        else:
            path = urlsplit(url).path.lower()
            for e in ("png", "webp", "gif", "jpeg", "jpg"):
                if path.endswith("." + e):
                    ext = "jpg" if e == "jpeg" else e
                    break

        return upload_product_image(data, ext)
    except Exception as error:
        print("Image download xətası:", type(error).__name__, url[:60])
        return url  # fallback


def _process_image_urls(urls: list[str],
                        existing_urls: set[str] | None = None) -> list[str]:
    """Xarici URL-ləri paralel endirib Storage-a yükləyir.
    `existing_urls`-də olanlar toxunulmaz qalır (edit zamanı təkrar yükləməmək üçün)."""
    if not urls:
        return []
    existing_urls = existing_urls or set()

    result: list[str] = [""] * len(urls)
    to_download: list[tuple[int, str]] = []

    for i, u in enumerate(urls):
        if not u:
            result[i] = ""
        elif "/storage/v1/object/public/products/" in u or u.startswith("/static/"):
            result[i] = u
        elif u in existing_urls:
            result[i] = u  # Artıq DB-də var — təkrar yükləmə
        else:
            to_download.append((i, u))

    if not to_download:
        return result

    # Paralel endir (maks 5 eyni vaxtda)
    with ThreadPoolExecutor(max_workers=min(5, len(to_download))) as pool:
        futures = {
            pool.submit(_download_and_upload_image, url): idx
            for idx, url in to_download
        }
        try:
            for future in as_completed(futures, timeout=25):
                idx = futures[future]
                try:
                    new_url = future.result()
                    result[idx] = new_url or urls[idx]
                except Exception:
                    result[idx] = urls[idx]
        except Exception:
            pass

    # Hər hansı tamamlanmadı → fallback
    for i, u in enumerate(urls):
        if result[i] == "":
            result[i] = u

    return result



MAX_IMAGES_TOTAL = 10


def _save_images(files: list[UploadFile], max_count: int = 10) -> list[str]:
    """Bir neçə şəkil faylını saxlayır. Səhv faylları atlayır, digərlərini davam etdirir."""
    if not files:
        return []
    saved: list[str] = []
    for f in files:
        if len(saved) >= max_count:
            break
        if not f or not f.filename:
            continue
        try:
            url = _save_image(f)
            if url:
                saved.append(url)
        except ValueError:
            continue
    return saved


def _collect_extra_urls(raw: str) -> list[str]:
    """Textarea-dan sətir-sətir URL-ləri yığır, təmizləyir."""
    if not raw:
        return []
    out: list[str] = []
    for line in raw.splitlines():
        u = line.strip()[:1000]
        if u and u.startswith(("http://", "https://", "/static/")):
            out.append(u)
    return out

from urllib.parse import urlsplit

def _canonical_image_key(url: str) -> str:
    try:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        path = p.path.rstrip("/").lower()
        return f"{host}{path}"
    except Exception:
        return (url or "").lower()

def _combine_images(main_image: str, extra_urls: list[str],
                    extra_files: list[str]) -> list[str]:
    """Əsas + əlavələri tək siyahıda birləşdirir. Eyni şəkil (fərqli query olsa da) bir dəfə."""
    all_images: list[str] = []
    seen_keys: set[str] = set()

    def _add(u: str):
        if not u:
            return
        key = _canonical_image_key(u)
        if key in seen_keys:
            return
        seen_keys.add(key)
        all_images.append(u)

    if main_image:
        _add(main_image)
    for u in list(extra_urls) + list(extra_files):
        if len(all_images) >= MAX_IMAGES_TOTAL:
            break
        _add(u)
    return all_images


def _whatsapp_digits(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("994"):
        return digits
    if digits.startswith("0") and len(digits) == 10:
        return "994" + digits[1:]
    if len(digits) == 9:
        return "994" + digits
    return digits


@router.get("/products")
def products_page(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    try:
        products = get_products(user_id)
        me = get_user_public(user_id)
        shop_slug = (me.get("shop_slug") if me else None) or user_id
    except Exception as error:
        print("Məhsullar oxunmadı:", getattr(error, "message", error))
        products = []
        shop_slug = user_id

    categories = sorted({(p.get("category") or "Digər") for p in products})
    response = templates.TemplateResponse(
        request=request, name="products.html",
        context={"products": products, "categories": categories,
                 "user_id": user_id, "shop_slug": shop_slug},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/products")
def add_product(
    request: Request,
    title: str = Form(),
    description: str = Form(""),
    price: str = Form(""),
    category: str = Form(""),
    image_url: str = Form(""),
    image_urls: str = Form(""),
    in_stock: str | None = Form(None),
    image_file: UploadFile | None = File(None),
    image_files: list[UploadFile] = File(default=[]),
    ajax: str = Form(""),
):
    wants_json = ajax == "1" or "application/json" in (request.headers.get("accept") or "")
    user_id = get_user_id(request)
    if not user_id:
        return JSONResponse({"error": "Daxil olmalısınız"}, status_code=401) if wants_json else PlainTextResponse("Daxil olmalısınız", status_code=401)

    title = title.strip()[:200]
    if len(title) < 2:
        return JSONResponse({"error": "Məhsul adı ən azı 2 simvol olmalıdır"}, status_code=400) if wants_json else PlainTextResponse("Məhsul adı ən azı 2 simvol olmalıdır", status_code=400)

    description = description.strip()[:2000]
    category = (category.strip() or "Digər")[:50]
    image_url = image_url.strip()[:1000]
    if image_url and not image_url.startswith(("http://", "https://", "/static/")):
        image_url = ""

    if not plans.can_add_product(user_id):
        msg = "Paketinizin məhsul limiti dolub. Ayarlar → Paket bölməsinə baxın."
        return JSONResponse({"error": msg}, status_code=403) if wants_json else PlainTextResponse(msg, status_code=403)

    try:
        saved_url = _save_image(image_file) if image_file else None
        saved_extras = _save_images(image_files or [], max_count=MAX_IMAGES_TOTAL)
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=400) if wants_json else PlainTextResponse(str(error), status_code=400)

    extra_urls = _collect_extra_urls(image_urls)
    main_image = saved_url or image_url
    all_images = _process_image_urls(_combine_images(main_image, extra_urls, saved_extras))
    final_image = all_images[0] if all_images else ""
    in_stock_bool = in_stock == "1" if in_stock is not None else True
    parsed_price = _parse_price(price)

    try:
        created = create_product(
            user_id, title, description, parsed_price,
            final_image, category, in_stock_bool, images=all_images,
        )
    except Exception as error:
        print("Məhsul saxlanmadı:", type(error).__name__)
        msg = "Məhsul saxlanmadı, yenidən yoxlayın"
        return JSONResponse({"error": msg}, status_code=500) if wants_json else PlainTextResponse(msg, status_code=500)

    if wants_json:
        return JSONResponse({
            "ok": True,
            "product": {
                "id": created.get("id") if isinstance(created, dict) else None,
                "title": title,
                "price": parsed_price,
                "category": category,
                "in_stock": in_stock_bool,
                "image_url": final_image,
            },
        })
    return RedirectResponse("/products", status_code=303)


@router.post("/products/update")
def update_product_view(
    request: Request,
    product_id: str = Form(),
    title: str = Form(),
    description: str = Form(""),
    price: str = Form(""),
    category: str = Form(""),
    image_url: str = Form(""),
    image_urls: str = Form(""),
    in_stock: str | None = Form(None),
    image_file: UploadFile | None = File(None),
    image_files: list[UploadFile] = File(default=[]),
):
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)

    try:
        pid = int(product_id)
    except ValueError:
        return PlainTextResponse("Yanlış məhsul id-si", status_code=400)

    existing = get_user_product(user_id, pid)
    if not existing:
        return PlainTextResponse("Məhsul tapılmadı", status_code=404)

    title = title.strip()[:200]
    if len(title) < 2:
        return PlainTextResponse("Məhsul adı ən azı 2 simvol olmalıdır", status_code=400)

    description = description.strip()[:2000]
    category = (category.strip() or "Digər")[:50]
    image_url = image_url.strip()[:1000]
    if image_url and not image_url.startswith(("http://", "https://", "/static/")):
        image_url = ""

    try:
        saved_url = _save_image(image_file) if image_file else None
    except ValueError as error:
        return PlainTextResponse(str(error), status_code=400)

    try:
        saved_extras = _save_images(image_files or [], max_count=MAX_IMAGES_TOTAL)
    except ValueError as error:
        return PlainTextResponse(str(error), status_code=400)

    extra_urls = _collect_extra_urls(image_urls)

    existing_main = (existing.get("image_url") or "").strip()
    main_image = saved_url or image_url or existing_main
    all_images = _combine_images(main_image, extra_urls, saved_extras)

    # Mövcud URL-lər (təkrar yükləməmək üçün)
    existing_urls: set[str] = set()
    if existing.get("image_url"):
        existing_urls.add(existing["image_url"])
    for u in (existing.get("images") or []):
        if u:
            existing_urls.add(u)

    all_images = _process_image_urls(all_images, existing_urls)  # ← yalnız yeni URL-lər
    final_image = all_images[0] if all_images else ""

    in_stock_bool = in_stock == "1" if in_stock is not None else False

    try:
        update_product(user_id, pid, title, description, _parse_price(price),
                       final_image, category, in_stock_bool, images=all_images)
    except Exception as error:
        print("Məhsul yenilənmədi:", type(error).__name__)
        return PlainTextResponse("Yenilənmədi, yenidən yoxlayın", status_code=500)

    return RedirectResponse("/products", status_code=303)


@router.post("/products/delete")
def remove_product(request: Request, product_id: str = Form()):
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)
    try:
        pid = int(product_id)
    except ValueError:
        return PlainTextResponse("Yanlış məhsul id-si", status_code=400)
    try:
        delete_product(user_id, pid)
    except Exception as error:
        print("Məhsul silinmədi:", type(error).__name__)
        return PlainTextResponse("Silinmədi, yenidən yoxlayın", status_code=500)
    return RedirectResponse("/products", status_code=303)


@router.post("/products/stock")
def toggle_stock(request: Request, product_id: str = Form(), in_stock: str = Form()):
    """Satıcı məhsulun stok vəziyyətini dəyişir."""
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)
    try:
        pid = int(product_id)
    except ValueError:
        return PlainTextResponse("Yanlış məhsul id-si", status_code=400)
    try:
        update_product_stock(user_id, pid, in_stock == "1")
    except Exception as error:
        print("Stok yenilənmədi:", type(error).__name__)
        return PlainTextResponse("Yenilənmədi, yenidən yoxlayın", status_code=500)
    return RedirectResponse("/products", status_code=303)


@router.get("/p/{product_id}")
def product_detail(request: Request, product_id: int):
    """Məhsulun öz səhifəsi (public)."""
    try:
        product =get_public_product(product_id)
    except Exception as error:
        print("Məhsul oxunmadı:", type(error).__name__)
        product = None

    if not product:
        return templates.TemplateResponse(
            request=request, name="product_detail.html",
            context={"product": None, "seller": None, "whatsapp_url": "", "shop_url": "/"},
            status_code=404,
        )

    seller = None
    whatsapp = ""
    try:
        seller = get_user_public(product["user_id"])
        if seller:
            whatsapp = _whatsapp_digits(seller.get("phone") or "")
    except Exception as error:
        print("Satıcı oxunmadı:", type(error).__name__)

    base = str(request.base_url).rstrip("/")
    product_url = f"{base}/p/{product['id']}"

    og_image = (product.get("image_url") or "").strip()
    if og_image and not og_image.startswith(("http://", "https://")):
        og_image = base + og_image if og_image.startswith("/") else base + "/" + og_image

    whatsapp_url = ""
    if whatsapp:
        msg = f"Salam! Bu məhsul haqqında məlumat almaq istəyirəm:\n📦 {product['title']}"
        if product.get("price") is not None:
            msg += f"\n💰 {product['price']} ₼"
        msg += f"\n🔗 {product_url}"
        whatsapp_url = f"https://wa.me/{whatsapp}?text={quote(msg)}"

    shop_key = (seller.get("shop_slug") if seller else None) or product["user_id"]
    shop_url = f"/shop/{shop_key}"

    response = templates.TemplateResponse(
        request=request, name="product_detail.html",
        context={
            "product": product,
            "seller": seller,
            "whatsapp_url": whatsapp_url,
            "og_image": og_image,
            "og_url": product_url,
            "shop_url": shop_url,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/products/ai-link")
def ai_link(request: Request, url: str = Form()):
    user_id = get_user_id(request)
    if not user_id:
        return JSONResponse({"error": "Daxil olmalısınız"}, status_code=401)

    if too_many_attempts(f"ailink:{user_id}", limit=10, window=60):
        return JSONResponse({"error": "Çox tez-tez sorğu göndərirsiniz. Bir az gözləyin."}, status_code=429)

    url = url.strip()
    if not url:
        return JSONResponse({"error": "Link boşdur"}, status_code=400)

    try:
        result = read_product_link(url)
    except Exception as error:
        print("AI link xətası:", type(error).__name__, error)
        return JSONResponse({"error": "Link oxunarkən xəta baş verdi. Əl ilə doldurun."}, status_code=500)
    return JSONResponse(result)


@router.post("/products/ai-image")
async def ai_image(request: Request, screenshot: UploadFile = File(...)):
    """Screenshot-dan Vision AI ilə məhsul məlumatı oxuyur."""
    user_id = get_user_id(request)
    if not user_id:
        return JSONResponse({"error": "Daxil olmalısınız"}, status_code=401)

    if too_many_attempts(f"aiimg:{user_id}", limit=10, window=60):
        return JSONResponse({"error": "Çox tez-tez sorğu göndərirsiniz. Bir az gözləyin."}, status_code=429)

    data = await screenshot.read()
    if not data:
        return JSONResponse({"error": "Şəkil boşdur"}, status_code=400)
    if len(data) > MAX_SCREENSHOT_BYTES:
        return JSONResponse({"error": "Şəkil 10 MB-dan böyükdür"}, status_code=400)

    try:
        result = read_product_screenshot(data)
    except Exception as error:
        print("AI şəkil xətası:", type(error).__name__, error)
        return JSONResponse({"error": "Şəkil oxunarkən xəta baş verdi. Əl ilə doldurun."}, status_code=500)
    return JSONResponse(result)


def _render_public_shop(request: Request, shop_key: str):
    try:
        seller = get_user_by_slug(shop_key) or get_user_public(shop_key)
        products = get_products(seller["id"]) if seller else []
    except Exception as error:
        print("Mağaza oxunmadı:", type(error).__name__)
        seller = None
        products = []

    if not seller:
        return templates.TemplateResponse(
            request=request, name="user_products.html",
            context={"seller": None, "products": [], "categories": [],
                     "whatsapp": "", "shop_url_full": "", "og_image": ""},
            status_code=404,
        )

    categories = sorted({(p.get("category") or "Digər") for p in products})
    whatsapp = _whatsapp_digits(seller.get("phone") or "")
    base = str(request.base_url).rstrip("/")
    slug = seller.get("shop_slug") or seller["id"]
    shop_url_full = f"{base}/shop/{slug}"

    # OG şəkil — ilk məhsulun şəklindən götür (tam URL-ə çevir)
    og_image = ""
    if products:
        img = (products[0].get("image_url") or "").strip()
        if img:
            if img.startswith(("http://", "https://")):
                og_image = img
            elif img.startswith("/"):
                og_image = base + img
            else:
                og_image = base + "/" + img

    response = templates.TemplateResponse(
        request=request, name="user_products.html",
        context={
            "seller": seller,
            "products": products,
            "categories": categories,
            "whatsapp": whatsapp,
            "shop_url_full": shop_url_full,
            "og_image": og_image,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/shop/{shop_key}")
def public_shop(request: Request, shop_key: str):
    return _render_public_shop(request, shop_key)


@router.get("/user_products/{shop_key}")
def public_products(request: Request, shop_key: str):
    return _render_public_shop(request, shop_key)