"""Crawl the public demo bookstore books.toscrape.com into a local catalog.

This is a real crawl of a real site's markup: category links, product cards,
prices, star ratings and cover images are parsed from the served HTML, the
covers are downloaded once, and everything is written to victim/catalog.json
plus victim/static/covers/*.jpg. After this runs, the storefront serves the
catalog from disk with no network dependency.

Run:  python tools/fetch_catalog.py [max_books]
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://books.toscrape.com/"
UA = {"User-Agent": "Mozilla/5.0 (compatible; ShopEasyCatalog/1.0)"}

ART_RE = re.compile(r'<article class="product_pod">(.*?)</article>', re.S)
TITLE_RE = re.compile(r'<h3>\s*<a href="[^"]*" title="([^"]+)"')
IMG_RE = re.compile(r'<img src="([^"]+)"')
PRICE_RE = re.compile(r'<p class="price_color">([^<]+)</p>')
RATING_RE = re.compile(r'<p class="star-rating ([A-Za-z]+)"')
NEXT_RE = re.compile(r'<li class="next">\s*<a href="([^"]+)"')
CAT_RE = re.compile(r'<a href="(catalogue/category/books/[^"]+)"[^>]*>\s*([^<]+?)\s*</a>')

STARS = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}
# GBP list price -> a plausible rupee price for the demo storefront.
GBP_TO_INR = 105


def get(url: str) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", "replace")


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def main() -> int:
    cap = int(sys.argv[1]) if len(sys.argv) > 1 else 180
    root = pathlib.Path(__file__).resolve().parent.parent
    covers = root / "static" / "covers"
    covers.mkdir(parents=True, exist_ok=True)

    home = get(BASE)
    cats = []
    seen = set()
    for href, label in CAT_RE.findall(home):
        label = " ".join(label.split())
        if label.lower() in seen:
            continue
        seen.add(label.lower())
        cats.append((urllib.parse.urljoin(BASE, href), label))

    books: list[dict] = []
    titles_seen: set[str] = set()
    for cat_url, cat_name in cats:
        if len(books) >= cap:
            break
        page_url = cat_url
        for _ in range(2):  # two pages per category keeps the crawl quick
            try:
                body = get(page_url)
            except Exception as e:  # noqa: BLE001
                print(f"  skip {cat_name}: {e}")
                break
            for block in ART_RE.findall(body):
                if len(books) >= cap:
                    break
                t = TITLE_RE.search(block)
                p = PRICE_RE.search(block)
                im = IMG_RE.search(block)
                rt = RATING_RE.search(block)
                if not (t and p and im):
                    continue
                title = " ".join(t.group(1).split())
                if title in titles_seen:
                    continue
                titles_seen.add(title)
                gbp = float(re.sub(r"[^0-9.]", "", p.group(1)))
                price = max(99, int(round(gbp * GBP_TO_INR)))
                bid = len(books) + 1
                img_name = f"{bid:03d}.jpg"
                src = re.search(r"media/cache/[^\"]+", im.group(1))
                if src:
                    try:
                        req = urllib.request.Request(
                            urllib.parse.urljoin(BASE, src.group(0)), headers=UA
                        )
                        with urllib.request.urlopen(req, timeout=20) as r:
                            (covers / img_name).write_bytes(r.read())
                    except Exception:  # noqa: BLE001
                        img_name = ""
                rating = STARS.get(rt.group(1) if rt else "Three", 3)
                h = abs(hash(title)) % 1000
                books.append({
                    "id": bid,
                    "sku": f"BK-{bid:04d}",
                    "name": title,
                    "cat": cat_name,
                    "tagline": f"Paperback edition · {cat_name}",
                    "price": price,
                    "mrp": int(round(price * 1.32)),
                    "rating": float(rating),
                    "reviews": 30 + h * 4,
                    "stock": 4 + h % 27,
                    "img": img_name,
                    "points": [
                        "New paperback copy, ships in 2-3 days",
                        "Free returns within 30 days",
                        f"Shelf: {cat_name} · SKU {bid:04d}",
                    ],
                })
            nxt = NEXT_RE.search(body)
            if not nxt:
                break
            page_url = urllib.parse.urljoin(page_url, nxt.group(1))
            time.sleep(0.3)
        time.sleep(0.3)

    out = root / "catalog.json"
    out.write_text(json.dumps(books, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {len(books)} books to {out}")
    print(f"covers in {covers}")
    print("categories:", sorted({b['cat'] for b in books}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
