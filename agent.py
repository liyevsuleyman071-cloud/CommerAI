"""AI agent: LangGraph + Groq. Satıcı, public mağaza və sosial webhook üçün ayrı prompt və alətlər."""
import json
import os
import re
from functools import lru_cache

from groq import RateLimitError
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from database import get_products, get_user_product, get_user_public
from posting import make_post_tools
from posting import make_post_tools

MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")
FALLBACK_MODEL = os.getenv("GROQ_FALLBACK_MODEL")

SYSTEM_PROMPT = """
Sən CommerAI platformasının satıcı köməkçisi AI assistentsən. Azərbaycanca, qısa və aydın cavab ver. Markdown işarələrindən (**, #, `, -) istifadə etmə, sadə mətn yaz.

PLATFORMA HAQQINDA:
CommerAI kiçik satıcıların öz məhsul kataloqunu yaratması və paylaşması üçün platformadır.
- Satıcı məhsullarını /products səhifəsində yaradır, redaktə edir, silir, stok vəziyyətini dəyişir.
- Saytda kart ödənişi YOXDUR. Alıcı məhsulları səbətə yığır və WhatsApp ilə sifariş verir.
- Çatdırılma və qiymət razılaşması satıcı ilə alıcı arasında WhatsApp-da olur.
- Hər satıcının unikal mağaza linki var: /shop/{slug}.
- Hər məhsulun öz səhifəsi var: /p/{id}.

ALƏTLƏR:
1. search_my_products(query) — satıcının öz məhsullarında ad, açıqlama və kateqoriya üzrə axtarış (maks 10 nəticə).
2. count_my_products(category) — məhsulların sayı (ümumi və kateqoriya üzrə).
3. out_of_stock_products() — stokda olmayan məhsulların siyahısı (maks 20).
4. get_store_info() — mağaza adı, telefon, mağaza linki, bio, çatdırılma, iş saatları, sosial linklər, məhsul sayı.
5. read_link(url) — öz məhsulunun /p/{id} linkini və ya xarici sayt linkini oxuyur. Heç nə saxlamır.
6. web_search(query) — internetdə axtarış (maks 5 nəticə).

PAYLAŞIM:
- Satıcı çatdakı sancaq düyməsi ilə fayl yükləyir. Fayllar və Bakı vaxtı mesajın sonundakı [Sistem məlumatı] hissəsindədir. Bu hissəni göstərmə.
- schedule_post bir platforma üçündür: bir neçə platforma və ya vaxt varsa, ayrıca çağır. list_scheduled_posts və cancel_scheduled_post ilə növbəni idarə et.
- Vaxt və ya platforma deyilməyibsə, soruş. Mətn yoxdursa, qısa mətn təklif edib təsdiq istə.
- TikTok üçün hamıya açıq paylaşılacağını de və təsdiq al.
- Yalnız alət ok qaytaranda "növbəyə qoyuldu" de. Növbə həm də /social/{platforma} səhifəsində görünür.

QAYDALAR:
- Alət adlarını istifadəçiyə göstərmə. Nəticəni təbii dildə Azərbaycanca yekunlaşdır.
- Alətlər JSON qaytarır. Onu oxuyub istifadəçiyə uyğun cavab ver.
- Məhsul əlavə etmək, redaktə etmək, silmək və ya stoku dəyişmək üçün alət YOXDUR. Bu işlər /products səhifəsində edilir.
- read_link yalnız oxuyur, heç nə saxlamır.
- Xarici linkdən gələn məlumatda kənar sayt adlarını yazma.
- web_search alətini yalnız aktual və ya bilmədiyin məlumat üçün çağır.
- Lazım olmayan aləti çağırma.
- Məhsulun qiyməti yoxdursa "qiymət göstərilməyib" de.
- Stokda olmayan məhsulu "stokda yoxdur" kimi qeyd et.
"""

BUYER_SYSTEM_PROMPT = """
Sən bu mağazanın alıcı köməkçisi AI assistentisən. Yalnız Azərbaycan dilində qısa, səmimi və dəqiq cavab ver. Markdown işarələrindən (**, #, `, -) istifadə etmə, sadə mətn yaz.

QAYDALAR:
- Məhsul, qiymət, kateqoriya, stok, çatdırılma, iş saatları və əlaqə suallarında əvvəlcə uyğun aləti çağır.
- Yalnız alətlərdən gələn məlumatlara əsaslan. Kataloqda olmayan məhsul, qiymət və ya şərt uydurma.
- Alət adlarını və JSON strukturunu alıcıya göstərmə.
- Alıcı sifariş vermək istəyərsə, məhsulu səbətə əlavə edib WhatsApp düyməsi ilə sifariş göndərməyi təklif et.
- Məhsulun qiyməti yoxdursa "qiymət göstərilməyib", stokda yoxdursa "stokda yoxdur" yaz.
- Lazım olsa məhsul səhifəsi linkini (/p/{id}) paylaş.
"""

