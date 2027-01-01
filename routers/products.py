"""Məhsullar: satıcının öz məhsulları, AI ilə link/şəkil oxuma, kateqoriyalar, limitlər və public mağaza."""
import io
import ipaddress
import math
import re
import socket
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import httpx
from PIL import Image, ImageOps
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse

import plans
from categories import CATEGORY_TREE, normalize_category
from config import SITE_BASE_URL, templates
from database import (
    create_product,
    delete_product,
    get_products,
    get_public_product,
    get_user_by_slug,
    get_user_product,
    get_user_public,
    update_product,
    update_product_stock,
    upload_product_image,
)
from product_ai import read_product_link
from product_image_ai import read_product_screenshot
from security import get_user_id, sniff_image_mime, too_many_attempts

router = APIRouter()

UPLOAD_DIR = Path(__file__).resolve().parent.parent / "static" / "uploads" / "products"
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024
MAX_IMAGES_TOTAL = 10
PRODUCT_IMG_MAX_DIM = 1200


def _optimize_product_image(data: bytes, real_mime: str) -> tuple[bytes, str]:
    """Məhsul şəklini avtomatik 1200px WebP-ə sıxır (animasiyalı GIF qorunur)."""
    ext_map = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
    fallback_ext = ext_map.get(real_mime, "jpg")
    if real_mime == "image/gif":
        return data, "gif"
    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)
            if max(im.size) > PRODUCT_IMG_MAX_DIM:
                im.thumbnail((PRODUCT_IMG_MAX_DIM, PRODUCT_IMG_MAX_DIM), Image.Resampling.LANCZOS)
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                im = im.convert("RGBA")
            else:
                im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, format="WEBP", quality=82, method=4)
            out = buf.getvalue()
            if out and (len(out) < len(data) or real_mime != "image/webp"):
                return out, "webp"
    except Exception:
        pass
    return data, fallback_ext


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
    if not math.isfinite(number) or number < 0:
        return None
    return round(number, 2)


