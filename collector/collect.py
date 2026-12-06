"""Collects prices and discounts on the products in products.py from Ukrainian retail
chains, checks every offer and writes site/data/<product>.json for the web app.

Sources:
  * zakaz.ua platform  - Novus, METRO, Auchan, Tavria V, MegaMarket, EKO and others
                         (per store: price, old price, promo end date, stock flag, coords)
  * Silpo API          - every branch (price, old price, stock count, coords, promo dates)
  * ATB website search - online price of the chain (no per-store data)

Python stdlib only. Usage:
  python collector/collect.py [--out-dir site/data] [--prev URL_OR_DIR]
                              [--only SOURCE ...] [--products ID ...]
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

sys.path.insert(0, str(Path(__file__).parent))
from products import PRODUCTS, unit_amount  # noqa: E402

UA = "Mozilla/5.0 (compatible; deals-monitor/1.0)"
TIMEOUT = 25
WORKERS = 6
NOW = datetime.now(timezone.utc)

# How long an offer from a source that failed in this run is still shown (marked stale).
STALE_KEEP = timedelta(hours=36)
# A discount above this is suspicious and is flagged, not trusted blindly.
SUSPICIOUS_DISCOUNT = 60
# Old price this much above the market's regular price looks inflated.
INFLATED_OLD_PRICE = 1.25

SILPO_API = "https://sf-ecom-api.silpo.ua/v1/uk/branches"
SILPO_DEFAULT_BRANCH = "00000000-0000-0000-0000-000000000000"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def fetch(url: str, retries: int = 2) -> bytes:
    last = None
    attempt = 0
    while True:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "uk"})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            limited = getattr(e, "code", None) == 429
            # "Too many requests": back off longer and try more times than for other errors.
            if attempt >= (retries + 3 if limited else retries):
                break
            wait = 1.5 * (attempt + 1)
            if limited:
                try:
                    wait = max(float(e.headers.get("Retry-After") or 0), 5.0 * (attempt + 1))
                except (TypeError, ValueError):
                    wait = 5.0 * (attempt + 1)
            time.sleep(min(wait, 60))
            attempt += 1
    raise RuntimeError(f"{url}: {last}")


def fetch_json(url: str):
    return json.loads(fetch(url).decode("utf-8"))


def matching(title: str, products: dict) -> list[str]:
    return [pid for pid, p in products.items() if p["match"](title)]


def run_parallel(jobs, fn, workers=WORKERS):
    """Runs fn(job) for every job; yields (job, result). Failed jobs end up in
    run_parallel.failed (read it after the loop)."""
    failed = []
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fn, j): j for j in jobs}
        for f in cf.as_completed(futs):
            try:
                yield futs[f], f.result()
            except Exception as e:  # noqa: BLE001
                failed.append(futs[f])
                log("  request failed:", e)
    run_parallel.failed = failed


# ---------------------------------------------------------------- sources
# Each source returns (offers, stores, info). Every offer carries 'product'.

def src_zakaz(products):
    stores = [s for s in fetch_json("https://stores-api.zakaz.ua/stores/") if s.get("is_active")]
    queries = sorted({q for p in products.values() for q in p["queries"]})
    jobs = [(s, q) for s in stores for q in queries]
    offers, store_out, seen = [], {}, set()

    def one(job):
        s, q = job
        return fetch_json(f"https://stores-api.zakaz.ua/stores/{s['id']}/products/search/"
                          f"?q={urllib.parse.quote(q)}&per_page=100")

    # zakaz.ua answers 429 to many parallel requests from one address: keep it gentle.
    for (s, _), data in run_parallel(jobs, one, workers=3):
        sid = "z:" + s["id"]
        for p in data.get("results", []):
            for pid in matching(p.get("title", ""), products):
                if (sid, pid, p.get("ean")) in seen:
                    continue
                seen.add((sid, pid, p.get("ean")))
                d = p.get("discount") or {}
                price = p["price"] / 100
                old = d.get("old_price", 0) / 100 if d.get("status") else None
                offers.append({
                    "product": pid, "source": "zakaz", "chain": s["retail_chain"], "store": sid,
                    "title": p["title"], "sku": p.get("ean"),
                    "price": price, "old_price": old if old and old > price else None,
                    "promo_until": d.get("due_date") if d.get("status") else None,
                    "in_stock": bool(p.get("in_stock")), "stock": None, "url": p.get("web_url"),
                })
                if sid not in store_out:
                    a = s.get("address") or {}
                    c = a.get("coords") or {}
                    store_out[sid] = {
                        "chain": s["retail_chain"], "name": s["name"], "city": a.get("city") or s.get("city"),
                        "address": " ".join(x for x in [a.get("street"), a.get("building")] if x),
                        "lat": c.get("lat"), "lng": c.get("lng"),
                    }
    failed = run_parallel.failed
    if len(failed) == len(jobs):
        raise RuntimeError("all zakaz.ua requests failed")
    return offers, store_out, {"stores_checked": len(stores), "request_errors": len(failed),
                               "failed_stores": sorted({"z:" + s["id"] for s, _ in failed})}


def src_silpo(products):
    branches = fetch_json(SILPO_API + "?limit=1000&offset=0")["items"]
    queries = sorted({q for p in products.values() for q in p["queries"]})
    jobs = [(b, q) for b in branches for q in queries]
    offers, store_out, seen = [], {}, set()

    def one(job):
        b, q = job
        return fetch_json(f"{SILPO_API}/{b['branchId']}/products?limit=100&offset=0&search={urllib.parse.quote(q)}")

    for (b, _), data in run_parallel(jobs, one):
        sid = "s:" + b["branchId"]
        for p in data.get("items", []):
            title = p.get("title", "")
            ratio = p.get("displayRatio")
            if ratio and ratio != "шт" and ratio not in title:
                title = f"{title} {ratio}"
            for pid in matching(title, products):
                sku = str(p.get("externalProductId") or p.get("id"))
                if (sid, pid, sku) in seen:
                    continue
                seen.add((sid, pid, sku))
                price = float(p.get("displayPrice") or p.get("price"))
                old = p.get("displayOldPrice") or p.get("oldPrice")
                stock = p.get("stock")
                offers.append({
                    "product": pid, "source": "silpo", "chain": "silpo", "store": sid,
                    "title": title, "sku": sku,
                    "price": price, "old_price": float(old) if old and float(old) > price else None,
                    "promo_until": None, "in_stock": bool(stock and stock > 0), "stock": stock,
                    "url": f"https://silpo.ua/product/{p.get('slug')}",
                })
                if sid not in store_out:
                    store_out[sid] = {
                        "chain": "silpo", "name": "Сільпо", "city": b.get("cityFull") or "",
                        "address": b.get("addressFull") or "",
                        "lat": float(b["latitude"]) if b.get("latitude") else None,
                        "lng": float(b["longitude"]) if b.get("longitude") else None,
                    }
    failed = run_parallel.failed
    if len(failed) == len(jobs):
        raise RuntimeError("all Silpo requests failed")
    silpo_promo_dates(offers)
    return offers, store_out, {"stores_checked": len(branches), "request_errors": len(failed),
                               "failed_stores": sorted({"s:" + b["branchId"] for b, _ in failed})}


def silpo_promo_dates(offers):
    """The branch search has no promo end date; the product card of the API has it in
    promotionsDetails[].stopAt. One request per discounted product. (silpo.ua pages
    themselves answer 403 to GitHub's servers, the API does not.)"""
    slugs = {o["url"].rsplit("/", 1)[-1] for o in offers if o["old_price"]}
    for slug in slugs:
        try:
            card = fetch_json(f"{SILPO_API}/{SILPO_DEFAULT_BRANCH}/products/{slug}")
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


def src_atb(products):
    offers = []
    queries = sorted({q for p in products.values() for q in p["queries"]})
    seen = set()
    recognised = 0
    page = ""
    for q in queries:
        page = fetch("https://www.atbmarket.com/sch?query=" + urllib.parse.quote(q)).decode("utf-8", "replace")
        # A search with no results has no product list; only fail if no page looks familiar.
        if "catalog-list" in page:
            recognised += 1
        for c in ATB_CARD_RE.findall(page):
            m = re.search(r'catalog-item__title[^>]*>\s*<a href="([^"]+)">([^<]+)</a>', c)
            top = re.search(r'<data value="([\d.]+)" class="product-price__top"', c)
            if not m or not top:
                continue
            url, title = m.group(1), html.unescape(m.group(2)).strip()
            bottom = re.search(r'<data value="([\d.]+)" class="product-price__bottom"', c)
            price = float(top.group(1))
            old = float(bottom.group(1)) if bottom else None
            sku = (re.search(r'data-productid="(\d+)"', c) or [None, None])[1]
            for pid in matching(title, products):
                if (pid, sku or title) in seen:
                    continue
                seen.add((pid, sku or title))
                offers.append({
                    "product": pid, "source": "atb", "chain": "atb", "store": "atb:online",
                    "title": title, "sku": sku,
                    "price": price, "old_price": old if old and old > price else None,
                    "promo_until": None,
                    # ATB search lists only products that can be bought; the card has a cart button then.
                    "in_stock": "b-addToCart" in c, "stock": None,
                    "url": urllib.parse.urljoin("https://www.atbmarket.com", url),
                })
    if not recognised:
        title = re.search(r"<title>(.*?)</title>", page, re.S)
        raise RuntimeError(f"ATB page layout not recognised ({len(page)} bytes, title: "
                           f"{(title.group(1).strip() if title else '-')[:80]!r})")
    stores = {"atb:online": {"chain": "atb", "name": "АТБ (ціна на сайті)", "city": "", "address": "",
                             "lat": None, "lng": None}}
    return offers, stores, {"stores_checked": 1, "request_errors": 0}


SOURCES = {"zakaz": src_zakaz, "silpo": src_silpo, "atb": src_atb}


# ---------------------------------------------------------------- verification

def offer_key(o) -> str:
    return f"{o['store']}|{o['sku'] or o['title']}"


def verify(product: dict, offers: list[dict]) -> None:
    """Adds kind, unit price, discount, status and flags to every offer, in place."""
    lo, hi = product["price_range"]
    for o in offers:
        o["kind"], o["kind_label"] = product["kind"](o["title"])
        amount = unit_amount(product, o["title"])
        o["unit_price"] = round(o["price"] / amount, 2) if amount else None

    # Regular (non-promo) market price of each kind: the median per chain first, then the
    # median across chains, so a chain with hundreds of stores counts once.
    per_chain: dict[tuple[str, str], list[float]] = {}
    for o in offers:
        reg = o["old_price"] or o["price"]
        if lo <= reg <= hi:
            per_chain.setdefault((o["kind"], o["chain"]), []).append(reg)
    regular: dict[str, list[float]] = {}
    for (kind, _), v in per_chain.items():
        regular.setdefault(kind, []).append(statistics.median(v))
    market = {k: statistics.median(v) for k, v in regular.items()}
    chains_with = {k: len(v) for k, v in regular.items()}

    for o in offers:
        flags = []
        price, old = o["price"], o["old_price"]
        if not (lo <= price <= hi):
            flags.append("price_out_of_range")
        disc = round((old - price) / old * 100) if old else 0
        o["discount"] = disc
        if disc >= SUSPICIOUS_DISCOUNT:
            flags.append("suspicious_discount")
        m = market.get(o["kind"])
        # A market price needs at least two chains; one chain is only its own price.
        o["market_price"] = round(m, 2) if m and chains_with.get(o["kind"], 0) >= 2 else None
        if old and o["market_price"] and old > o["market_price"] * INFLATED_OLD_PRICE:
            flags.append("inflated_old_price")  # "discount" from a price nobody charges
        if o["market_price"] and not old and price < o["market_price"] * 0.85:
            flags.append("cheaper_than_market")  # cheap without a declared promo
        if o["promo_until"]:
            try:
                until = datetime.fromisoformat(o["promo_until"].replace("Z", "+00:00"))
                if until.tzinfo is None:
                    until = until.replace(tzinfo=timezone.utc)
                # The date is the last day of the promo; it expires at the end of that day.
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


# ---------------------------------------------------------------- compact file format
# A product file has hundreds of stores x dozens of items. To keep it small, item fields
# live once in "items", store ids once in "store_ids", and offers refer to them by index;
# fields with default values (null, false, [], 0) are left out.

ITEM_FIELDS = ("title", "url", "sku", "kind", "kind_label", "market_price", "source", "chain")


def pack(doc: dict) -> dict:
    store_ids = list(doc["stores"])
    store_ix = {s: i for i, s in enumerate(store_ids)}
    items, item_ix, offers = [], {}, []
    for o in doc["offers"]:
        item = {k: o.get(k) for k in ITEM_FIELDS}
        key = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if key not in item_ix:
            item_ix[key] = len(items)
            items.append(item)
        packed = {"i": item_ix[key], "s": store_ix[o["store"]]}
        for k, v in o.items():
            if k in ITEM_FIELDS or k == "store" or v in (None, False, [], 0):
                continue
            if k == "checked_at" and v == doc["generated_at"]:
                continue
            packed[k] = v
        offers.append(packed)
    return {**doc, "store_ids": store_ids, "items": items, "offers": offers}


def unpack(doc: dict) -> dict:
    if "items" not in doc:
        return doc
    offers = []
    for p in doc["offers"]:
        o = {"price": 0, "old_price": None, "promo_until": None, "in_stock": False, "stock": None,
             "discount": 0, "flags": [], "stale": False, "checked_at": doc["generated_at"]}
        o.update(doc["items"][p["i"]])
        o["store"] = doc["store_ids"][p["s"]]
        o.update({k: v for k, v in p.items() if k not in ("i", "s")})
        offers.append(o)
    return {**doc, "offers": offers}


def load_json(src: str) -> dict:
    try:
        if src.startswith("http"):
            return json.loads(fetch(src, retries=1).decode("utf-8"))
        p = Path(src)
        return json.loads(p.read_text("utf-8")) if p.exists() else {}
    except Exception as e:  # noqa: BLE001
        log("previous data not loaded:", src, e)
        return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="site/data")
    ap.add_argument("--prev", default=None, help="where the previous data is (URL or dir); default: --out-dir")
    ap.add_argument("--only", nargs="*", choices=list(SOURCES), help="run only these sources")
    ap.add_argument("--products", nargs="*", choices=list(PRODUCTS), help="only these products")
    args = ap.parse_args()

    products = {k: v for k, v in PRODUCTS.items() if not args.products or k in args.products}
    out_dir = Path(args.out_dir)
    prev_base = (args.prev or str(out_dir)).rstrip("/")
    prev = {pid: unpack(load_json(f"{prev_base}/{pid}.json")) for pid in products}
    now_iso = NOW.isoformat(timespec="seconds")

    offers, stores, status = [], {}, {}

    def keep_stale(name, store_ids=None):
        """Keep the last confirmed offers of a source (or of some of its stores) that did
        not answer this time, for a while, marked stale."""
        have = {(o["product"], offer_key(o)) for o in offers}
        kept = 0
        for pid, pdata in prev.items():
            for x in pdata.get("offers", []):
                if x.get("source") != name or (store_ids is not None and x["store"] not in store_ids):
                    continue
                if (pid, offer_key(x)) in have or NOW - datetime.fromisoformat(x["checked_at"]) >= STALE_KEEP:
                    continue
                offers.append({**x, "stale": True, "product": pid})
                kept += 1
                if x["store"] in pdata.get("stores", {}):
                    stores.setdefault(x["store"], pdata["stores"][x["store"]])
        return kept

    for name, fn in SOURCES.items():
        if args.only and name not in args.only:
            continue
        t0 = time.time()
        try:
            o, s, info = fn(products)
            for x in o:
                x["checked_at"] = now_iso
                x["stale"] = False
            offers += o
            stores.update(s)
            failed_stores = set(info.pop("failed_stores", []))
            kept = keep_stale(name, failed_stores) if failed_stores else 0
            status[name] = {"ok": True, "checked_at": now_iso, "seconds": round(time.time() - t0, 1),
                            "stores_not_answered": len(failed_stores), **info}
            log(f"{name}: {len(o)} offers in {len({x['store'] for x in o})} stores, {time.time() - t0:.0f}s"
                + (f"; {len(failed_stores)} stores did not answer, kept {kept} earlier offers as stale"
                   if failed_stores else ""))
        except Exception as e:  # noqa: BLE001
            log(f"{name}: FAILED {e}")
            checked = [((p.get("sources") or {}).get(name) or {}).get("checked_at") for p in prev.values()]
            status[name] = {"ok": False, "error": str(e)[:300], "checked_at": max(filter(None, checked), default=None)}
            keep_stale(name)

    out_dir.mkdir(parents=True, exist_ok=True)
    index = []
    by_product: dict[str, list[dict]] = {pid: [] for pid in products}
    for o in offers:
        by_product[o.pop("product")].append(o)
    for pid, product in products.items():
        p_offers = by_product[pid]
        prev_offers = {offer_key(o): o for o in prev[pid].get("offers", [])}
        # History: when an offer was first seen and since when its current price holds.
        for o in p_offers:
            p = prev_offers.get(offer_key(o))
            o["first_seen"] = (p or {}).get("first_seen", o["checked_at"])
            same_price = p and p.get("price") == o["price"]
            o["price_since"] = (p or {}).get("price_since", o["checked_at"]) if same_price else o["checked_at"]
        verify(product, p_offers)
        used = {o["store"] for o in p_offers}
        doc = {
            "product": pid, "name": product["name"], "unit": product["unit"],
            "generated_at": now_iso, "sources": status,
            "stores": {k: v for k, v in stores.items() if k in used},
            "offers": sorted(p_offers, key=lambda x: (-x["discount"], x["price"])),
        }
        (out_dir / f"{pid}.json").write_text(
            json.dumps(pack(doc), ensure_ascii=False, separators=(",", ":")), "utf-8")
        deals = sum(1 for o in p_offers if o["status"] == "deal")
        index.append({"id": pid, "name": product["name"], "offers": len(p_offers), "deals": deals})
        log(f"{pid}: {len(p_offers)} offers, {deals} deals in stock")

    if not args.products:
        (out_dir / "index.json").write_text(json.dumps(
            {"generated_at": now_iso, "sources": status, "products": index}, ensure_ascii=False), "utf-8")
    if not any(s["ok"] for s in status.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
