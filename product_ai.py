"""Məhsul linkini oxuyub AI ilə məlumat çıxarır: ad, qiymət, açıqlama (AZ), şəkil, kateqoriya."""
import base64
import ipaddress
import json
import math
import re
import socket
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from curl_cffi import requests as curl_requests
from langchain_core.messages import HumanMessage, SystemMessage

from categories import category_prompt_list, normalize_category
from config import ai_model_chain, build_llm, extract_ai_text, is_retryable_ai_error

MAX_HTML_BYTES = 4 * 1024 * 1024  # 4 MB limit (OOM qoruması)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "az,tr;q=0.9,en;q=0.8",
}

PROMPT = (
    "Sən məhsul səhifəsindən məlumat çıxaran köməkçisən. Səhifə hansı dildə olsa da, "
    "nəticəni YALNIZ JSON kimi qaytar, başqa heç nə yazma:\n"
    '{"title": "...", "description": "...", "price": 123.45, "currency": "...", '
    '"image_url": "...", "category": "..."}\n'
    "QAYDALAR:\n"
    "1. DİL: title, description və category MÜTLƏQ Azərbaycan dilində olmalıdır.\n"
    "2. SAYT ADI QADAĞANDIR: title, description, category-də Trendyol, Temu, Amazon, "
    "AliExpress və s. adlarını YAZMA.\n"
    "3. BAŞLIQ: əvvəl 'js_title:' və ya 'og:title:' və ya 'title_tag:' varsa götür. "
    "Yoxdursa 'url_slug_title:' sətrini götür və təbii Azərbaycanca məhsul adına çevir "
    "(məs. '2025 full touch smartwatch for men and women wireless calling...' → "
    "'2025 tam toxunmatik ağıllı saat, simsiz zəng funksiyalı').\n"
    "4. AÇIQLAMA: MÜTLƏQ doldur. Mənbələr:\n"
    "   a) 'js_description:' / 'description:' varsa tərcümə et.\n"
    "   b) Yoxdursa, 'url_slug_title:' və ya başlıqdakı xüsusiyyətlərdən 2-5 cümləlik "
    "təbii Azərbaycanca təsvir qur (material, funksiya, ölçü, rəng və s.). "
    "Məsələn: 'Simsiz zəng, LED işıqlandırma, USB şarj və ərinti korpuslu ağıllı saat.'\n"
    "   c) HEÇ VAXT 'məlumat yoxdur' yazma — başlıqdan qur.\n"
    "5. QİYMƏT: 'js_price:' varsa onu götür. Yoxdursa 'url_price_hint:' və ya "
    "'url_price_hint_raw:' sətrinə bax. Məsələn, raw=1207 və hint=12.07 varsa, "
    "12.07 götür. Yalnız rəqəm (nöqtə ilə). Valyuta 'url_currency_hint:' varsa onu yaz.\n"
    "6. ŞƏKİL: 'image_candidate_1:' ən yaxşısıdır. Tam URL (https://...) qaytar.\n"
    "7. KATEQORİYA: YALNIZ bu siyahıdan ən uyğun birini seç (özündən ad uydurma):\n" + category_prompt_list() + "\n"
    "8. Tapılmayan sahəni boş qoy, amma title və description 3-4-cü qaydalara görə həmişə dolu olsun."
)

PRICE_KEYS = (
    "price", "salePrice", "sellingPrice", "discountedPrice",
    "regularPrice", "currentPrice", "lowPrice", "minOnSalePrice", "marketPrice",
)

ALIASES = {
    "title": ("title", "name", "ad", "baslik", "başlık", "product_name"),
    "description": ("description", "desc", "aciklama", "açıqlama", "aciqlama"),
    "price": ("price", "fiyat", "qiymet", "qiymət", "amount"),
    "currency": ("currency", "valyuta", "para_birimi"),
    "image_url": ("image_url", "image", "img", "resim", "şəkil", "sekil", "imageurl"),
    "category": ("category", "kateqoriya", "kategori", "cat"),
}

