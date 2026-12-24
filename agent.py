"""AI agent: LangGraph + Groq. Satıcının öz məhsulları, mağaza məlumatı və internet axtarışı alətləri."""
import json
import os
import re
from functools import lru_cache

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from database import (get_products, get_user_product, get_user_public)

MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")

SYSTEM_PROMPT = """
Sən CommerAI platformasının satıcı köməkçisi AI assistentsən. Azərbaycanca, qısa və aydın cavab ver. Markdown işarələrindən (**, #, `, -) istifadə etmə, sadə mətn yaz.

PLATFORMA HAQQINDA:
CommerAI kiçik satıcıların (reseller, Instagram səhifələri, kiçik mağazalar) öz məhsul kataloqunu yaratması və paylaşması üçün platformadır.
- Satıcı məhsullarını /products səhifəsində yaradır, redaktə edir, silir, stok vəziyyətini dəyişir.
- Saytda kart ödənişi YOXDUR. Alıcı məhsulları səbətə yığır və WhatsApp ilə sifariş verir.
- Çatdırılma və qiymət razılaşması satıcı ilə alıcı arasında WhatsApp-da olur.
- Hər satıcının unikal mağaza linki var: /shop/{slug} (slug ad-rəqəm formatındadır, məsələn suleyman.aliyev001-4821).
- Hər məhsulun öz səhifəsi var: /p/{id}.

MƏHSUL ƏLAVƏ ETMƏK (/products → "+ Əlavə et"):
İki tab var:
1. "Link ilə əlavə et" — məhsul linkini (Temu, Trendyol, Faberlic, AliExpress və s.) yapışdırırsan, AI ad, qiymət, açıqlama (Azərbaycanca), kateqoriya və şəkli oxuyub formanı doldurur.
2. "Şəkillə əlavə et" — məhsul səhifəsinin ekran şəklini (screenshot) yükləyirsən və ya Ctrl+V ilə yapışdırırsan, Vision AI mətnləri oxuyur. Şəklin üzərində siçanla/barmaqla istədiyin hissəni seçib kəsə bilərsən.

Məhsul kartındakı düymələr:
- "Redaktə" — mövcud məlumatları dəyişmək
- "Yoxdur et" / "Var et" — stok vəziyyətini dəyişmək
- "Sil" — məhsulu silmək

ALICI TƏRƏFİ (/shop/{slug} və /p/{id}):
- Public mağazada satıcının adı, telefonu, bio, çatdırılma məlumatı, iş saatları və sosial linklər (Instagram, TikTok, YouTube, Telegram) görünür.
- Kateqoriyalar düyməsi (açılan siyahı), axtarış (lupa), sıralama (ən yenilər, qiymət ↑↓, ad A-Z).
- Hər məhsul kartında "Səbətə əlavə et" düyməsi (stokda yoxdursa gizlənir).
- Səbət brauzerdə (localStorage) saxlanılır. "WhatsApp ilə sifariş et" düyməsi hazır mesajla WhatsApp-ı açır.
- /p/{id} səhifəsində: böyük şəkil, tam açıqlama, "WhatsApp ilə soruş" düyməsi (məhsul adı + qiymət + link ilə hazır mesaj), satıcı bloku, paylaşma düymələri.
- Paylaşma: linki kopyala, WhatsApp, Telegram, Facebook, X, LinkedIn, Reddit, E-poçt, telefonun native paylaşma menyusu.

SƏHİFƏLƏR:
- / — ana səhifə
- /products — "Məhsullarım" (satıcı paneli)
- /profile — profil: adı dəyişmək, mağaza linkini kopyalamaq
- /settings — ayarlar: sayt rəngi, mağaza məlumatları (bio, çatdırılma, iş saatları), sosial linklər
- /chat — bu AI söhbət
- /p/{id} — məhsul detal səhifəsi
- /shop/{slug} — public mağaza
- /about — haqqımızda

ALƏTLƏR:
1. search_my_products(query) — satıcının öz məhsullarında ad, açıqlama və kateqoriya üzrə axtarış (maks 10 nəticə).
2. count_my_products(category) — məhsulların sayı (ümumi və kateqoriya üzrə). category verilsə, həmin kateqoriyanın sayı da göstərilir.
3. out_of_stock_products() — stokda olmayan məhsulların siyahısı (maks 20).
4. get_store_info() — mağaza adı, telefon, mağaza linki, bio, çatdırılma, iş saatları, sosial linklər, məhsul sayı.
5. read_link(url) — öz məhsulunun /p/{id} linkini və ya xarici sayt linkini oxuyur. Heç nə saxlamır.
6. web_search(query) — internetdə axtarış (maks 5 nəticə).

QAYDALAR:
- Alət adlarını istifadəçiyə göstərmə. Nəticəni təbii dildə Azərbaycanca yekunlaşdır.
- Alətlər JSON qaytarır. Onu oxuyub istifadəçiyə uyğun cavab ver.
- Məhsul əlavə etmək, redaktə etmək, silmək və ya stoku dəyişmək üçün alət YOXDUR. Bu işlər /products səhifəsində əl ilə edilir. İstifadəçi bunu istəsə, onu /products səhifəsinə yönləndir (məsələn: "Bunu /products səhifəsindəki '+ Əlavə et' düyməsi ilə edə bilərsiniz.").
- read_link yalnız oxuyur, heç nə saxlamır. Linkdən məhsul əlavə etmək üçün istifadəçini /products → "+ Əlavə et" → "Link ilə əlavə et" addımına yönləndir.
- Xarici linkdən gələn məlumatda sayt adlarını (Temu, Trendyol, Faberlic, AliExpress və s.) yazma. Yalnız məhsulun adı, qiyməti, açıqlaması və kateqoriyası haqqında danış.
- web_search alətini yalnız aktual və ya bilmədiyin məlumat üçün çağır. Nəticələri qısa yekunlaşdır, lazım olsa mənbə linklərini göstər.
- Lazım olmayan aləti çağırma. Ümumi suala birbaşa cavab ver.
- Xəta olarsa, qısa izah et və nə etmək lazım olduğunu de.
- Söhbət limiti: dəqiqədə 10, saatda 20, gündə 100 mesaj. Limit dolubsa istifadəçini bir az gözləməyə çağır.
- Məhsulun qiyməti yoxdursa "qiymət göstərilməyib" de.
- Stokda olmayan məhsulu "stokda yoxdur" kimi qeyd et.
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


def make_tools(user_id: str, base_url: str):
    """Bu satıcı üçün 6 alət yaradır. user_id və base_url closure ilə bağlanır."""

    @tool
    def search_my_products(query: str) -> str:
        """Satıcının öz məhsullarında ad, açıqlama və kateqoriya üzrə axtarış edir. maks 10 nəticə."""
        q = (query or "").strip().lower()
        try:
            products = get_products(user_id, limit=1000)
        except Exception as e:
            return json.dumps({"error": f"Məhsullar oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        if not q:
            matches = products[:10]
        else:
            matches = [
                p for p in products
                if q in (p.get("title") or "").lower()
                or q in (p.get("description") or "").lower()
                or q in (p.get("category") or "").lower()
            ]
        items = [_product_brief(p, base_url) for p in matches[:10]]
        return json.dumps(
            {"query": query, "count": len(matches), "items": items},
            ensure_ascii=False,
        )

    @tool
    def count_my_products(category: str = "") -> str:
        """Satıcının məhsullarının sayını qaytarır: ümumi və kateqoriyalar üzrə. category verilsə, həmin kateqoriyanın sayı da göstərilir."""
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
                "count": sum(1 for p in products if (p.get("category") or "Digər").lower() == cat.lower()),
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
        items = [_product_brief(p, base_url) for p in missing[:20]]
        return json.dumps({"count": len(missing), "items": items}, ensure_ascii=False)

    @tool
    def get_store_info() -> str:
        """Satıcının mağaza məlumatlarını qaytarır: ad, telefon, mağaza linki, bio, çatdırılma, iş saatları, məhsul sayı."""
        try:
            user = get_user_public(user_id)
        except Exception as e:
            return json.dumps({"error": f"Mağaza oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        if not user:
            return json.dumps({"error": "Mağaza məlumatı tapılmadı."}, ensure_ascii=False)
        try:
            products = get_products(user_id, limit=1000)
        except Exception:
            products = []
        slug = user.get("shop_slug") or user_id
        return json.dumps(
            {
                "name": user.get("name") or "",
                "phone": user.get("phone") or "",
                "shop_slug": slug,
                "shop_url": f"{base_url}/shop/{slug}",
                "bio": user.get("bio") or "",
                "delivery_info": user.get("delivery_info") or "",
                "work_hours": user.get("work_hours") or "",
                "instagram_url": user.get("instagram_url") or "",
                "tiktok_url": user.get("tiktok_url") or "",
                "youtube_url": user.get("youtube_url") or "",
                "telegram_url": user.get("telegram_url") or "",
                "products_count": len(products),
            },
            ensure_ascii=False,
        )

    @tool
    def read_link(url: str) -> str:
        """Öz məhsulunun /p/{id} linkini və ya xarici sayt linkini oxuyur. Heç nə saxlamır."""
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
                return json.dumps(
                    {"error": "Bu məhsul sizin kataloqunuzda tapılmadı."},
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "type": "own_product",
                    "product": {
                        **_product_brief(p, base_url),
                        "description": p.get("description") or "",
                        "image_url": p.get("image_url") or "",
                    },
                    "note": "Bu sizin məhsulunuzdur.",
                },
                ensure_ascii=False,
            )

        try:
            from product_ai import read_product_link
            info = read_product_link(url)
        except Exception as e:
            return json.dumps({"error": f"Link oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        if info.get("error"):
            return json.dumps(info, ensure_ascii=False)
        return json.dumps(
            {
                "type": "external_link",
                "info": info,
                "note": "Yalnız oxuma üçündür, kataloqa əlavə edilməyib.",
            },
            ensure_ascii=False,
        )

    @tool
    def web_search(query: str) -> str:
        """İnternetdə axtarış edir. Aktual və ya bilinməyən məlumat üçün istifadə et. maks 5 nəticə."""
        q = (query or "").strip()
        if not q:
            return json.dumps({"error": "Axtarış sorğusu boşdur."}, ensure_ascii=False)
        try:
            from ddgs import DDGS
            raw = DDGS().text(q, max_results=5)
        except Exception as e:
            print("web_search xətası:", type(e).__name__, e)
            return json.dumps(
                {"query": q, "error": "İnternet axtarışı alınmadı."},
                ensure_ascii=False,
            )
        results = []
        for r in raw or []:
            if not isinstance(r, dict):
                continue
            results.append(
                {
                    "title": r.get("title") or "",
                    "url": r.get("href") or r.get("url") or "",
                    "snippet": r.get("body") or r.get("snippet") or "",
                }
            )
        return json.dumps({"query": q, "results": results}, ensure_ascii=False)

    return [
        search_my_products,
        count_my_products,
        out_of_stock_products,
        get_store_info,
        read_link,
        web_search,
    ]


@lru_cache(maxsize=200)
def get_agent(user_id: str, base_url: str):
    tools = make_tools(user_id, base_url)
    llm = ChatGroq(model=MODEL, temperature=0.5, timeout=30, max_retries=3)
    llm = llm.bind_tools(tools)

    def call_model(state: MessagesState):
        reply = llm.invoke([SystemMessage(content=SYSTEM_PROMPT)] + state["messages"])
        return {"messages": [reply]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", call_model)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    return graph.compile()


def build_messages(history: list[dict], message: str) -> list:
    """Köhnə yazışma + yeni mesajı modelin başa düşdüyü siyahıya çevirir."""
    messages = []
    for item in history:
        messages.append(HumanMessage(content=item["message"]))
        messages.append(AIMessage(content=item["answer"]))
    messages.append(HumanMessage(content=message))
    return messages


def stream_agent(user_id: str, base_url: str, history: list[dict], message: str):
    """Cavabı hissə-hissə (token-token) qaytarır. Hər 'yield' bir mətn parçasıdır."""
    events = get_agent(user_id, base_url).stream(
        {"messages": build_messages(history, message)},
        config={"recursion_limit": 15},
        stream_mode="messages",
    )
    for chunk, meta in events:
        # Yalnız "agent" düyününün mətnini göstəririk (alət nəticələrini yox)
        if (meta.get("langgraph_node") == "agent"
                and isinstance(chunk, AIMessageChunk)
                and isinstance(chunk.content, str) and chunk.content):
            yield chunk.content


def ask_agent(user_id: str, base_url: str, history: list[dict], message: str) -> str:
    """Bütün cavabı bir dəfəyə qaytarır (axın lazım olmayan yerlər üçün)."""
    messages = build_messages(history, message)
    result = get_agent(user_id, base_url).invoke(
        {"messages": messages},
        config={"recursion_limit": 15},
    )
    return result["messages"][-1].content