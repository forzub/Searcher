"""Collects prices and discounts on Nestle Nuts bars from Ukrainian retail chains,
checks every offer and writes site/data/offers.json for the web app.

Sources:
  * zakaz.ua platform  - Novus, METRO, Auchan, Tavria V, MegaMarket, EKO and others
                         (per store: price, old price, promo end date, stock flag, coords)
  * Silpo API          - every branch (price, old price, stock count, coords)
  * ATB website search - online price of the chain (no per-store data)

Python stdlib only. Usage:
  python collector/collect.py [--out site/data/offers.json] [--prev URL_OR_PATH]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import html
import json
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

UA = "Mozilla/5.0 (compatible; bar-deals-monitor/1.0)"
TIMEOUT = 25
WORKERS = 6
NOW = datetime.now(timezone.utc)

# How long an offer from a source that failed in this run is still shown (marked stale).
STALE_KEEP = timedelta(hours=36)
# Sanity bounds for the price of one item, UAH.
MIN_PRICE, MAX_PRICE = 5, 400
# A discount above this is suspicious and is flagged, not trusted blindly.
SUSPICIOUS_DISCOUNT = 60
# Old price this much above the market's regular price looks inflated.
INFLATED_OLD_PRICE = 1.25


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def fetch(url: str, retries: int = 2) -> bytes:
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "uk"})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}")


def fetch_json(url: str):
    return json.loads(fetch(url).decode("utf-8"))


# ---------------------------------------------------------------- product matching

# The product type comes first in Ukrainian shop titles: "Батончик NUTS® ...",
# "Батончик NESTLÉ® NUTS® Duo 60г", "Цукерки Nuts Duo ...", "Цукерка 42г Nestle Nuts".
# Everything else with "nuts" in it (Victoria Nuts pistachios, Nuts&Berries, Vardiani Nuts,
# Cannoli Choco Nuts, Millennium Golden Nuts...) is a different product.
NUTS_BAR_RE = re.compile(
    r"^\s*(батончик|цукерк[аи])\s+(\d+\s*г\s+)?(nestl\S*\s+)?(nuts|натс)(®)?(?![\w&])", re.I)


def is_nuts_bar(title: str) -> bool:
    return bool(NUTS_BAR_RE.search(title))


def product_kind(title: str) -> str:
    """Normalised product key so the same bar can be compared across chains."""
    t = title.lower()
    flavour = "classic"
    for key, words in {
        "duo": ["duo", "дуо", "2*30"],
        "king": ["king"],
        "mango": ["манго", "mango"],
        "watermelon": ["кавун", "watermelon"],
        "strawberry": ["полуниц", "strawberry"],
        "white": ["білий", "біла", "white"],
        "protein": ["protein", "протеїн"],
    }.items():
        if any(w in t for w in words):
            flavour = key
            break
    m = re.search(r"(\d{2,3})\s*(г|g)\b", t)
    grams = m.group(1) if m else "42"
    if flavour == "duo":
        grams = "60"
    return f"{flavour}-{grams}"


# ---------------------------------------------------------------- sources

def src_zakaz():
    stores = fetch_json("https://stores-api.zakaz.ua/stores/")
    stores = [s for s in stores if s.get("is_active")]
    offers, store_out, errors = [], {}, 0

    def one(s):
        q = urllib.parse.quote("nuts")
        return s, fetch_json(f"https://stores-api.zakaz.ua/stores/{s['id']}/products/search/?q={q}&per_page=60")

    with cf.ThreadPoolExecutor(WORKERS) as ex:
        futs = [ex.submit(one, s) for s in stores]
        for f in cf.as_completed(futs):
            try:
                s, data = f.result()
            except Exception as e:  # noqa: BLE001
                errors += 1
                log("zakaz:", e)
                continue
            found = False
            for p in data.get("results", []):
                if not is_nuts_bar(p.get("title", "")):
                    continue
                found = True
                d = p.get("discount") or {}
                price = p["price"] / 100
                old = d.get("old_price", 0) / 100 if d.get("status") else None
                offers.append({
                    "source": "zakaz",
                    "chain": s["retail_chain"],
                    "store": "z:" + s["id"],
                    "title": p["title"],
                    "sku": p.get("ean"),
                    "price": price,
                    "old_price": old if old and old > price else None,
                    "promo_until": d.get("due_date") if d.get("status") else None,
                    "in_stock": bool(p.get("in_stock")),
                    "stock": None,
                    "url": p.get("web_url"),
                })
            if found:
                a = s.get("address") or {}
                c = a.get("coords") or {}
                store_out["z:" + s["id"]] = {
                    "chain": s["retail_chain"],
                    "name": s["name"],
                    "city": a.get("city") or s.get("city"),
                    "address": " ".join(x for x in [a.get("street"), a.get("building")] if x),
                    "lat": c.get("lat"),
                    "lng": c.get("lng"),
                }
    if errors and errors == len(stores):
        raise RuntimeError("all zakaz.ua store requests failed")
    return offers, store_out, {"stores_checked": len(stores) - errors, "store_errors": errors}


def src_silpo():
    base = "https://sf-ecom-api.silpo.ua/v1/uk/branches"
    branches = fetch_json(base + "?limit=1000&offset=0")["items"]
    offers, store_out, errors = [], {}, 0

    def one(b):
        q = urllib.parse.quote("nuts")
        return b, fetch_json(f"{base}/{b['branchId']}/products?limit=60&offset=0&search={q}")

    with cf.ThreadPoolExecutor(WORKERS) as ex:
        futs = [ex.submit(one, b) for b in branches]
        for f in cf.as_completed(futs):
            try:
                b, data = f.result()
            except Exception as e:  # noqa: BLE001
                errors += 1
                log("silpo:", e)
                continue
            found = False
            for p in data.get("items", []):
                title = p.get("title", "")
                if not is_nuts_bar(title):
                    continue
                found = True
                price = p.get("displayPrice") or p.get("price")
                old = p.get("displayOldPrice") or p.get("oldPrice")
                stock = p.get("stock")
                ratio = p.get("displayRatio")
                offers.append({
                    "source": "silpo",
                    "chain": "silpo",
                    "store": "s:" + b["branchId"],
                    "title": f"{title} {ratio}" if ratio and ratio not in title else title,
                    "sku": str(p.get("externalProductId") or p.get("id")),
                    "price": float(price),
                    "old_price": float(old) if old and float(old) > float(price) else None,
                    "promo_until": None,
                    "in_stock": bool(stock and stock > 0),
                    "stock": stock,
                    "url": f"https://silpo.ua/product/{p.get('slug')}",
                })
            if found:
                store_out["s:" + b["branchId"]] = {
                    "chain": "silpo",
                    "name": "Сільпо",
                    "city": b.get("cityFull") or "",
                    "address": b.get("addressFull") or "",
                    "lat": float(b["latitude"]) if b.get("latitude") else None,
                    "lng": float(b["longitude"]) if b.get("longitude") else None,
                }
    if errors and errors == len(branches):
        raise RuntimeError("all Silpo branch requests failed")
    silpo_promo_dates(offers)
    return offers, store_out, {"stores_checked": len(branches) - errors, "store_errors": errors}


def silpo_promo_dates(offers):
    """The branch search has no promo end date; the product card of the API has it in
    promotionsDetails[].stopAt. One request per discounted product. (silpo.ua pages
    themselves answer 403 to GitHub's servers, the API does not.)"""
    slugs = {o["url"].rsplit("/", 1)[-1] for o in offers if o["old_price"]}
    for slug in slugs:
        try:
            card = fetch_json("https://sf-ecom-api.silpo.ua/v1/uk/branches/"
                              f"00000000-0000-0000-0000-000000000000/products/{slug}")
        except Exception as e:  # noqa: BLE001
            log("silpo promo date:", e)
            continue
        stops = [p.get("stopAt") for p in card.get("promotionsDetails") or [] if p.get("stopAt")]
        if not stops:
            continue
        until = min(stops)[:10]  # the earliest-ending promo, as a date (its last day)
        for o in offers:
            if o["old_price"] and o["url"].endswith("/" + slug):
                o["promo_until"] = until


ATB_CARD_RE = re.compile(r'<article class="\s*catalog-item.*?</article>', re.S)


def src_atb():
    page = fetch("https://www.atbmarket.com/sch?query=nuts").decode("utf-8", "replace")
    cards = ATB_CARD_RE.findall(page)
    if "catalog-list" not in page:
        raise RuntimeError("ATB page layout not recognised")
    offers = []
    for c in cards:
        m = re.search(r'catalog-item__title[^>]*>\s*<a href="([^"]+)">([^<]+)</a>', c)
        if not m:
            continue
        url, title = m.group(1), html.unescape(m.group(2)).strip()
        if not is_nuts_bar(title):
            continue
        top = re.search(r'<data value="([\d.]+)" class="product-price__top"', c)
        bottom = re.search(r'<data value="([\d.]+)" class="product-price__bottom"', c)
        if not top:
            continue
        price = float(top.group(1))
        old = float(bottom.group(1)) if bottom else None
        offers.append({
            "source": "atb",
            "chain": "atb",
            "store": "atb:online",
            "title": title,
            "sku": (re.search(r'data-productid="(\d+)"', c) or [None, None])[1],
            "price": price,
            "old_price": old if old and old > price else None,
            "promo_until": None,
            # ATB search lists only products that can be bought; the card has a cart button then.
            "in_stock": "b-addToCart" in c,
            "stock": None,
            "url": urllib.parse.urljoin("https://www.atbmarket.com", url),
        })
    stores = {"atb:online": {"chain": "atb", "name": "АТБ (ціна на сайті)", "city": "", "address": "",
                             "lat": None, "lng": None}}
    return offers, stores, {"stores_checked": 1, "store_errors": 0}


SOURCES = {"zakaz": src_zakaz, "silpo": src_silpo, "atb": src_atb}


# ---------------------------------------------------------------- verification

def offer_key(o) -> str:
    return f"{o['store']}|{o['sku'] or o['title']}"


def verify(offers: list[dict]) -> None:
    """Adds 'kind', 'discount', 'status' and 'flags' to every offer, in place."""
    for o in offers:
        o["kind"] = product_kind(o["title"])

    # Regular (non-promo) market price of each product kind: the median per chain first,
    # then the median across chains, so a chain with hundreds of stores counts once.
    per_chain: dict[tuple[str, str], list[float]] = {}
    for o in offers:
        reg = o["old_price"] or o["price"]
        if MIN_PRICE <= reg <= MAX_PRICE:
            per_chain.setdefault((o["kind"], o["chain"]), []).append(reg)
    regular: dict[str, list[float]] = {}
    for (kind, _), v in per_chain.items():
        regular.setdefault(kind, []).append(statistics.median(v))
    market = {k: statistics.median(v) for k, v in regular.items()}

    for o in offers:
        flags = []
        price, old = o["price"], o["old_price"]
        if not (MIN_PRICE <= price <= MAX_PRICE):
            flags.append("price_out_of_range")
        disc = round((old - price) / old * 100) if old else 0
        o["discount"] = disc
        if disc >= SUSPICIOUS_DISCOUNT:
            flags.append("suspicious_discount")
        m = market.get(o["kind"])
        o["market_price"] = round(m, 2) if m else None
        if old and m and old > m * INFLATED_OLD_PRICE:
            flags.append("inflated_old_price")  # "discount" from a price nobody charges
        if m and not old and price < m * 0.85:
            flags.append("cheaper_than_market")  # cheap without a declared promo
        if o["promo_until"]:
            try:
                until = datetime.fromisoformat(o["promo_until"].replace("Z", "+00:00"))
                if until.tzinfo is None:
                    until = until.replace(tzinfo=timezone.utc)
                # due_date is the last day of the promo; it expires at the end of that day.
                if until + timedelta(days=1) < NOW:
                    flags.append("promo_expired")
            except ValueError:
                flags.append("bad_promo_date")

        if "price_out_of_range" in flags or "promo_expired" in flags:
            status = "invalid"
        elif not o["in_stock"]:
            status = "out_of_stock"
        elif disc > 0 or "cheaper_than_market" in flags:
            status = "deal"
        else:
            status = "regular"
        o["status"] = status
        o["flags"] = flags


def load_prev(src: str | None) -> dict:
    if not src:
        return {}
    try:
        if src.startswith("http"):
            return json.loads(fetch(src, retries=1).decode("utf-8"))
        p = Path(src)
        return json.loads(p.read_text("utf-8")) if p.exists() else {}
    except Exception as e:  # noqa: BLE001
        log("previous data not loaded:", e)
        return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site/data/offers.json")
    ap.add_argument("--prev", default=None, help="previous offers.json (URL or path) for history")
    ap.add_argument("--only", nargs="*", choices=list(SOURCES), help="run only these sources")
    args = ap.parse_args()

    prev = load_prev(args.prev or args.out)
    prev_offers = {offer_key(o): o for o in prev.get("offers", [])}
    prev_stores = prev.get("stores", {})
    now_iso = NOW.isoformat(timespec="seconds")

    offers, stores, status = [], {}, {}
    for name, fn in SOURCES.items():
        if args.only and name not in args.only:
            continue
        t0 = time.time()
        try:
            o, s, info = fn()
            for x in o:
                x["checked_at"] = now_iso
                x["stale"] = False
            offers += o
            stores.update(s)
            status[name] = {"ok": True, "offers": len(o), "checked_at": now_iso,
                            "seconds": round(time.time() - t0, 1), **info}
            log(f"{name}: {len(o)} offers in {len(s)} stores, {time.time() - t0:.0f}s")
        except Exception as e:  # noqa: BLE001
            log(f"{name}: FAILED {e}")
            # Keep the last confirmed data of a failed source for a while, marked stale.
            kept = [x for x in prev.get("offers", []) if x.get("source") == name
                    and NOW - datetime.fromisoformat(x["checked_at"]) < STALE_KEEP]
            for x in kept:
                x["stale"] = True
                if x["store"] in prev_stores:
                    stores[x["store"]] = prev_stores[x["store"]]
            offers += kept
            prev_status = (prev.get("sources") or {}).get(name, {})
            status[name] = {"ok": False, "error": str(e)[:300], "offers": len(kept),
                            "checked_at": prev_status.get("checked_at")}

    # History: when an offer was first seen and since when its current price holds.
    for o in offers:
        p = prev_offers.get(offer_key(o))
        o["first_seen"] = (p or {}).get("first_seen", o["checked_at"])
        same_price = p and p.get("price") == o["price"]
        o["price_since"] = (p or {}).get("price_since", o["checked_at"]) if same_price else o["checked_at"]

    verify(offers)

    out = {
        "generated_at": now_iso,
        "sources": status,
        "stores": stores,
        "offers": sorted(offers, key=lambda x: (-x["discount"], x["price"])),
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), "utf-8")
    deals = sum(1 for o in offers if o["status"] == "deal")
    log(f"total {len(offers)} offers, {deals} deals in stock -> {args.out}")
    if not any(s["ok"] for s in status.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