IMAGE_EXT_RE = re.compile(r'\.(?:jpe?g|png|webp|gif|avif)(?:[?#]|$)', re.IGNORECASE)
IMAGE_URL_RE = re.compile(
    r'https?://[^\s"\'<>\\]+?\.(?:jpe?g|png|webp|gif|avif)(?:[?#][^\s"\'<>\\]*)?',
    re.IGNORECASE,
)
BAD_IMAGE_MARKERS = (
    "logo", "icon", "sprite", "pixel", "spacer", "blank",
    "loading", "placeholder", "1x1", "transparent", "favicon",
    "avatar", "button", "badge", "qrcode", "qr-code",
)
CDN_HOST_HINTS = ("img", "cdn", "static", "content", "media", "pic", "photo", "image")
PRODUCT_PATH_HINTS = ("product", "goods", "item", "main", "cover", "gallery", "thumb", "fancy")


# ---------- HTTP ----------

def _is_public_url(url: str) -> bool:
    """Server öz daxili şəbəkəsinə (localhost, 192.168.x.x və s.) sorğu göndərməsin."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        if parsed.username or parsed.password:
            return False
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443)
        if not addresses:
            return False
        for a in addresses:
            ip = ipaddress.ip_address(a[4][0].split("%")[0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            if not ip.is_global:
                return False
        return True
    except (ValueError, OSError):
        return False


def _get_checked(get, url: str, **kwargs):
    """Yönləndirmələri bir-bir izləyir və hər ünvanı yoxlayır. (cavab, son ünvan) qaytarır."""
    for _ in range(6):
        if not _is_public_url(url):
            raise RuntimeError("Bu ünvana icazə verilmir")
        response = get(url, **kwargs)
        location = response.headers.get("location")
        if response.status_code not in (301, 302, 303, 307, 308) or not location:
            return response, url
        if hasattr(response, "close"):
            response.close()
        url = urljoin(url, location)
    raise RuntimeError("Həddindən çox yönləndirmə")


def _read_limited_text(response, max_bytes: int = MAX_HTML_BYTES) -> str:
    """Cavab həcmini max_bytes ilə məhdudlaşdıraraq oxuyur (OOM qoruması)."""
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        if len(content) > max_bytes:
            content = content[:max_bytes]
        enc = getattr(response, "encoding", None) or "utf-8"
        return content.decode(enc, errors="ignore")
    text = response.text or ""
    return text[:max_bytes]


def _fetch_html(url: str) -> tuple[str, str]:
    challenge_markers = (
        "cf-browser-verification", "challenge-platform",
        "please complete the security check", "just a moment",
        "enable javascript and cookies", "captcha", "checking your browser",
    )
    try:
        with curl_requests.Session(impersonate="chrome131") as session:
            session.headers.update(HEADERS)
            response, final_url = _get_checked(session.get, url, timeout=20, allow_redirects=False)
            text = _read_limited_text(response)
            low = text.lower()
            looks_like_challenge = any(m in low for m in challenge_markers)
            print(f"curl_cffi: status={response.status_code} len={len(text)} "
                  f"challenge={looks_like_challenge}")
            if response.status_code == 200 and len(text) > 5000 and not looks_like_challenge:
                return text, final_url
    except Exception as error:
        print("curl_cffi xətası:", type(error).__name__, error)

    try:
        with httpx.Client(timeout=15, follow_redirects=False, headers=HEADERS) as client:
            current = url
            for _ in range(6):
                if not _is_public_url(current):
                    raise RuntimeError("Bu ünvana icazə verilmir")
                with client.stream("GET", current) as response:
                    location = response.headers.get("location")
                    if response.status_code in (301, 302, 303, 307, 308) and location:
                        current = urljoin(current, location)
                        continue
                    chunks = []
                    total = 0
                    for chunk in response.iter_bytes(65536):
                        total += len(chunk)
                        chunks.append(chunk)
                        if total >= MAX_HTML_BYTES:
                            break
                    raw = b"".join(chunks)[:MAX_HTML_BYTES]
                    enc = response.encoding or "utf-8"
                    text = raw.decode(enc, errors="ignore")
                    low = text.lower()
                    looks_like_challenge = any(m in low for m in challenge_markers)
                    print(f"httpx fallback: status={response.status_code} len={len(text)} "
                          f"challenge={looks_like_challenge}")
                    if response.status_code == 200 and len(text) > 5000 and not looks_like_challenge:
                        return text, current
                    break
    except Exception as error:
        print("httpx fallback xətası:", type(error).__name__, error)

    raise RuntimeError("Səhifəni açmaq mümkün olmadı")


# ---------- Qiymət ----------

def _to_price(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return round(f, 2) if math.isfinite(f) and f >= 0 else None

    s = re.sub(r"[^0-9.,]", "", str(value).strip())
    if not s:
        return None

    if "." in s and "," in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and 1 <= len(parts[1]) <= 2:
            s = parts[0] + "." + parts[1]
        else:
            s = s.replace(",", "")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    elif s.count(".") == 1:
        whole, frac = s.split(".")
        if len(frac) == 3 and whole.isdigit():
            s = whole + frac

    try:
        number = float(s)
    except ValueError:
        return None
    return round(number, 2) if math.isfinite(number) and number >= 0 else None


def _find_prices_in_html(html: str) -> list[str]:
    found = []
    for key in PRICE_KEYS:
        for match in re.finditer(r'"%s"\s*:\s*"?([0-9][0-9.,]*)"?' % key, html):
            found.append(match.group(1))
    for match in re.finditer(r'"price"\s*:\s*\{[^{}]*?"value"\s*:\s*"?([0-9][0-9.,]*)"?', html):
        found.append(match.group(1))
    seen, out = set(), []
    for item in found:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out[:10]


# ---------- URL hints (slug title + base64 price) ----------

def _extract_url_hints(url: str) -> dict:
    hints = {"slug_title": "", "price_raw": None, "price": None, "currency": ""}
    try:
        parsed = urlsplit(url)
        segment = parsed.path.rstrip("/").split("/")[-1]
        segment = re.sub(r"\.html?$", "", segment, flags=re.I)
        segment = re.sub(r"-g-\d+$", "", segment, flags=re.I)
        segment = re.sub(r"[-_]+", " ", segment).strip()
        if len(segment) >= 3:
            hints["slug_title"] = segment[:300]

        low_path = parsed.path.lower()
        if "/az-en/" in low_path or "/az/" in low_path:
            hints["currency"] = "AZN"
        elif "/tr-" in low_path or "/tr/" in low_path:
            hints["currency"] = "TRY"
        elif "/us-" in low_path or "/en-" in low_path:
            hints["currency"] = "USD"

        for key, value in parse_qsl(parsed.query, keep_blank_values=False):
            kl = key.lower()
            if kl in ("_oak_rec_ext_1", "price", "minprice", "sale_price"):
                decoded = unquote(value).strip()
                b64 = decoded + "=" * (-len(decoded) % 4)
                try:
                    raw = base64.b64decode(b64).decode("utf-8", errors="ignore").strip()
                    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
                        hints["price_raw"] = raw
                        if "." not in raw and int(raw) >= 100:
                            hints["price"] = round(int(raw) / 100, 2)
                        else:
                            hints["price"] = float(raw)
                        break
                except Exception:
                    pass
                if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", decoded):
                    hints["price_raw"] = decoded
                    hints["price"] = float(decoded)
                    break
    except Exception:
        pass
    return hints


# ---------- JS state (Temu/AliExpress və s.) ----------

def _read_value_after_key(window: str):
    m = re.search(r'[\\\s"\']*:', window)
    if not m:
        return None
    rest = window[m.end():].lstrip()
    while rest.startswith("\\"):
        rest = rest[1:].lstrip()
    if not rest:
        return None

    if rest.startswith('\\"') or rest.startswith("\\'"):
        delim = rest[:2]
        rest = rest[2:]
        end = rest.find(delim)
        if end != -1:
            return rest[:end]
    elif rest[:1] in ('"', "'"):
        quote = rest[0]
        rest = rest[1:]
        end = rest.find(quote)
        if end != -1:
            return rest[:end]

    num = re.match(r"([0-9][0-9.,]*)", rest)
    if num:
        return num.group(1)
    return None


def _find_js_string(html: str, keys, max_len=500) -> str:
    for key in keys:
        pattern = r'(?<![A-Za-z0-9_])' + re.escape(key) + r'(?![A-Za-z0-9_])'
        for match in re.finditer(pattern, html, re.IGNORECASE):
            window = html[match.end():match.end() + max_len + 200]
            value = _read_value_after_key(window)
            if value:
                value = (value.replace('\\"', '"').replace("\\'", "'")
                         .replace("\\/", "/").replace("\\n", " ")
                         .replace("\\t", " ").replace("\\r", " "))
                value = re.sub(r"\\u([0-9a-fA-F]{4})",
                               lambda m: chr(int(m.group(1), 16)), value)
                value = re.sub(r"<[^>]+>", " ", value)
                value = re.sub(r"\s+", " ", value).strip()
                if len(value) > 3:
                    return value[:max_len]
    return ""


def _extract_js_fields(html: str) -> dict:
    out = {"title": "", "description": "", "price": None, "currency": ""}
    out["title"] = _find_js_string(html, [
        "goodsName", "goods_name", "goodsTitle", "goods_title",
        "productName", "product_name", "item_name",
        "shortTitle", "displayTitle", "seoTitle", "shareTitle",
    ])
    out["description"] = _find_js_string(html, [
        "goodsDesc", "goods_desc", "goodsDescText", "goods_desc_text",
        "productDesc", "description", "desc",
        "sellingPoints", "sellPoints", "sell_points",
        "bullet_points", "feature_list", "goodsDetail", "detail_desc",
        "seoDesc", "metaDesc",
    ], max_len=2000)
    price_text = _find_js_string(html, [
        "minOnSalePrice", "marketPrice", "salePrice", "goodsPrice",
        "skuPrice", "minPrice", "price", "priceInfo",
    ], max_len=30)
    out["price"] = _to_price(price_text) if price_text else None
    out["currency"] = _find_js_string(html, [
        "currency", "priceCurrency", "currencyCode",
    ], max_len=10)
    return out


# ---------- JSON-LD ----------

def _walk_products(node):
    if isinstance(node, dict):
        node_type = node.get("@type")
        types = node_type if isinstance(node_type, list) else [node_type]
        if any(str(t).lower() == "product" for t in types if t):
            yield node
        for value in node.values():
            yield from _walk_products(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_products(item)


def _walk_products_from_soup(soup):
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except Exception:
            continue
        yield from _walk_products(data)


# ---------- Şəkil namizədləri ----------

def _is_bad_image_url(url: str) -> bool:
    if not url:
        return True
    low = url.lower()
    if low.startswith(("data:", "blob:")):
        return True
    if not IMAGE_EXT_RE.search(low):
        return True
    return any(marker in low for marker in BAD_IMAGE_MARKERS)

def _canonical_image_key(url: str) -> str:
    """Eyni şəklin fərqli query-lərlə gələn versiyalarını eyni açar kimi görür."""
    try:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        path = p.path.rstrip("/").lower()
        return f"{host}{path}"
    except Exception:
        return (url or "").lower()

def _collect_image_candidates(soup, base_url: str, title: str = "", raw_html: str = "") -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()

    def add(url):
        if not url:
            return
        url = str(url).strip().strip('"\'')
        if url.startswith("//"):
            url = "https:" + url
        elif not url.startswith(("http://", "https://")):
            url = urljoin(base_url, url)
        if url in seen or _is_bad_image_url(url):
            return
        seen.add(url)
        candidates.append(url)

    try:
        parsed = urlsplit(base_url)
        for key, value in parse_qsl(parsed.query, keep_blank_values=False):
            kl = key.lower()
            if any(k in kl for k in ("image", "img", "gallery", "photo", "pic", "thumb", "cover")):
                decoded = unquote(value)
                if decoded.startswith(("http://", "https://", "//")):
                    add(decoded)
    except Exception:
        pass

    for prop in ("og:image", "og:image:secure_url", "og:image:url",
                 "twitter:image", "twitter:image:src"):
        tag = (soup.find("meta", attrs={"property": prop})
               or soup.find("meta", attrs={"name": prop}))
        if tag and tag.get("content"):
            add(tag["content"].strip())

    link = soup.find("link", rel="image_src")
    if link and link.get("href"):
        add(link["href"].strip())

    for prod in _walk_products_from_soup(soup):
        imgs = prod.get("image")
        items = imgs if isinstance(imgs, list) else ([imgs] if imgs else [])
        for im in items:
            if isinstance(im, dict):
                url = im.get("url") or im.get("contentUrl") or ""
            else:
                url = str(im or "")
            add(url)

    for source in soup.find_all("source", srcset=True):
        for part in source["srcset"].split(","):
            url = part.strip().split(" ")[0].strip()
            add(url)

    img_scored = []
    title_words = [w for w in (title or "").lower().split() if len(w) > 2]
    for img in soup.find_all("img"):
        src = (img.get("src") or img.get("data-src") or img.get("data-lazy-src")
               or img.get("data-lazy") or img.get("data-original")
               or img.get("data-old-hires") or "").strip()
        dyn = img.get("data-a-dynamic-image")
        if dyn:
            try:
                for key in json.loads(dyn).keys():
                    add(key)
            except Exception:
                pass
        if src:
            alt = (img.get("alt") or "").lower()
            score = sum(10 for w in title_words if w in alt)
            img_scored.append((score, src))
        srcset = img.get("srcset")
        if srcset:
            for part in srcset.split(","):
                url = part.strip().split(" ")[0].strip()
                add(url)
    img_scored.sort(key=lambda x: x[0], reverse=True)
    for _, src in img_scored:
        add(src)

    scan_text = raw_html if raw_html else str(soup)
    regex_found = []
    for match in IMAGE_URL_RE.finditer(scan_text):
        url = match.group(0)
        if _is_bad_image_url(url):
            continue
        low = url.lower()
        score = 0
        if any(h in low for h in CDN_HOST_HINTS):
            score += 5
        if any(h in low for h in PRODUCT_PATH_HINTS):
            score += 15
        regex_found.append((score, url))
    regex_found.sort(key=lambda x: x[0], reverse=True)
    for _, url in regex_found[:30]:
        add(url)

    def _score(url: str) -> int:
        low = url.lower()
        score = 0
        if any(h in low for h in PRODUCT_PATH_HINTS):
            score += 20
        if "/upload_aimg" in low or "tree-selector" in low:
            score -= 30
        if low.startswith(("https://aimg.", "http://aimg.")):
            score -= 25
        if "/web/" in low and "/product/" not in low:
            score -= 20
        if "?" in url:
            score -= 1
        return score

    candidates.sort(key=_score, reverse=True)
    good = [c for c in candidates if _score(c) > 0]
    if good:
        candidates = good[:12]

    deduped = []
    seen_keys = set()
    for url in candidates:
        key = _canonical_image_key(url)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(url)
    return deduped


# ---------- Fallback extract ----------

def _direct_extract(
    html: str,
    base_url: str,
    soup=None,
    hints: dict | None = None,
    prices: list[str] | None = None,
    images: list[str] | None = None,
) -> dict:
    if soup is None:
        soup = BeautifulSoup(html, "html.parser")
    if hints is None:
        hints = _extract_url_hints(base_url)
    if prices is None:
        prices = _find_prices_in_html(html)
    out = {"title": "", "description": "", "price": None,
           "currency": "", "image_url": "", "category": "", "images": []}

    for prod in _walk_products_from_soup(soup):
        if prod.get("name") and not out["title"]:
            out["title"] = str(prod["name"])
        if prod.get("description") and not out["description"]:
            out["description"] = str(prod["description"])
        offers = prod.get("offers")
        if offers and out["price"] is None:
            offer_list = offers if isinstance(offers, list) else [offers]
            for offer in offer_list:
                if not isinstance(offer, dict):
                    continue
                spec = offer.get("priceSpecification") or {}
                price = offer.get("price") or offer.get("lowPrice") or spec.get("price")
                if price is not None:
                    parsed = _to_price(price)
                    if parsed is not None:
                        out["price"] = parsed
                        currency = offer.get("priceCurrency") or spec.get("priceCurrency")
                        if currency:
                            out["currency"] = str(currency)
                        break

    if not out["title"]:
        for attr, key in (("property", "og:title"), ("name", "twitter:title")):
            tag = soup.find("meta", attrs={attr: key})
            if tag and tag.get("content"):
                out["title"] = tag["content"].strip()
                break
    if not out["title"] and soup.title and soup.title.string:
        out["title"] = soup.title.string.strip()

    if not out["description"]:
        tag = (soup.find("meta", attrs={"property": "og:description"})
               or soup.find("meta", attrs={"name": "description"}))
        if tag and tag.get("content"):
            out["description"] = tag["content"].strip()

    if out["price"] is None:
        for attr, key in (("property", "product:price:amount"),
                          ("property", "og:price:amount"),
                          ("name", "product:price:amount")):
            tag = soup.find("meta", attrs={attr: key})
            if tag and tag.get("content"):
                parsed = _to_price(tag["content"])
                if parsed is not None:
                    out["price"] = parsed
                    break

    if not out["currency"]:
        for key in ("product:price:currency", "og:price:currency"):
            tag = soup.find("meta", attrs={"property": key})
            if tag and tag.get("content"):
                out["currency"] = tag["content"].strip()
                break

    if out["price"] is None:
        for value in prices:
            parsed = _to_price(value)
            if parsed is not None and parsed > 0:
                out["price"] = parsed
                break

    # URL hints fallback
    if out["price"] is None and hints["price"] is not None:
        out["price"] = hints["price"]
    if not out["currency"] and hints["currency"]:
        out["currency"] = hints["currency"]
    if not out["title"] and hints["slug_title"]:
        out["title"] = hints["slug_title"]

    if images is None:
        images = _collect_image_candidates(soup, base_url, title=out["title"], raw_html=html)
    if images:
        out["image_url"] = images[0]
        out["images"] = images[:5]

    out["title"] = out["title"][:200]
    out["description"] = out["description"][:2000]
    out["image_url"] = out["image_url"][:1000]
    out["currency"] = out["currency"][:10]
    return out


# ---------- AI context ----------

def _extract_context(
    html: str,
    base_url: str,
    soup=None,
    hints: dict | None = None,
    prices: list[str] | None = None,
    images: list[str] | None = None,
) -> str:
    if soup is None:
        soup = BeautifulSoup(html, "html.parser")
    if hints is None:
        hints = _extract_url_hints(base_url)
    if prices is None:
        prices = _find_prices_in_html(html)
    parts = []

    # URL-dən gələn məlumatlar — ən öndə!
    if hints["slug_title"]:
        parts.append("url_slug_title: " + hints["slug_title"])
    if hints["price_raw"] is not None:
        parts.append(f"url_price_hint_raw: {hints['price_raw']}")
    if hints["price"] is not None:
        parts.append(f"url_price_hint: {hints['price']}")
    if hints["currency"]:
        parts.append("url_currency_hint: " + hints["currency"])

    if soup.title and soup.title.string:
        parts.append("title_tag: " + soup.title.string.strip()[:200])

    for prop in ("og:title", "og:description", "og:image",
                 "twitter:title", "twitter:description", "twitter:image",
                 "product:price:amount", "product:price:currency",
                 "og:price:amount", "og:price:currency"):
        tag = (soup.find("meta", attrs={"property": prop})
               or soup.find("meta", attrs={"name": prop}))
        if tag and tag.get("content"):
            content = tag["content"].strip()
            if prop in ("og:image", "twitter:image"):
                content = urljoin(base_url, content)
            parts.append(f"{prop}: {content}")

    js = _extract_js_fields(html)
    if js["title"]:
        parts.append(f"js_title: {js['title']}")
    if js["description"]:
        parts.append(f"js_description: {js['description']}")
    if js["price"] is not None:
        parts.append(f"js_price: {js['price']}")
    if js["currency"]:
        parts.append(f"js_currency: {js['currency']}")

    if images is None:
        images = _collect_image_candidates(soup, base_url,
                                           title=parts[0] if parts else "", raw_html=html)
    if images:
        print(f"Şəkil namizədləri: {len(images)} (ilk: {images[0][:80]})")
        for i, img_url in enumerate(images[:8], 1):
            parts.append(f"image_candidate_{i}: {img_url}")
    else:
        print("Şəkil namizədi tapılmadı!")

    for script in soup.find_all("script", type="application/ld+json")[:5]:
        try:
            data = json.loads(script.string or "")
            parts.append("json-ld: " + json.dumps(data, ensure_ascii=False)[:2000])
        except Exception:
            pass

    if prices:
        parts.append("found_prices: " + ", ".join(prices))

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    parts.append("page_text: " + text[:1500])

    return "\n".join(parts)[:6000]


# ---------- AI ----------

def _parse_json(raw: str):
    raw = raw.strip()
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


def _normalize_ai_data(data: dict, base_url: str) -> dict:
    normalized = {}
    for key, value in (data or {}).items():
        normalized[str(key).strip().lower().replace("-", "_").replace(" ", "_")] = value

    out = {"title": "", "description": "", "price": None,
           "currency": "", "image_url": "", "category": ""}
    for target, aliases in ALIASES.items():
        for alias in aliases:
            if alias in normalized and normalized[alias] not in (None, ""):
                out[target] = normalized[alias]
                break

    out["title"] = str(out["title"] or "").strip()[:200]
    out["description"] = str(out["description"] or "").strip()[:2000]
    out["currency"] = str(out["currency"] or "").strip()[:10]
    out["category"] = normalize_category(str(out["category"] or ""))

    image_raw = out["image_url"]
    image = ""
    if isinstance(image_raw, list) and image_raw:
        first = image_raw[0]
        image = (first.get("url") or first.get("contentUrl") or "") if isinstance(first, dict) else str(first or "")
    elif isinstance(image_raw, dict):
        image = image_raw.get("url") or image_raw.get("contentUrl") or ""
    else:
        image = str(image_raw or "")
    image = image.strip()
    if image:
        if image.lower().startswith(("data:", "blob:", "javascript:", "vbscript:")):
            image = ""
        elif image.startswith("//"):
            image = "https:" + image
        elif not image.lower().startswith(("http://", "https://")):
            image = urljoin(base_url, image)
        if not image.lower().startswith(("http://", "https://")):
            image = ""
    out["image_url"] = image[:1000]

    out["price"] = _to_price(out["price"])
    return out


def _invoke_model(messages: list):
    last_error = None
    # Link oxumada sürətli cavab üçün maksimum 2 model yoxla və timeout-u qısa tut
    for model_name in ai_model_chain(prefer_fast=True)[:2]:
        try:
            print(f"AI link çağırılır: {model_name}")
            return build_llm(model_name=model_name, temperature=0, timeout=15, max_retries=0).invoke(messages)
        except Exception as error:
            print("AI model keçidi:", model_name, type(error).__name__, str(error)[:120])
            if not is_retryable_ai_error(error):
                raise
            last_error = error
    raise last_error


def _llm_extract(context: str, base_url: str) -> dict | None:
    try:
        reply = _invoke_model([SystemMessage(content=PROMPT), HumanMessage(content=context)])
    except Exception as error:
        print("AI link oxuma xətası:", type(error).__name__, error)
        return None

    raw = extract_ai_text(reply.content).strip()
    if not raw:
        print("AI boş cavab qaytardı")
        return None

    data = _parse_json(raw)
    if data is None:
        print("AI JSON oxunmadı. Cavab:", raw[:400])
        return None

    result = _normalize_ai_data(data, base_url)
    print(
        "AI nəticə:",
        "title=" + (result["title"][:40] or "(boş)"),
        "| desc=" + (result["description"][:40] or "(boş)"),
        "| image=" + (result["image_url"][:60] or "(boş)"),
        "| price=" + str(result["price"]),
    )
    return result


# ---------- Merge ----------

def _merge(primary: dict | None, fallback: dict | None) -> dict:
    result = {}
    for key in ("title", "description", "category"):
        result[key] = str((primary or {}).get(key) or "").strip()

    primary_img = str((primary or {}).get("image_url") or "").strip()
    fallback_imgs = (fallback or {}).get("images") or []

    merged_images: list[str] = []
    seen_keys: set[str] = set()

    def _add(u: str):
        if not u:
            return
        key = _canonical_image_key(u)
        if key in seen_keys:
            return
        seen_keys.add(key)
        merged_images.append(u)

    if primary_img:
        _add(primary_img)
    for u in fallback_imgs:
        if len(merged_images) >= 5:
            break
        _add(u)

    result["images"] = merged_images
    result["image_url"] = merged_images[0] if merged_images else ""

    price = (primary or {}).get("price")
    if price is None:
        price = (fallback or {}).get("price")
    result["price"] = price

    currency = (primary or {}).get("currency") or (fallback or {}).get("currency") or ""
    result["currency"] = str(currency).strip()[:10]
    return result


# ---------- Entry ----------

def read_product_link(url: str) -> dict:
    url = (url or "").strip()
    if not url:
        return {"error": "Link boşdur"}
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url

    try:
        html, final_url = _fetch_html(url)
    except Exception as error:
        print("Fetch xətası:", type(error).__name__, error)
        return {"error": "Linki açmaq mümkün olmadı. Sayt botu blok edir — məlumatları əl ilə doldurun."}

    # HTML-i cəmi 1 dəfə parse edib nəticələri bölüşürük (~2x sürət artımı)
    soup = BeautifulSoup(html, "html.parser")
    hints = _extract_url_hints(final_url)
    prices = _find_prices_in_html(html)
    fallback = _direct_extract(html, final_url, soup=soup, hints=hints, prices=prices)
    images = fallback.get("images") or []
    context = _extract_context(html, final_url, soup=soup, hints=hints, prices=prices, images=images)
    ai_data = _llm_extract(context, final_url)
    merged = _merge(ai_data, fallback)
    if merged.get("image_url"):
        merged["images"] = [merged["image_url"]]
    else:
        merged["images"] = []
    if not any([
        merged["title"], merged["description"],
        merged["price"] is not None, merged["image_url"], merged["category"],
    ]):
        return {"error": "Linkdən məlumat çıxarılmadı. Səhifə JS ilə yüklənir və ya botu bloklayır — məlumatları əl ilə doldurun."}

    merged["source_url"] = url
    return merged