def _is_safe_public_url(url: str) -> bool:
    """SSRF qoruması: yalnız açıq (public) HTTP/HTTPS ünvanlara icazə verir."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "localhost.localdomain"):
            return False
        infos = socket.getaddrinfo(host, None)
        if not infos:
            return False
        for info in infos:
            raw_ip = info[4][0].split("%")[0]
            ip = ipaddress.ip_address(raw_ip)
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            if not ip.is_global:
                return False
        return True
    except Exception:
        return False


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
    real_mime = sniff_image_mime(data)
    if not real_mime:
        raise ValueError("Fayl həqiqi şəkil deyil (jpg, png, webp, gif olmalıdır)")
    opt_data, opt_ext = _optimize_product_image(data, real_mime)
    try:
        return upload_product_image(opt_data, opt_ext)
    except Exception as error:
        print("Storage upload xətası:", type(error).__name__, error)
        raise ValueError("Şəkil yüklənmədi, yenidən yoxlayın")


def _download_and_upload_image(url: str) -> str:
    if not url:
        return ""
    if "/storage/v1/object/public/products/" in url or url.startswith("/static/"):
        return url
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        ),
        "Accept": "image/*,*/*;q=0.8",
    }
    try:
        current = url
        with httpx.Client(timeout=10, follow_redirects=False, headers=headers) as client:
            for _ in range(4):
                if not _is_safe_public_url(current):
                    return ""
                with client.stream("GET", current) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location")
                        if not loc:
                            return url
                        current = urljoin(current, loc)
                        continue
                    if r.status_code != 200:
                        return url
                    ct = (r.headers.get("content-type") or "").lower()
                    if ct and (not ct.startswith("image/") or "svg" in ct):
                        return ""
                    chunks = []
                    total = 0
                    for chunk in r.iter_bytes(65536):
                        total += len(chunk)
                        if total > MAX_IMAGE_BYTES:
                            return url
                        chunks.append(chunk)
                    data = b"".join(chunks)
                    if not data:
                        return url
                    real_mime = sniff_image_mime(data)
                    if not real_mime:
                        return ""
                    opt_data, opt_ext = _optimize_product_image(data, real_mime)
                    return upload_product_image(opt_data, opt_ext)
        return url
    except Exception as error:
        print("Image download xətası:", type(error).__name__, url[:60])
        return url


def _process_image_urls(urls: list[str], existing_urls: set[str] | None = None) -> list[str]:
    if not urls:
        return []
    existing_urls = existing_urls or set()
    result: list[str | None] = [None] * len(urls)
    to_download: list[tuple[int, str]] = []

    for i, u in enumerate(urls):
        if not u:
            result[i] = ""
        elif "/storage/v1/object/public/products/" in u or u.startswith("/static/") or u in existing_urls:
            result[i] = u
        else:
            to_download.append((i, u))

    if not to_download:
        return [r for r in result if r]

    pool = ThreadPoolExecutor(max_workers=min(5, len(to_download)))
    futures = {pool.submit(_download_and_upload_image, url): idx for idx, url in to_download}
    try:
        for future in as_completed(futures, timeout=25):
            idx = futures[future]
            try:
                val = future.result()
                result[idx] = val if val is not None else urls[idx]
            except Exception:
                result[idx] = urls[idx]
    except Exception:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return [x for i, r in enumerate(result) if (x := (r if r is not None else urls[i]))]


def _save_images(files: list[UploadFile], max_count: int = 10) -> list[str]:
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
    if not raw:
        return []
    return [
        u for line in raw.splitlines()
        if (u := line.strip()[:1000]) and u.startswith(("http://", "https://", "/static/"))
    ]


def _canonical_image_key(url: str) -> str:
    try:
        p = urlsplit(url)
        return f"{(p.hostname or '').lower()}{p.path.rstrip('/').lower()}"
    except Exception:
        return (url or "").lower()


def _combine_images(main_image: str, extra_urls: list[str], extra_files: list[str]) -> list[str]:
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

    for p in products:
        p["category"] = normalize_category(p.get("category") or "")
    categories = sorted({(p.get("category") or "Digər") for p in products})

    response = templates.TemplateResponse(
        request=request,
        name="products.html",
        context={
            "products": products,
            "categories": categories,
            "category_tree": CATEGORY_TREE,
            "user_id": user_id,
            "shop_slug": shop_slug,
        },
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

    if too_many_attempts(f"prod_add:{user_id}", limit=20, window=60):
        msg = "Çox tez-tez məhsul əlavə edirsiniz. Bir az gözləyin."
        return JSONResponse({"error": msg}, status_code=429) if wants_json else PlainTextResponse(msg, status_code=429)

    title = title.strip()[:200]
    if len(title) < 2:
        msg = "Məhsul adı ən azı 2 simvol olmalıdır"
        return JSONResponse({"error": msg}, status_code=400) if wants_json else PlainTextResponse(msg, status_code=400)

    description = description.strip()[:2000]
    category = normalize_category(category)[:120]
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
    if too_many_attempts(f"prod_upd:{user_id}", limit=30, window=60):
        return PlainTextResponse("Çox tez-tez yeniləmə edirsiniz. Bir az gözləyin.", status_code=429)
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
    category = normalize_category(category)[:120]
    image_url = image_url.strip()[:1000]
    if image_url and not image_url.startswith(("http://", "https://", "/static/")):
        image_url = ""

    try:
        saved_url = _save_image(image_file) if image_file else None
        saved_extras = _save_images(image_files or [], max_count=MAX_IMAGES_TOTAL)
    except ValueError as error:
        return PlainTextResponse(str(error), status_code=400)

    extra_urls = _collect_extra_urls(image_urls)
    existing_main = (existing.get("image_url") or "").strip()
    main_image = saved_url or image_url or existing_main
    all_images = _combine_images(main_image, extra_urls, saved_extras)

    existing_urls: set[str] = set()
    if existing.get("image_url"):
        existing_urls.add(existing["image_url"])
    for u in (existing.get("images") or []):
        if u:
            existing_urls.add(u)

    all_images = _process_image_urls(all_images, existing_urls)
    final_image = all_images[0] if all_images else ""
    in_stock_bool = in_stock == "1" if in_stock is not None else False

    try:
        update_product(
            user_id, pid, title, description, _parse_price(price),
            final_image, category, in_stock_bool, images=all_images,
        )
    except Exception as error:
        print("Məhsul yenilənmədi:", type(error).__name__)
        return PlainTextResponse("Yenilənmədi, yenidən yoxlayın", status_code=500)

    return RedirectResponse("/products", status_code=303)


@router.post("/products/delete")
def remove_product(request: Request, product_id: str = Form()):
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)
    if too_many_attempts(f"prod_del:{user_id}", limit=30, window=60):
        return PlainTextResponse("Çox tez-tez əməliyyat edirsiniz. Bir az gözləyin.", status_code=429)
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
    user_id = get_user_id(request)
    if not user_id:
        return PlainTextResponse("Daxil olmalısınız", status_code=401)
    if too_many_attempts(f"prod_stk:{user_id}", limit=60, window=60):
        return PlainTextResponse("Çox tez-tez əməliyyat edirsiniz. Bir az gözləyin.", status_code=429)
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
    try:
        product = get_public_product(product_id)
    except Exception as error:
        print("Məhsul oxunmadı:", type(error).__name__)
        product = None

    if not product:
        return templates.TemplateResponse(
            request=request,
            name="product_detail.html",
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

    base = (SITE_BASE_URL or str(request.base_url)).rstrip("/")
    product_url = f"{base}/p/{product['id']}"
    og_image = (product.get("image_url") or "").strip()
    if og_image and not og_image.startswith(("http://", "https://")):
        og_image = base + og_image if og_image.startswith("/") else base + "/" + og_image

    whatsapp_url = ""
    if whatsapp:
        msg = f"Salam! Bu məhsul haqqında məlumat almaq istəyirəm:\n{product['title']}"
        if product.get("price") is not None:
            msg += f"\nQiymət: {product['price']} ₼"
        msg += f"\n{product_url}"
        whatsapp_url = f"https://wa.me/{whatsapp}?text={quote(msg)}"

    shop_key = (seller.get("shop_slug") if seller else None) or product["user_id"]
    response = templates.TemplateResponse(
        request=request,
        name="product_detail.html",
        context={
            "product": product,
            "seller": seller,
            "whatsapp_url": whatsapp_url,
            "og_image": og_image,
            "og_url": product_url,
            "shop_url": f"/shop/{shop_key}",
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/products/ai-link")
def ai_link(request: Request, url: str = Form()):
    user_id = get_user_id(request)
    if not user_id:
        return JSONResponse({"error": "Daxil olmalısınız"}, status_code=401)
    if not plans.has_feature(user_id, "ai_link"):
        return JSONResponse({"error": "Sizin paketdə AI link/şəkil oxuma bağlıdır."}, status_code=403)
    if too_many_attempts(f"ailink:{user_id}", limit=10, window=60):
        return JSONResponse({"error": "Çox tez-tez sorğu göndərirsiniz. Bir az gözləyin."}, status_code=429)

    url = url.strip()
    if not url or not _is_safe_public_url(url):
        return JSONResponse({"error": "Yanlış və ya icazəsiz link"}, status_code=400)
    if not plans.try_use(user_id, "ai_imports_monthly"):
        return JSONResponse({"error": "Bu ayın AI link/şəkil oxuma limiti dolub."}, status_code=429)
    try:
        result = read_product_link(url)
        if result.get("error"):
            plans.give_back(user_id, "ai_imports_monthly")
    except Exception as error:
        plans.give_back(user_id, "ai_imports_monthly")
        print("AI link xətası:", type(error).__name__, error)
        return JSONResponse({"error": "Link oxunarkən xəta baş verdi. Əl ilə doldurun."}, status_code=500)
    return JSONResponse(result)


@router.post("/products/ai-image")
async def ai_image(request: Request, screenshot: UploadFile = File(...)):
    user_id = await run_in_threadpool(get_user_id, request)
    if not user_id:
        return JSONResponse({"error": "Daxil olmalısınız"}, status_code=401)
    if not await run_in_threadpool(plans.has_feature, user_id, "ai_link"):
        return JSONResponse({"error": "Sizin paketdə AI link/şəkil oxuma bağlıdır."}, status_code=403)
    if too_many_attempts(f"aiimg:{user_id}", limit=10, window=60):
        return JSONResponse({"error": "Çox tez-tez sorğu göndərirsiniz. Bir az gözləyin."}, status_code=429)

    data = await screenshot.read(MAX_SCREENSHOT_BYTES + 1)
    if not data:
        return JSONResponse({"error": "Şəkil boşdur"}, status_code=400)
    if len(data) > MAX_SCREENSHOT_BYTES:
        return JSONResponse({"error": "Şəkil 10 MB-dan böyükdür"}, status_code=400)
    if not await run_in_threadpool(plans.try_use, user_id, "ai_imports_monthly"):
        return JSONResponse({"error": "Bu ayın AI link/şəkil oxuma limiti dolub."}, status_code=429)
    try:
        result = await run_in_threadpool(read_product_screenshot, data)
        if result.get("error"):
            await run_in_threadpool(plans.give_back, user_id, "ai_imports_monthly")
    except Exception as error:
        await run_in_threadpool(plans.give_back, user_id, "ai_imports_monthly")
        print("AI şəkil xətası:", type(error).__name__, error)
        return JSONResponse({"error": "Şəkil oxunarkən xəta baş verdi. Əl ilə doldurun."}, status_code=500)
    return JSONResponse(result)


def _is_uuid(val: str) -> bool:
    try:
        uuid.UUID(str(val))
        return True
    except (ValueError, TypeError):
        return False


def _render_public_shop(request: Request, shop_key: str):
    try:
        seller = get_user_by_slug(shop_key)
        if not seller and _is_uuid(shop_key):
            seller = get_user_public(shop_key)
        products = get_products(seller["id"]) if seller else []
    except Exception as error:
        print("Mağaza oxunmadı:", type(error).__name__)
        seller = None
        products = []

    if not seller:
        return templates.TemplateResponse(
            request=request,
            name="user_products.html",
            context={
                "seller": None, "products": [], "categories": [],
                "category_tree": CATEGORY_TREE, "whatsapp": "",
                "shop_url_full": "", "og_image": "",
            },
            status_code=404,
        )

    for p in products:
        p["category"] = normalize_category(p.get("category") or "")
    categories = sorted({(p.get("category") or "Digər") for p in products})
    whatsapp = _whatsapp_digits(seller.get("phone") or "")
    base = (SITE_BASE_URL or str(request.base_url)).rstrip("/")
    slug = seller.get("shop_slug") or seller["id"]
    shop_url_full = f"{base}/shop/{slug}"

    og_image = ""
    if products:
        img = (products[0].get("image_url") or "").strip()
        if img:
            og_image = img if img.startswith(("http://", "https://")) else (base + img if img.startswith("/") else base + "/" + img)

    response = templates.TemplateResponse(
        request=request,
        name="user_products.html",
        context={
            "seller": seller,
            "products": products,
            "categories": categories,
            "category_tree": CATEGORY_TREE,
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