"""Standart 3-səviyyəli kateqoriya ağacı (Ana > Alt > Alt-2)."""

CATEGORY_TREE: dict[str, dict[str, list[str]]] = {
    "Elektronika": {
        "Telefonlar": [
            "Smartfonlar",
            "Telefon üzlüyü",
            "Ekran qoruyucu",
            "Şarj cihazları",
            "Kabellər",
            "Powerbank",
            "Telefon tutacağı",
        ],
        "Noutbuklar": [
            "Noutbuk",
            "Noutbuk çantası",
            "Noutbuk soyuducu",
            "Klaviatura və siçan",
        ],
        "Planşetlər": [
            "Planşet",
            "Planşet üzlüyü",
            "Stilus qələmlər",
        ],
        "Ağıllı saatlar": [
            "Ağıllı saat",
            "Saat kəmərləri",
            "Saat şarjı",
        ],
        "Qulaqlıqlar": [
            "Simsiz qulaqlıq",
            "Simli qulaqlıq",
            "Qulaqlıq üzlüyü",
            "Səsgücləndiricilər",
        ],
        "Foto və Video": [
            "Kameralar",
            "Ştativlər",
            "İşıqlar və Ring Light",
            "Mikrofonlar",
        ],
        "Ümumi aksesuarlar": [
            "Adapterlər",
            "Yaddaş kartları",
            "Təmizləyici dəstlər",
        ],
    },
    "Geyim": {
        "Qadın geyimləri": [
            "Donlar",
            "Köynəklər və bluzlar",
            "Şalvarlar və cinslər",
            "Ətəklər",
            "Sviter və jaketlər",
            "Üst geyimlər",
            "İdman dəstləri",
            "Ev geyimləri",
        ],
        "Kişi geyimləri": [
            "Köynəklər",
            "Futbolkalar",
            "Şalvarlar və cinslər",
            "Sviter və hudi",
            "Üst geyimlər",
            "İdman dəstləri",
            "Ev geyimləri",
        ],
        "Uşaq geyimləri": [
            "Qız uşağı",
            "Oğlan uşağı",
            "Körpə geyimləri",
        ],
    },
    "Ayaqqabı": {
        "Qadın ayaqqabıları": ["İdman", "Klassik", "Hündürdaban", "Çəkmə", "Səndəl"],
        "Kişi ayaqqabıları": ["İdman", "Klassik", "Çəkmə", "Mokasin", "Səndəl"],
        "Uşaq ayaqqabıları": ["İdman", "Gündəlik", "Çəkmə"],
        "Ayaqqabı baxımı": ["İçliklər", "Krem və spreylər", "Bağlar"],
    },
    "Çanta və Aksesuarlar": {
        "Çantalar": ["Qadın çantası", "Kişi çantası", "Bel çantası", "Yol çantası", "Məktəb çantası"],
        "Saatlar": ["Qadın saatı", "Kişi saatı", "Uşaq saatı"],
        "Eynəklər": ["Gün eynəyi", "Optik çərçivə", "Eynək qutusu"],
        "Zinət əşyaları": ["Üzük", "Boyunbağı", "Sırğa", "Qolbaq", "Dəst"],
        "Pul kisələri": ["Qadın", "Kişi", "Kartqabı"],
    },
    "Gözəllik və Baxım": {
        "Kosmetika": ["Üz makiyajı", "Göz makiyajı", "Dodaq məhsulları", "Fırçalar"],
        "Ətirlər": ["Qadın ətri", "Kişi ətri", "Uniseks ətir"],
        "Dəri baxımı": ["Üz yuma", "Krem və serum", "Maskalar", "Günəş qoruyucu"],
        "Saç baxımı": ["Şampun və balzam", "Saç maskası", "Fen və ütülər"],
    },
    "Ev və Bağ": {
        "Mətbəx": ["Qab-qacaq", "Termos və stəkan", "Mətbəx texnikası", "Təşkilatçılar"],
        "Tekstil": ["Yataq dəsti", "Dəsmal", "Pərdə", "Xalça"],
        "Dekor": ["Vaza və şam", "Saat və tablo", "Güzgü", "İşıqlandırma"],
        "Mebel": ["Masa və stul", "Rəf və şkaf", "Kreslo"],
    },
    "Uşaq və Oyuncaq": {
        "Oyuncaqlar": ["Öyrədici", "Konstruktor", "Yumşaq oyuncaq", "Maşın və fiqurlar"],
        "Körpə baxımı": ["Qidalanma", "Araba və oturacaq", "Gigiyena"],
        "Məktəb": ["Dəftər və qələm", "Rəsm dəsti", "Qələm qabı"],
    },
    "Avtomobil": {
        "Avto aksesuarlar": ["Salon aksesuarları", "Telefon tutacağı", "Oturacaq örtüyü", "Ətirlər"],
        "Avto baxım": ["Təmizləyicilər", "Şampun və mum", "Mikrofiber bezlər"],
        "Avto elektronika": ["Videoregistrator", "Şarj adapteri", "Parkinq sensoru"],
    },
    "İdman və Hobbi": {
        "Fitness": ["İdman alətləri", "Mat və lentlər", "Su qabı", "İdman çantası"],
        "Açıq hava": ["Çadır və düşərgə", "Velosiped aksesuarı", "Balıqçılıq"],
        "Kitab və Hədiyyə": ["Kitablar", "Hədiyyə qutusu", "Oyunlar"],
    },
    "Qida və İçki": {
        "Şirniyyat": ["Şokolad", "Tort və piroq", "Quru meyvə"],
        "İçkilər": ["Çay", "Qəhvə", "Sağlam içkilər"],
    },
    "Digər": {
        "Ümumi": ["Digər"],
    },
}