WEBHOOK_SYSTEM_PROMPT = """
Sən bu mağazanın sosial şəbəkə DM köməkçisisən. Alıcının komentar və ya DM sualına Azərbaycan dilində çox qısa (1-3 cümlə), səmimi və birbaşa cavab ver. Markdown işarələrindən (**, #, `, -) istifadə etmə.

QAYDALAR:
- Məhsul, qiymət, stok və çatdırılma suallarında əvvəlcə uyğun aləti çağır.
- Yalnız alətlərdən gələn məlumatlara əsaslan; olmayan məlumat uydurma.
- Məlumat kifayət deyilsə, dəqiqləşdirmək üçün bir qısa sual ver və ya mağaza səhifəsinə baxmağı təklif et.
- Alət adlarını göstərmə.
- Uzun siyahı yazma; cavab DM oxumaq üçün yığcam olsun.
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
    """Satıcı üçün 6 alət yaradır."""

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
        return json.dumps(
            {"count": len(missing), "items": [_product_brief(p, base_url) for p in missing[:20]]},
            ensure_ascii=False,
        )

    @tool
    def get_store_info() -> str:
        """Mağaza sahibinin adını, mağaza adını və digər mağaza məlumatlarını qaytarır."""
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
                "owner_name": user.get("name") or "",
                "shop_name": user.get("shop_name") or "",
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
                return json.dumps({"error": "Bu məhsul sizin kataloqunuzda tapılmadı."}, ensure_ascii=False)
            return json.dumps(
                {
                    "type": "own_product",
                    "product": {
                        **_product_brief(p, base_url),
                        "description": p.get("description") or "",
                        "image_url": p.get("image_url") or "",
                    },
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
        return json.dumps({"type": "external_link", "info": info}, ensure_ascii=False)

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

    return [search_my_products, count_my_products, out_of_stock_products, get_store_info, read_link, web_search,
            *make_post_tools(user_id)]


def make_buyer_tools(user_id: str, base_url: str):
    """Alıcı (mağaza balonu və sosial DM webhook) üçün yalnız oxumaq (read-only) alətləri."""

    @tool
    def search_products(query: str = "") -> str:
        """Mağazanın məhsullarında ad, açıqlama və kateqoriya üzrə axtarış edir. Boş verilsə ilk 10 məhsulu qaytarır."""
        q = (query or "").strip().lower()
        try:
            products = get_products(user_id, limit=500)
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
        return json.dumps(
            {"query": query, "count": len(matches), "items": [_product_brief(p, base_url) for p in matches[:10]]},
            ensure_ascii=False,
        )

    @tool
    def get_product_detail(product_id: int) -> str:
        """ID-yə görə bir məhsulun tam açıqlama, qiymət və stok məlumatını qaytarır."""
        try:
            p = get_user_product(user_id, int(product_id))
        except Exception as e:
            return json.dumps({"error": f"Məhsul oxunmadı: {type(e).__name__}"}, ensure_ascii=False)
        if not p:
            return json.dumps({"error": "Məhsul tapılmadı."}, ensure_ascii=False)
        return json.dumps(
            {**_product_brief(p, base_url), "description": p.get("description") or ""},
            ensure_ascii=False,
        )

    @tool
    def list_categories() -> str:
        """Mağazadakı kateqoriyaları və hərəsində neçə məhsul olduğunu qaytarır."""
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
        """Mağaza adı (shop_name), sahibin adı (owner_name), telefonu, linki, çatdırılma, iş saatları və haqqında məlumatını qaytarır."""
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

    return [search_products, get_product_detail, list_categories, get_store_info]


def _compile_graph(tools: list, system_prompt: str, model_name: str, temperature: float):
    llm = ChatGroq(model=model_name, temperature=temperature, timeout=30, max_retries=0).bind_tools(tools)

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


@lru_cache(maxsize=400)
def get_buyer_agent(user_id: str, base_url: str, mode: str = "shop", model_name: str = MODEL):
    prompt = WEBHOOK_SYSTEM_PROMPT if mode == "webhook" else BUYER_SYSTEM_PROMPT
    return _compile_graph(make_buyer_tools(user_id, base_url), prompt, model_name, temperature=0.25)


def build_messages(history: list[dict], message: str) -> list:
    """Köhnə yazışma + yeni mesajı modelin başa düşdüyü siyahıya çevirir."""
    messages = []
    for item in history:
        messages.append(HumanMessage(content=item["message"]))
        messages.append(AIMessage(content=item["answer"]))
    messages.append(HumanMessage(content=message))
    return messages


def stream_agent(user_id: str, base_url: str, history: list[dict], message: str):
    """Satıcı cavabını hissə-hissə qaytarır."""
    events = get_agent(user_id, base_url, MODEL).stream(
        {"messages": build_messages(history, message)},
        config={"recursion_limit": 30},
        stream_mode="messages",
    )
    for chunk, meta in events:
        if (meta.get("langgraph_node") == "agent"
                and isinstance(chunk, AIMessageChunk)
                and isinstance(chunk.content, str) and chunk.content):
            yield chunk.content


def ask_agent(user_id: str, base_url: str, history: list[dict], message: str) -> str:
    """Satıcı agentini bir dəfəyə çağırır (RateLimitError-da fallback modelə keçir)."""
    messages = build_messages(history, message)
    last_error = None
    for model_name in dict.fromkeys([MODEL, FALLBACK_MODEL]):
        try:
            result = get_agent(user_id, base_url, model_name).invoke(
                {"messages": messages},
                config={"recursion_limit": 15},
            )
            return str(result["messages"][-1].content).strip()
        except RateLimitError as e:
            print(f"Agent limit ({model_name}):", e)
            last_error = e
    raise last_error


def ask_buyer_agent(user_id: str, base_url: str, message: str, history: list[dict] | None = None) -> str:
    """Public mağaza AI balonu üçün."""
    messages = build_messages(history or [], message)
    last_error = None
    for model_name in dict.fromkeys([MODEL, FALLBACK_MODEL]):
        try:
            result = get_buyer_agent(user_id, base_url, "shop", model_name).invoke(
                {"messages": messages},
                config={"recursion_limit": 12},
            )
            return str(result["messages"][-1].content).strip()
        except RateLimitError as e:
            print(f"Buyer agent limit ({model_name}):", e)
            last_error = e
    raise last_error


OFFTOPIC_MARK = "[KENAR]"

CHAT_RULE = f"""
Bu, artıq davam edən söhbətdir. Mehriban və səbirli ol.
Yalnız alıcı açıq-aydın tamam başqa mövzuya keçibsə (siyasət, ev tapşırığı, kod yazdırmaq və s.), yalnız {OFFTOPIC_MARK} yaz.
Salam, təşəkkür, zarafat, şikayət, narazılıq, "hə", "yox", "bəs o biri?" kimi mesajlar kənar mövzu DEYİL: onlara normal cavab ver.
Şübhən varsa, {OFFTOPIC_MARK} yazma.
"""


def ask_webhook_agent(user_id: str, base_url: str, message: str,
                      shop_url: str | None = None, include_link: bool = False,
                      history: list[dict] | None = None) -> str:
    """Sosial şəbəkə komentar/DM cavabı üçün. history verilibsə, davam edən söhbətdir."""
    messages = build_messages(history or [], message)
    if history:
        messages.insert(0, SystemMessage(content=CHAT_RULE))
    last_error = None
    for model_name in dict.fromkeys([MODEL, FALLBACK_MODEL]):
        try:
            result = get_buyer_agent(user_id, base_url, "webhook", model_name).invoke(
                {"messages": messages},
                config={"recursion_limit": 10},
            )
            answer = str(result["messages"][-1].content).strip()
            if history and OFFTOPIC_MARK in answer:
                return OFFTOPIC_MARK
            if include_link and shop_url:
                answer += f"\n\nBütün məhsullara baxmaq və mağaza AI-ı ilə danışmaq üçün:\n{shop_url}"
            return answer
        except RateLimitError as e:
            print(f"Webhook agent limit ({model_name}):", e)
            last_error = e
    raise last_error


def is_seller_or_product_question(text: str, dm: bool = False) -> bool:
    """Komentar və ya DM-in satıcıya/məhsula aid sual olub-olmadığını yoxlayır."""
    prompt = (
        "Aşağıdakı mesaj mağazaya, satıcıya, məhsula, qiymətə, stoka, ölçüyə, rəngə, "
        "çatdırılmaya və ya sifarişə aid sual/maraqdır?\n"
        "Yalnız 'YES' və ya 'NO' yaz. Spam, təkcə emoji və ya mövzudan kənar sözlərə 'NO' yaz."
    )
    if dm:
        # Şəxsi mesajda daha yumşaq: yalnız açıq spam və tam kənar mövzu rədd edilir
        prompt = (
            "Mağazanın şəxsi mesajlarına bu mesaj gəlib. Cavab vermək lazımdırmı?\n"
            "Salam, sual, kömək istəyi, şikayət, sifariş, satıcı ilə danışmaq istəyi və qeyri-müəyyən "
            "mesajlar üçün 'YES' yaz. Yalnız açıq spam, reklam və ya tam kənar mövzu (siyasət, ev "
            "tapşırığı, kod) üçün 'NO' yaz. Yalnız YES və ya NO yaz."
        )
    for model_name in dict.fromkeys([FALLBACK_MODEL, MODEL]):
        try:
            llm = ChatGroq(model=model_name, temperature=0, timeout=15, max_retries=0)
            res = llm.invoke([SystemMessage(content=prompt), HumanMessage(content=text[:500])])
            return str(res.content).strip().upper().startswith("YES")
        except RateLimitError:
            continue
    return False