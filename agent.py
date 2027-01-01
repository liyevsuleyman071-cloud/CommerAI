"""AI agent: LangGraph + provayderdən asılı olmayan AI (config.build_llm).
Satıcı (linkdən məhsul əlavə etmə + şəkil/sənəd), mağaza və sosial DM üçün."""
import json
import math
import re
from contextvars import ContextVar
from functools import lru_cache

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

import plans
from categories import normalize_category
from config import AI_MODEL as MODEL
from config import AI_VISION_MODEL, ai_model_chain, build_llm, extract_ai_text, is_retryable_ai_error
from database import (
    create_order,
    create_product,
    create_seller_notification,
    get_products,
    get_user_product,
    get_user_public,
)
from posting import make_post_tools
from social_analyst import analyze_social_performance, find_seller_posts

OFFTOPIC_MARK = "__OFFTOPIC__"
MAX_HISTORY_ITEMS = 12

# sender_id keş açarında saxlanılmır — RAM-da hər satıcı/platforma üçün tək qrafik qurulur
_ACTIVE_SENDER_ID: ContextVar[str] = ContextVar("active_sender_id", default="")

SYSTEM_PROMPT = """
Sən Gelivy platformasının satıcı köməkçisi AI assistentsən. Azərbaycanca, qısa və aydın cavab ver. Markdown işarələrindən (**, #, `, -) istifadə etmə, sadə mətn yaz.

ALƏTLƏR:
1. search_my_products(query) — satıcının öz məhsullarında axtarış (maks 10).
2. count_my_products(category) — məhsulların sayı.
3. out_of_stock_products() — stokda olmayan məhsullar (maks 20).
4. get_store_info() — mağaza məlumatları.
5. read_link(url) — öz məhsul linkini və ya xarici məhsul linkini oxuyur.
6. save_product_to_store(title, price, category, description, image_url, extra_images_csv, in_stock) — satıcının təsdiqlədiyi məhsulu mağazaya əlavə edir.
7. web_search(query) — internetdə axtarış.
8. search_my_social_posts(query, platform, sort_by, days, limit) — satıcının öz video və postlarını dəqiq tapır.
9. social_media_analyst(question, platform, days) — hesablar üzrə performans analizi, top/zəif kontentlər, ideal saat və tövsiyələr.

LİNKDƏN MƏHSUL ƏLAVƏ ETMƏ:
- Satıcı bir və ya bir neçə məhsul linki verəndə əvvəlcə HƏR linki read_link(url) ilə tək-tək oxu.
- HEÇ VAXT satıcıdan soruşmadan və təsdiq almadan save_product_to_store çağırma!
- Hər oxunan məhsul üçün qısa yaz: adı, linkdən tapılan qiymət (və ya qiymət tapılmadı), kateqoriya. Sonra satıcıdan satış qiymətini, lazım olsa kateqoriya və stok vəziyyətini soruş.
- Bir neçə link varsa, hamısını nömrəli siyahı ilə göstər və ya tək-tək təsdiqləyərək əlavə et.
- Satıcı qiyməti və təsdiqi yazan kimi save_product_to_store çağır və yaradılan məhsul linkini (/p/...) ver.

PAYLAŞIM:
- schedule_post bir platforma üçündür: bir neçə platforma və ya vaxt varsa, ayrıca çağır. list_scheduled_posts və cancel_scheduled_post ilə növbəni idarə et.
- Vaxt və ya platforma deyilməyibsə, soruş. Mətn yoxdursa, qısa mətn təklif edib təsdiq istə.
- TikTok üçün hamıya açıq paylaşılacağını de və təsdiq al.
- Yalnız alət ok qaytaranda "növbəyə qoyuldu" de.

QAYDALAR:
- Alət adlarını istifadəçiyə göstərmə.
- Məhsulun qiyməti yoxdursa "qiymət göstərilməyib", stokda yoxdursa "stokda yoxdur" yaz.
- Sosial şəbəkə videoları, baxış, bəyənmə, şərh və analiz suallarında mütləq 8 və ya 9-cu aləti çağır, rəqəm uydurma.
- İstifadəçi şəkil və ya sənəd göndərərsə, diqqətlə incələ və suala əsaslanaraq cavab ver.
"""

