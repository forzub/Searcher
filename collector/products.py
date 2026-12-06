"""What to look for. Each product: the search queries sent to the shops, a matcher that
decides whether a shop title really is this product, and a 'kind' - the same item across
chains (brand + size), so prices of identical goods can be compared.

To add a product: add an entry to PRODUCTS. Keep the matcher strict: shop searches return
plenty of look-alikes (chips "with sour cream flavour", pizza + Coca-Cola combos ...).
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------- size parsing

_NUM = r"(\d+(?:[.,]\d+)?)"
WEIGHT_RE = re.compile(_NUM + r"\s*(кг|г|kg|g)(?![\w])", re.I)
VOLUME_RE = re.compile(_NUM + r"\s*(мл|л|ml|l)(?![\w])", re.I)
MULTIPACK_RE = re.compile(r"\b\d+\s*шт\b|\b\d+\s*[xх×*]\s*\d", re.I)


def grams(title: str) -> float | None:
    m = WEIGHT_RE.search(title)
    if not m:
        return None
    v = float(m.group(1).replace(",", "."))
    return v * 1000 if m.group(2).lower() in ("кг", "kg") else v


def litres(title: str) -> float | None:
    m = VOLUME_RE.search(title)
    if not m:
        return None
    v = float(m.group(1).replace(",", "."))
    return v / 1000 if m.group(2).lower() in ("мл", "ml") else v


def _fmt_l(v: float) -> str:
    return f"{v:g}".replace(".", ",") + " л"


# ---------------------------------------------------------------- Nuts bars

NUTS_BAR_RE = re.compile(
    r"^\s*(батончик|цукерк[аи])\s+(\d+\s*г\s+)?(nestl\S*\s+)?(nuts|натс)(®)?(?![\w&])", re.I)


def nuts_kind(title: str):
    t = title.lower()
    flavour, label = "classic", "класичний"
    for key, words, lab in [
        ("duo", ["duo", "дуо", "2*30"], "Duo"),
        ("king", ["king"], "King"),
        ("mango", ["манго", "mango"], "манго"),
        ("watermelon", ["кавун", "watermelon"], "кавун"),
        ("strawberry", ["полуниц", "strawberry"], "полуниця"),
        ("white", ["білий", "біла", "white"], "білий"),
        ("protein", ["protein", "протеїн"], "протеїн"),
    ]:
        if any(w in t for w in words):
            flavour, label = key, lab
            break
    g = grams(title) or 42
    if flavour == "duo":
        g = 60
    return f"{flavour}-{g:g}", f"{label} {g:g} г"


# ---------------------------------------------------------------- sour cream 15%

SMETANA_RE = re.compile(r"^\s*сметана\b", re.I)
FAT15_RE = re.compile(r"(?<![\d,.])15\s*%")
_SMETANA_NOISE = re.compile(
    r"[«»\"®™]|\bп/\S*|\bстакан\w*|\bcтакан\w*|\bплівк\w*|\bпакет\w*|\bвідро\b|\(п\)|"
    r"\d+(?:[.,]\d+)?\s*(кг|г)\b|15\s*%|\bсметана\b|,", re.I)
# Latin look-alike letters that shops mix into Cyrillic brand names.
_LOOKALIKE = str.maketrans("aceiopxyACEIOPXYK", "асеіорхуАСЕІОРХУК")


def smetana_match(title: str) -> bool:
    return bool(SMETANA_RE.search(title) and FAT15_RE.search(title) and grams(title))


def _fmt_g(g: float) -> str:
    return f"{g / 1000:g}".replace(".", ",") + " кг" if g >= 1000 else f"{g:g} г"


def smetana_kind(title: str):
    g = grams(title)
    words = _SMETANA_NOISE.sub(" ", title).split()
    # In Cyrillic words, replace Latin look-alike letters ("Галичанськa" with a Latin "a").
    words = [w.translate(_LOOKALIKE) if re.search(r"[а-яіїєґ]", w, re.I) else w for w in words]
    brand = " ".join(words).strip(" -") or "без бренду"
    # Word order does not matter: "органічна термостатна" == "термостатна органічна".
    key = " ".join(sorted(w.lower() for w in brand.split()))
    return f"{key}-{g:g}", f"{brand} {_fmt_g(g)}"


# ---------------------------------------------------------------- Coca-Cola 1.25 l

COLA_RE = re.compile(r"coca[\s-]?cola|кока[\s-]?кола", re.I)
COLA_EXCLUDE = re.compile(r"\+|слабоалког|віск|whisk|jack|plus\s+coffee|набір|подарун", re.I)
COLA_LITRES = 1.25


def cola_match(title: str) -> bool:
    return bool(re.match(r"^\s*(напій|нaпій)", title, re.I) and COLA_RE.search(title)
                and not COLA_EXCLUDE.search(title) and not MULTIPACK_RE.search(title)
                and litres(title) == COLA_LITRES)


def cola_kind(title: str):
    t = title.lower()
    for key, words, lab in [("zero", ["zero", "зеро"], "Zero"), ("cherry", ["cherry", "вишн"], "Cherry"),
                            ("vanilla", ["vanilla", "ваніл"], "Vanilla")]:
        if any(w in t for w in words):
            return f"{key}-{COLA_LITRES:g}", f"{lab} {_fmt_l(COLA_LITRES)}"
    return f"original-{COLA_LITRES:g}", f"класична {_fmt_l(COLA_LITRES)}"


# ---------------------------------------------------------------- Nestea peach

def nestea_match(title: str) -> bool:
    return bool(re.search(r"\bnestea\b|нести", title, re.I) and re.search(r"персик|peach", title, re.I)
                and litres(title) and not MULTIPACK_RE.search(title))


def nestea_kind(title: str):
    v = litres(title)
    zero = bool(re.search(r"zero|без\s+цукру", title, re.I))
    return f"{'zero' if zero else 'regular'}-{v:g}", f"{'Zero Sugar ' if zero else ''}{_fmt_l(v)}"


# ---------------------------------------------------------------- registry

PRODUCTS = {
    "nuts": {
        "name": "Батончики Nuts",
        "queries": ["nuts"],
        "match": lambda t: bool(NUTS_BAR_RE.search(t)),
        "kind": nuts_kind,
        "unit": None,
        "price_range": (5, 400),
    },
    "smetana15": {
        "name": "Сметана 15%",
        "queries": ["сметана 15%"],
        "match": smetana_match,
        "kind": smetana_kind,
        "unit": "kg",
        "price_range": (10, 600),
    },
    "cola": {
        "name": "Coca-Cola 1,25 л",
        "queries": ["coca-cola"],
        "match": cola_match,
        "kind": cola_kind,
        "unit": "l",
        "price_range": (15, 300),
    },
    "nestea": {
        "name": "Nestea персик",
        "queries": ["nestea"],
        "match": nestea_match,
        "kind": nestea_kind,
        "unit": "l",
        "price_range": (10, 300),
    },
}


def unit_amount(product: dict, title: str) -> float | None:
    """Kilograms or litres in one item, for price per kg / per litre."""
    if product["unit"] == "kg":
        g = grams(title)
        return g / 1000 if g else None
    if product["unit"] == "l":
        return litres(title)
    return None