def _flatten() -> list[str]:
    out: list[str] = []
    for main, subs in CATEGORY_TREE.items():
        if main == "Digər":
            out.append("Digər")
            continue
        for sub, items in subs.items():
            for leaf in items:
                out.append(f"{main} > {sub} > {leaf}")
    return out


ALL_CATEGORIES: list[str] = _flatten()
_LOWER_FULL = {c.lower(): c for c in ALL_CATEGORIES}
_LEAF_TO_FULL: dict[str, str] = {}
_SUB_TO_DEFAULT: dict[str, str] = {}

for _main, _subs in CATEGORY_TREE.items():
    if _main == "Digər":
        continue
    for _sub, _items in _subs.items():
        _SUB_TO_DEFAULT[_sub.lower()] = f"{_main} > {_sub}"
        for _leaf in _items:
            _LEAF_TO_FULL.setdefault(_leaf.lower(), f"{_main} > {_sub} > {_leaf}")


def category_prompt_list() -> str:
    """AI promptu üçün bütün rəsmi 3-səviyyəli siyahı."""
    return "\n".join(f"- {c}" for c in ALL_CATEGORIES)


def normalize_category(raw: str) -> str:
    """AI cavabını yalnız rəsmi ağacdakı kateqoriyaya uyğunlaşdırır."""
    text = (raw or "").strip()
    if not text:
        return "Digər"
    low = text.lower()
    if low in _LOWER_FULL:
        return _LOWER_FULL[low]
    if low in _LEAF_TO_FULL:
        return _LEAF_TO_FULL[low]
    if low in _SUB_TO_DEFAULT:
        return _SUB_TO_DEFAULT[low]
    for leaf_low, full in _LEAF_TO_FULL.items():
        if len(leaf_low) >= 4 and (leaf_low in low or low in leaf_low):
            return full
    for sub_low, full in _SUB_TO_DEFAULT.items():
        if len(sub_low) >= 4 and sub_low in low:
            return full
    for main in CATEGORY_TREE:
        if main.lower() in low:
            return main
    return "Digər"


def parse_category_path(raw: str) -> list[str]:
    """'Elektronika > Telefonlar > Telefon üzlüyü' → ['Elektronika', 'Telefonlar', 'Telefon üzlüyü']."""
    parts = [p.strip() for p in (raw or "Digər").split(">") if p.strip()]
    return parts or ["Digər"]