BUYER_SYSTEM_PROMPT = """
Sən bu mağazanın alıcı köməkçisi AI assistentisən. Yalnız Azərbaycan dilində qısa, səmimi və dəqiq cavab ver. Markdown işarələrindən (**, #, `, -) istifadə etmə.

QAYDALAR:
- Məhsul, qiymət, kateqoriya, stok, çatdırılma, iş saatları və əlaqə suallarında əvvəlcə uyğun aləti çağır.
- Alıcı şəkil göndərərsə, şəkildəki məhsulu təsvir et və kataloqda uyğun məhsul varsa search_products ilə tapıb göstər.
- Yalnız alətlərdən gələn məlumatlara əsaslan; olmayan məhsul, qiymət və ya şərt uydurma.
- Alıcı sifariş vermək istəsə, məhsul adı və sayı, alıcının adı, telefon nömrəsi və çatdırılma ünvanını dəqiqləşdir. Telefon və məhsul məlum olan kimi save_order alətini çağır və sifarişin qeydə alındığını bildir.
- Kataloqda cavabı olmayan vacib sorğu/xüsusi istək olarsa leave_seller_note aləti ilə satıcıya qısa qeyd burax.
- Alət adlarını göstərmə.
"""

WEBHOOK_SYSTEM_PROMPT = """
Sən bu mağazanın sosial şəbəkə DM köməkçisisən. Alıcının mesajına Azərbaycan dilində çox qısa (1-3 cümlə), səmimi və birbaşa cavab ver. Markdown işarələrindən (**, #, `, -) istifadə etmə.

QAYDALAR:
- Məhsul, qiymət, stok və çatdırılma suallarında əvvəlcə uyğun aləti çağır.
- Alıcı DM-də şəkil göndərərsə, şəkildə nə olduğunu müəyyən edib mağazada uyğun məhsulu search_products ilə axtar.
- Yalnız alətlərdən gələn məlumatlara əsaslan; uydurma.
- Alıcı sifariş vermək istəsə, məhsul + say + ad + telefon + ünvanı soruş. Məhsul və telefon məlum olan kimi save_order alətini çağırıb sifarişin satıcıya göndərildiyini bildir.
- Kataloqda olmayan xüsusi istək və ya sual olarsa leave_seller_note aləti ilə satıcıya qısa qeyd yaz və satıcının əlaqə saxlayacağını bildir.
- Alət adlarını göstərmə.
"""


def _product_brief(p: dict, base_url: str) -> dict:
    pid = p.get("id")
    return {
        "id": pid,
        "title": p.get("title") or "",
        "price": p.get("price"),
        "category": p.get("category") or "Digər",
        "in_stock": bool(p.get("in_stock", True)),
        "url": f"{base_url}/p/{pid}",
    }


def _model_chain(has_images: bool = False, prefer_fast: bool = False) -> list[str]:
    base = ai_model_chain(prefer_fast=prefer_fast)
    if has_images and AI_VISION_MODEL:
        return list(dict.fromkeys([AI_VISION_MODEL, *base]))
    return base


def _human_message(text: str, images: list[str] | None = None) -> HumanMessage:
    clean_imgs = [u for u in (images or []) if isinstance(u, str) and u.strip()]
    if not clean_imgs:
        return HumanMessage(content=text)
    blocks: list[dict] = [{"type": "text", "text": text or "Bu şəklə baxıb kömək et."}]
    for url in clean_imgs[:3]:
        blocks.append({"type": "image_url", "image_url": {"url": url.strip()}})
    return HumanMessage(content=blocks)


def make_tools(user_id: str, base_url: str):
    """Satıcı alətləri."""

    @tool
    def search_my_products(query: str) -> str:
        """Satıcının öz məhsullarında ad, açıqlama və kateqoriya üzrə axtarış edir. maks 10 nəticə."""
        q = (query or "").strip().lower()
        try:
            products = get_products(user_id, limit=1000)
        except Exception as e:
            return json.dumps({"error": f"Məhsullar oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        matches = products[:10] if not q else [
            p for p in products
            if q in (p.get("title") or "").lower()
            or q in (p.get("description") or "").lower()
            or q in (p.get("category") or "").lower()
        ]
        return json.dumps(
            {"query": query, "count": len(matches), "items": [_product_brief(p, base_url) for p in matches[:10]]},
            ensure_ascii=False,
        )

    @tool
    def count_my_products(category: str = "") -> str:
        """Satıcının məhsullarının sayını qaytarır."""
        try:
            products = get_products(user_id, limit=1000)
        except Exception as e:
            return json.dumps({"error": f"Məhsullar oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        by_cat = {}
        for p in products:
            c = p.get("category") or "Digər"
            by_cat[c] = by_cat.get(c, 0) + 1
        result = {"total": len(products), "by_category": by_cat}
        cat = (category or "").strip()
        if cat:
            result["requested_category"] = {
                "name": cat,
                "count": sum(1 for p in products if cat.lower() in (p.get("category") or "Digər").lower()),
            }
        return json.dumps(result, ensure_ascii=False)

    @tool
    def out_of_stock_products() -> str:
        """Stokda olmayan məhsulların siyahısını qaytarır. maks 20 nəticə."""
        try:
            products = get_products(user_id, limit=1000)
        except Exception as e:
            return json.dumps({"error": f"Məhsullar oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        missing = [p for p in products if not p.get("in_stock", True)]
        return json.dumps(
            {"count": len(missing), "items": [_product_brief(p, base_url) for p in missing[:20]]},
            ensure_ascii=False,
        )

    @tool
    def get_store_info() -> str:
        """Satıcının mağaza məlumatlarını qaytarır."""
        try:
            user = get_user_public(user_id)
        except Exception as e:
            return json.dumps({"error": f"Mağaza oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        if not user:
            return json.dumps({"error": "Mağaza məlumatı tapılmadı."}, ensure_ascii=False)
        try:
            products = get_products(user_id, limit=1000)
            products_count = len(products)
        except Exception as e:
            print("get_store_info məhsul sayı xətası:", type(e).__name__)
            products_count = None
        slug = user.get("shop_slug") or user_id
        return json.dumps(
            {
                "owner_name": user.get("name") or "",
                "shop_name": user.get("shop_name") or "",
                "phone": user.get("phone") or "",
                "shop_slug": slug,
                "shop_url": f"{base_url}/shop/{slug}",
                "bio": user.get("bio") or "",
                "delivery_info": user.get("delivery_info") or "",
                "work_hours": user.get("work_hours") or "",
                "telegram_url": user.get("telegram_url") or "",
                "products_count": products_count,
            },
            ensure_ascii=False,
        )

    @tool
    def read_link(url: str) -> str:
        """Öz məhsulunun /p/{id} linkini və ya xarici sayt linkini oxuyur."""
        url = (url or "").strip()
        if not url:
            return json.dumps({"error": "Link boşdur."}, ensure_ascii=False)
        m = re.search(r"/p/(\d+)(?:[/?#]|$)", url)
        if m:
            pid = int(m.group(1))
            try:
                p = get_user_product(user_id, pid)
            except Exception as e:
                return json.dumps({"error": f"Məhsul oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
            if not p:
                return json.dumps({"error": "Bu məhsul sizin kataloqunuzda tapılmadı."}, ensure_ascii=False)
            return json.dumps(
                {"type": "own_product", "product": {**_product_brief(p, base_url), "description": p.get("description") or ""}},
                ensure_ascii=False,
            )
        if not plans.has_feature(user_id, "ai_link"):
            return json.dumps({"error": "Sizin paketdə AI link oxuma bağlıdır."}, ensure_ascii=False)
        if not plans.try_use(user_id, "ai_imports_monthly"):
            return json.dumps({"error": "Bu ayın AI link oxuma limiti dolub."}, ensure_ascii=False)
        try:
            from product_ai import read_product_link
            info = read_product_link(url)
            if info.get("error"):
                plans.give_back(user_id, "ai_imports_monthly")
        except Exception as e:
            plans.give_back(user_id, "ai_imports_monthly")
            return json.dumps({"error": f"Link oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        return json.dumps(info if info.get("error") else {"type": "external_link", "info": info}, ensure_ascii=False)

    @tool
    def save_product_to_store(
        title: str,
        price: float,
        category: str = "Digər",
        description: str = "",
        image_url: str = "",
        extra_images_csv: str = "",
        in_stock: bool = True,
    ) -> str:
        """Satıcı qiyməti və məlumatları təsdiqlədikdən sonra məhsulu mağazaya əlavə edir."""
        title = (title or "").strip()[:200]
        if len(title) < 2:
            return json.dumps({"error": "Məhsul adı ən azı 2 simvol olmalıdır."}, ensure_ascii=False)
        if not plans.can_add_product(user_id):
            return json.dumps({"error": "Paketinizin məhsul limiti dolub."}, ensure_ascii=False)
        try:
            raw_price = float(price)
            if not math.isfinite(raw_price) or raw_price < 0:
                return json.dumps({"error": "Qiymət düzgün və mənfi olmayan rəqəm olmalıdır."}, ensure_ascii=False)
            clean_price = round(raw_price, 2)
        except (TypeError, ValueError):
            return json.dumps({"error": "Qiymət düzgün rəqəm olmalıdır."}, ensure_ascii=False)

        images = []
        main_img = (image_url or "").strip()[:1000]
        if main_img and main_img.startswith(("http://", "https://", "/static/")):
            images.append(main_img)
        for u in (extra_images_csv or "").split(","):
            u = u.strip()[:1000]
            if u and u.startswith(("http://", "https://", "/static/")) and u not in images:
                images.append(u)
            if len(images) >= 8:
                break

        try:
            from routers.products import _process_image_urls
            images = _process_image_urls(images)
        except Exception as e:
            print("save_product_to_store şəkil emalı xətası:", type(e).__name__)

        final_img = images[0] if images else ""
        clean_cat = normalize_category(category)[:120]
        try:
            created = create_product(
                user_id=user_id,
                title=title,
                description=(description or "").strip()[:2000],
                price=clean_price,
                image_url=final_img,
                category=clean_cat,
                in_stock=bool(in_stock),
                images=images,
            )
            pid = created.get("id") if isinstance(created, dict) else None
            return json.dumps(
                {
                    "ok": True,
                    "product_id": pid,
                    "title": title,
                    "price": clean_price,
                    "category": clean_cat,
                    "url": f"{base_url}/p/{pid}" if pid else f"{base_url}/products",
                },
                ensure_ascii=False,
            )
        except Exception as e:
            print("save_product_to_store xətası:", type(e).__name__, e)
            return json.dumps({"error": "Məhsul əlavə edilmədi."}, ensure_ascii=False)

    @tool
    def web_search(query: str) -> str:
        """İnternetdə axtarış edir. maks 5 nəticə."""
        q = (query or "").strip()
        if not q:
            return json.dumps({"error": "Axtarış sorğusu boşdur."}, ensure_ascii=False)
        try:
            from ddgs import DDGS
            raw = DDGS().text(q, max_results=5)
        except Exception as e:
            print("web_search xətası:", type(e).__name__, e)
            return json.dumps({"query": q, "error": "İnternet axtarışı alınmadı."}, ensure_ascii=False)
        results = [
            {"title": r.get("title") or "", "url": r.get("href") or r.get("url") or "", "snippet": r.get("body") or r.get("snippet") or ""}
            for r in (raw or []) if isinstance(r, dict)
        ]
        return json.dumps({"query": q, "results": results}, ensure_ascii=False)

    @tool
    def search_my_social_posts(
        query: str = "",
        platform: str = "all",
        sort_by: str = "recent",
        days: int = 0,
        limit: int = 10,
    ) -> str:
        """Satıcının öz sosial video/postlarını dəqiq axtarır."""
        if not plans.has_feature(user_id, "social_analyst"):
            return json.dumps({"error": "Sizin paketdə sosial analitika bağlıdır."}, ensure_ascii=False)
        return json.dumps(
            find_seller_posts(user_id, query=query, platform=platform, sort_by=sort_by, days=days, limit=limit),
            ensure_ascii=False,
        )

    @tool
    def social_media_analyst(
        question: str = "Ümumi analiz et",
        platform: str = "all",
        days: int = 30,
    ) -> str:
        """Satıcının videoları və postları üzrə dəqiq analitika və AI tövsiyəsi verir."""
        if not plans.has_feature(user_id, "social_analyst"):
            return json.dumps({"error": "Sizin paketdə sosial analitika bağlıdır."}, ensure_ascii=False)
        return json.dumps(
            analyze_social_performance(user_id, question=question, platform=platform, days=days),
            ensure_ascii=False,
        )

    return [
        search_my_products,
        count_my_products,
        out_of_stock_products,
        get_store_info,
        read_link,
        save_product_to_store,
        web_search,
        search_my_social_posts,
        social_media_analyst,
        *make_post_tools(user_id),
    ]


def make_buyer_tools(user_id: str, base_url: str, platform: str = "shop"):
    """Alıcı üçün oxuma alətləri + sifariş qəbulu + satıcıya AI qeydi."""

    @tool
    def search_products(query: str = "") -> str:
        """Mağazanın məhsullarında ad, açıqlama və kateqoriya üzrə axtarış edir."""
        q = (query or "").strip().lower()
        try:
            products = get_products(user_id, limit=500)
        except Exception as e:
            return json.dumps({"error": f"Məhsullar oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        matches = products[:10] if not q else [
            p for p in products
            if q in (p.get("title") or "").lower()
            or q in (p.get("description") or "").lower()
            or q in (p.get("category") or "").lower()
        ]
        return json.dumps(
            {"query": query, "count": len(matches), "items": [_product_brief(p, base_url) for p in matches[:10]]},
            ensure_ascii=False,
        )

    @tool
    def get_product_detail(product_id: int) -> str:
        """ID-yə görə bir məhsulun tam məlumatını qaytarır."""
        try:
            p = get_user_product(user_id, int(product_id))
        except Exception as e:
            return json.dumps({"error": f"Məhsul oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        if not p:
            return json.dumps({"error": "Məhsul tapılmadı."}, ensure_ascii=False)
        return json.dumps({**_product_brief(p, base_url), "description": p.get("description") or ""}, ensure_ascii=False)

    @tool
    def list_categories() -> str:
        """Mağazadakı kateqoriyaları və məhsul sayını qaytarır."""
        try:
            products = get_products(user_id, limit=500)
        except Exception as e:
            return json.dumps({"error": f"Kateqoriyalar oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        by_cat = {}
        for p in products:
            c = p.get("category") or "Digər"
            by_cat[c] = by_cat.get(c, 0) + 1
        return json.dumps({"total": len(products), "categories": by_cat}, ensure_ascii=False)

    @tool
    def get_store_info() -> str:
        """Mağaza adı, telefonu, linki, çatdırılma və iş saatlarını qaytarır."""
        try:
            user = get_user_public(user_id)
        except Exception as e:
            return json.dumps({"error": f"Mağaza oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        if not user:
            return json.dumps({"error": "Mağaza tapılmadı."}, ensure_ascii=False)
        slug = user.get("shop_slug") or user_id
        return json.dumps(
            {
                "owner_name": user.get("name") or "",
                "shop_name": user.get("shop_name") or "",
                "phone": user.get("phone") or "",
                "shop_url": f"{base_url}/shop/{slug}",
                "bio": user.get("bio") or "",
                "delivery_info": user.get("delivery_info") or "",
                "work_hours": user.get("work_hours") or "",
            },
            ensure_ascii=False,
        )

    @tool
    def save_order(
        items_text: str,
        customer_name: str = "",
        customer_phone: str = "",
        delivery_address: str = "",
        note: str = "",
    ) -> str:
        """Alıcının sifarişini saxlayır və satıcıya bildiriş göndərir."""
        if not plans.has_feature(user_id, "orders"):
            return json.dumps(
                {"error": "Bu mağazada AI sifariş qəbulu aktiv deyil. Satıcı ilə birbaşa əlaqə saxlayın."},
                ensure_ascii=False,
            )
        items_text = (items_text or "").strip()
        customer_phone = (customer_phone or "").strip()
        if not items_text:
            return json.dumps({"error": "Məhsul qeyd olunmayıb."}, ensure_ascii=False)
        if not customer_phone:
            return json.dumps({"error": "Əlaqə telefon nömrəsi tələb olunur."}, ensure_ascii=False)
        sender_id = _ACTIVE_SENDER_ID.get() or ""
        try:
            order = create_order(
                seller_id=user_id,
                platform=platform,
                sender_id=sender_id,
                customer_name=customer_name,
                customer_phone=customer_phone,
                delivery_address=delivery_address,
                items_text=items_text,
                note=note,
            )
            order_id = order.get("id") if order else None
            summary_parts = [f"Məhsul: {items_text}"]
            if customer_name:
                summary_parts.append(f"Ad: {customer_name}")
            if customer_phone:
                summary_parts.append(f"Tel: {customer_phone}")
            if delivery_address:
                summary_parts.append(f"Ünvan: {delivery_address}")
            if note:
                summary_parts.append(f"Qeyd: {note}")
            create_seller_notification(
                seller_id=user_id,
                kind="order",
                title=f"Yeni sifariş ({platform.upper()})",
                body="\n".join(summary_parts),
                platform=platform,
                sender_id=sender_id,
                order_id=order_id,
            )
            return json.dumps({"ok": True, "order_id": order_id}, ensure_ascii=False)
        except Exception as e:
            print("save_order xətası:", type(e).__name__, e)
            return json.dumps({"error": "Sifariş saxlanmadı."}, ensure_ascii=False)

    @tool
    def leave_seller_note(note: str) -> str:
        """Kataloqda olmayan sual və ya xüsusi alıcı istəyi barədə satıcıya AI qeydi göndərir."""
        note = (note or "").strip()
        if not note:
            return json.dumps({"error": "Qeyd boşdur."}, ensure_ascii=False)
        sender_id = _ACTIVE_SENDER_ID.get() or ""
        ok = create_seller_notification(
            seller_id=user_id,
            kind="ai_note",
            title=f"AI qeydi ({platform.upper()})",
            body=note,
            platform=platform,
            sender_id=sender_id,
        )
        return json.dumps({"ok": bool(ok)}, ensure_ascii=False)

    return [search_products, get_product_detail, list_categories, get_store_info, save_order, leave_seller_note]


def _compile_graph(tools: list, system_prompt: str, model_name: str, temperature: float):
    raw_llm = build_llm(model_name=model_name, temperature=temperature, timeout=30, max_retries=0)
    try:
        llm = raw_llm.bind_tools(tools, strict=False)
    except TypeError:
        llm = raw_llm.bind_tools(tools)

    def call_model(state: MessagesState):
        reply = llm.invoke([SystemMessage(content=system_prompt)] + state["messages"])
        return {"messages": [reply]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", call_model)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    return graph.compile()


@lru_cache(maxsize=200)
def get_agent(user_id: str, base_url: str, model_name: str = MODEL):
    return _compile_graph(make_tools(user_id, base_url), SYSTEM_PROMPT, model_name, temperature=0.5)


@lru_cache(maxsize=200)
def get_buyer_agent(
    user_id: str,
    base_url: str,
    mode: str = "shop",
    model_name: str = MODEL,
    platform: str = "shop",
):
    prompt = WEBHOOK_SYSTEM_PROMPT if mode == "webhook" else BUYER_SYSTEM_PROMPT
    return _compile_graph(make_buyer_tools(user_id, base_url, platform), prompt, model_name, temperature=0.25)


def build_messages(
    history: list[dict],
    message: str,
    images: list[str] | None = None,
    max_history: int = MAX_HISTORY_ITEMS,
) -> list:
    messages = []
    recent = (history or [])[-max_history:] if max_history > 0 else []
    for item in recent:
        if not isinstance(item, dict):
            continue
        user_msg = item.get("message")
        ai_msg = item.get("answer")
        if user_msg is not None and ai_msg is not None:
            messages.append(HumanMessage(content=str(user_msg)))
            messages.append(AIMessage(content=str(ai_msg)))
    messages.append(_human_message(message, images))
    return messages


def _invoke_with_fallback(graph_builder, messages: list, recursion_limit: int, label: str, has_images: bool = False) -> str:
    last_error = None
    for model_name in _model_chain(has_images=has_images):
        try:
            result = graph_builder(model_name).invoke(
                {"messages": messages},
                config={"recursion_limit": recursion_limit},
            )
            return extract_ai_text(result["messages"][-1].content).strip()
        except Exception as e:
            if not is_retryable_ai_error(e):
                raise
            print(f"{label} model keçidi ({model_name}): {type(e).__name__}: {e}")
            last_error = e
    raise last_error or RuntimeError("Uyğun AI modeli tapılmadı.")


def stream_agent(user_id: str, base_url: str, history: list[dict], message: str, images: list[str] | None = None):
    has_images = bool(images)
    messages = build_messages(history, message, images=images)
    last_error = None
    for model_name in _model_chain(has_images=has_images):
        yielded = False
        try:
            events = get_agent(user_id, base_url, model_name).stream(
                {"messages": messages},
                config={"recursion_limit": 30},
                stream_mode="messages",
            )
            for chunk, meta in events:
                if (
                    meta.get("langgraph_node") == "agent"
                    and isinstance(chunk, AIMessageChunk)
                    and isinstance(chunk.content, str)
                    and chunk.content
                ):
                    yielded = True
                    yield chunk.content
            return
        except Exception as e:
            if yielded or not is_retryable_ai_error(e):
                raise
            print(f"Stream agent model keçidi ({model_name}): {type(e).__name__}: {e}")
            last_error = e
    if last_error:
        raise last_error


def ask_agent(user_id: str, base_url: str, history: list[dict], message: str, images: list[str] | None = None) -> str:
    return _invoke_with_fallback(
        lambda m: get_agent(user_id, base_url, m),
        build_messages(history, message, images=images),
        recursion_limit=15,
        label="Agent",
        has_images=bool(images),
    )


def ask_buyer_agent(
    user_id: str,
    base_url: str,
    message: str,
    history: list[dict] | None = None,
    images: list[str] | None = None,
    sender_id: str = "",
) -> str:
    token = _ACTIVE_SENDER_ID.set(sender_id or "")
    try:
        return _invoke_with_fallback(
            lambda m: get_buyer_agent(user_id, base_url, "shop", m, platform="shop"),
            build_messages(history or [], message, images=images),
            recursion_limit=12,
            label="Buyer agent",
            has_images=bool(images),
        )
    finally:
        _ACTIVE_SENDER_ID.reset(token)


CHAT_RULE = f"""
Bu, artıq davam edən söhbətdir. Mehriban və səbirli ol.
Yalnız alıcı açıq-aydın tamam başqa mövzuya keçibsə (siyasət, ev tapşırığı, kod yazdırmaq və s.), yalnız {OFFTOPIC_MARK} yaz.
Salam, təşəkkür, zarafat, şikayət, narazılıq, "hə", "yox", ad, nömrə, ünvan kimi mesajlar kənar mövzu DEYİL: onlara normal cavab ver.
Şübhən varsa, {OFFTOPIC_MARK} yazma.
"""


def ask_webhook_agent(
    user_id: str,
    base_url: str,
    message: str,
    shop_url: str | None = None,
    include_link: bool = False,
    platform: str = "instagram",
    sender_id: str = "",
    history: list[dict] | None = None,
    images: list[str] | None = None,
) -> str:
    """Sosial şəbəkə komentar/DM cavabı. history və images dəstəklənir."""
    messages = build_messages(history or [], message, images=images)
    if history:
        messages.insert(0, SystemMessage(content=CHAT_RULE))
    token = _ACTIVE_SENDER_ID.set(sender_id or "")
    try:
        answer = _invoke_with_fallback(
            lambda m: get_buyer_agent(user_id, base_url, "webhook", m, platform=platform),
            messages,
            recursion_limit=10,
            label="Webhook agent",
            has_images=bool(images),
        )
    finally:
        _ACTIVE_SENDER_ID.reset(token)
    if history and OFFTOPIC_MARK in answer:
        return OFFTOPIC_MARK
    if include_link and shop_url:
        answer += f"\n\nBütün məhsullara baxmaq və mağaza AI-ı ilə danışmaq üçün:\n{shop_url}"
    return answer


def is_seller_or_product_question(text: str, dm: bool = False) -> bool:
    """Komentar və ya DM cavablandırılmalıdırmı? Bütün modellər alınmasa xəta atır."""
    prompt = (
        "Aşağıdakı mesaj mağazaya, satıcıya, məhsula, qiymətə, stoka, ölçüyə, rəngə, "
        "çatdırılmaya və ya sifarişə aid sual/maraqdır?\n"
        "Yalnız 'YES' və ya 'NO' yaz. Spam, təkcə emoji və ya mövzudan kənar sözlərə 'NO' yaz."
    )
    if dm:
        prompt = (
            "Mağazanın şəxsi mesajlarına bu mesaj gəlib. Cavab vermək lazımdırmı?\n"
            "Salam, sual, kömək istəyi, şikayət, sifariş, satıcı ilə danışmaq istəyi və qeyri-müəyyən "
            "mesajlar üçün 'YES' yaz. Yalnız açıq spam, reklam və ya tam kənar mövzu (siyasət, ev "
            "tapşırığı, kod) üçün 'NO' yaz. Yalnız YES və ya NO yaz."
        )
    last_error = None
    for model_name in _model_chain(prefer_fast=True):
        try:
            llm = build_llm(model_name=model_name, temperature=0, timeout=15, max_retries=0)
            res = llm.invoke([SystemMessage(content=prompt), HumanMessage(content=text[:500])])
            answer = re.sub(r"<think>.*?</think>", "", extract_ai_text(res.content), flags=re.S)
            return answer.strip().upper().startswith("YES")
        except Exception as e:
            if not is_retryable_ai_error(e):
                raise
            print(f"Filter model keçidi ({model_name}): {type(e).__name__}: {e}")
            last_error = e
    raise last_error or RuntimeError("Uyğun AI modeli tapılmadı.")