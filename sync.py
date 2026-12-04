#!/usr/bin/env python3
"""Builds pokemon-prices.json: TCGplayer market prices for every Pokémon product,
English and Japanese, from TCGCSV's daily copy of TCGplayer's data — and
pokemon-catalog.json beside it, each product's name, set, card number and rarity, so a
pasted TCGplayer link can fill in a card's details.

TCGLedgr downloads that one file instead of calling TCGCSV from every phone, which
TCGCSV asks apps not to do (https://tcgcsv.com/docs). Run once a day, after TCGCSV
updates (around 20:00 UTC); a run with nothing new since the published file exits
without writing anything.

    python sync.py --out public --previous https://jordankmiller.github.io/tcgledgr-prices/last-updated.txt
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Callable, Iterable, Optional

BASE_URL = "https://tcgcsv.com"
# TCGplayer's categories for English and Japanese Pokémon. Their set and product IDs
# never overlap, so both share one price file and one catalog.
POKEMON_CATEGORY = 3
POKEMON_JAPAN_CATEGORY = 85
CATEGORIES = (POKEMON_CATEGORY, POKEMON_JAPAN_CATEGORY)
USER_AGENT = "TCGLedgr-PriceSync/1.0 (+https://github.com/jordankmiller/tcgledgr-prices)"
FORMAT_VERSION = 1

# TCGCSV asks for at least 100ms between requests.
REQUEST_GAP_SECONDS = 0.25
# A night where more sets than this fail, or the file comes out smaller than this,
# is published as nothing: the app keeps yesterday's file rather than losing prices.
MAX_FAILED_SHARE = 0.05
MIN_PRICES = 15_000
MIN_CATALOG_PRODUCTS = 25_000

PRICES_FILE = "pokemon-prices.json"
CATALOG_FILE = "pokemon-catalog.json"
# A short fingerprint of the catalog, so the app downloads the catalog only when it
# changed (a new set), not every day like the prices.
CATALOG_VERSION_FILE = "pokemon-catalog-version.txt"
LAST_UPDATED_FILE = "last-updated.txt"

# TCGplayer's set codes in front of set names: "SWSH12: Silver Tempest",
# "SM - Cosmic Eclipse", "SV8a: Terastal Fest ex", "m1L: Mega Brave", "sEK: Blastoise
# Starter Set VMAX", "L-P: Legends Promos", "SM5+: Ultra Force", "XY-Bx: Collection X",
# "PtM: Mewtwo LV.X Collection Pack".
SET_CODE_PREFIX = re.compile(r"^([A-Za-z0-9+-]{1,8})(?::| -)\s+")


class SyncError(Exception):
    pass


Fetch = Callable[[str], bytes]


def fetch(url: str, attempts: int = 3) -> bytes:
    """GETs `url`, retrying a server error, rate limit or dropped connection."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code < 500 and error.code != 429 or attempt == attempts:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == attempts:
                raise
        time.sleep(5 * attempt)
    raise AssertionError("unreachable")


def cents(price: object) -> Optional[int]:
    """A TCGplayer price in whole cents, or None when there isn't one. Decimal, not
    float: 6.38 * 100 is 637.9999… in floating point."""
    if price is None or isinstance(price, bool):
        return None
    try:
        value = Decimal(str(price))
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0:
        return None
    return int((value * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def add_prices(prices: dict, rows: Iterable[dict]) -> None:
    """Files each row's market price under its product ID, then its printing
    ("Normal", "Holofoil", "Reverse Holofoil", …). Rows with no market price — a
    card that hasn't sold lately — are left out."""
    for row in rows:
        market = cents(row.get("marketPrice"))
        printing = row.get("subTypeName")
        product = row.get("productId")
        if market is None or not printing or product is None:
            continue
        prices.setdefault(str(product), {})[printing] = market


def normalized_snapshot(text: str) -> str:
    """TCGCSV's "2026-12-03T20:06:15+0000" as "2026-12-03T20:06:15Z", the form
    Swift's ISO8601DateFormatter reads."""
    moment = datetime.strptime(text.strip(), "%Y-%m-%dT%H:%M:%S%z")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def set_name(group_name: str) -> str:
    """"SWSH12: Silver Tempest" → "Silver Tempest", the way sellers write it. Only a
    code is dropped — one word with a digit in it, or in capitals — never the first
    word of a name: "Hidden Fates: Shiny Vault" stays whole. So does a code: a digit,
    a + or -, all capitals, a capital after a small letter ("sA", "mG"), or three
    letters at most ("Pt", "PtM")."""
    name = group_name.strip()
    match = SET_CODE_PREFIX.match(name)
    if not match:
        return name
    code = match.group(1)
    letters = "".join(c for c in code if c.isalpha())
    is_code = (any(c.isdigit() or c in "+-" for c in code) or (len(letters) >= 2 and letters.isupper())
               or (code[0].islower() and any(c.isupper() for c in code[1:])) or len(code) <= 3)
    return name[match.end():] if is_code else name


def extended(product: dict, name: str) -> Optional[str]:
    for field in product.get("extendedData") or []:
        if field.get("name") == name and field.get("value"):
            return str(field["value"]).strip()
    return None


def add_products(products: dict, rows: Iterable[dict], group_id: int) -> None:
    """Files each product as [name, set's group ID, card number, rarity]. Sealed
    product has no card number or rarity (null) — which is how the app tells it apart."""
    for row in rows:
        product = row.get("productId")
        name = (row.get("name") or "").strip()
        if product is None or not name:
            continue
        products[str(product)] = [name, group_id, extended(row, "Number"), extended(row, "Rarity")]


def build(snapshot: str, fetch: Fetch, gap: float = REQUEST_GAP_SECONDS) -> tuple:
    """The price file and the catalog, from one pass over every English and Japanese
    set. A set whose prices or products fail to download is skipped in both."""
    groups = []
    for category in CATEGORIES:
        for group in json.loads(fetch(f"{BASE_URL}/tcgplayer/{category}/groups"))["results"]:
            groups.append((category, group))
    prices: dict = {}
    products: dict = {}
    sets: dict = {}
    japanese = []
    skipped = []
    for category, group in groups:
        group_id = group["groupId"]
        try:
            time.sleep(gap)
            price_body = json.loads(fetch(f"{BASE_URL}/tcgplayer/{category}/{group_id}/prices"))
            time.sleep(gap)
            product_body = json.loads(fetch(f"{BASE_URL}/tcgplayer/{category}/{group_id}/products"))
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            print(f"Skipped group {group_id} ({group.get('name')}): {error}", file=sys.stderr)
            skipped.append(group_id)
            continue
        add_prices(prices, price_body.get("results") or [])
        add_products(products, product_body.get("results") or [], group_id)
        sets[str(group_id)] = set_name(group.get("name") or "")
        if category == POKEMON_JAPAN_CATEGORY:
            japanese.append(str(group_id))
    price_file = {
        "v": FORMAT_VERSION,
        "snapshot": snapshot,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "groups": len(groups),
        "skippedGroups": skipped,
        "prices": prices,
    }
    # No dates in it, so it's byte for byte the same until TCGplayer adds products.
    # "japanese" lists the Japanese sets; an app from before it ignores it.
    catalog = {"v": FORMAT_VERSION, "sets": sets, "japanese": sorted(japanese, key=int), "products": products}
    return price_file, catalog


def price_count(file: dict) -> int:
    return sum(len(printings) for printings in file["prices"].values())


def check(file: dict, catalog: dict, min_prices: int = MIN_PRICES,
          min_products: int = MIN_CATALOG_PRODUCTS) -> None:
    """Raises rather than let a bad night replace good files. Both are published
    together or not at all, since publishing replaces the whole site."""
    groups, skipped = file["groups"], len(file["skippedGroups"])
    if groups == 0 or skipped / groups > MAX_FAILED_SHARE:
        raise SyncError(f"{skipped} of {groups} sets failed to download")
    count = price_count(file)
    if count < min_prices:
        raise SyncError(f"Only {count} prices, expected at least {min_prices}")
    products = len(catalog["products"])
    if products < min_products:
        raise SyncError(f"Only {products} products in the catalog, expected at least {min_products}")


def previous_snapshot(source: Optional[str], fetch: Fetch) -> Optional[str]:
    """The snapshot the published file was built from — a URL or a local path — or
    None when there's no published file yet."""
    if not source:
        return None
    try:
        if source.startswith(("http://", "https://")):
            return fetch(source).decode().strip() or None
        return Path(source).read_text().strip() or None
    except (urllib.error.URLError, OSError):
        return None


def compact(value: dict) -> str:
    # Compact and sorted, so a file is small and two days' files diff cleanly.
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def catalog_version(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def write_file(out: Path, name: str, body: str) -> None:
    temporary = out / (name + ".tmp")
    temporary.write_text(body, encoding="utf-8")
    temporary.replace(out / name)


def write(file: dict, catalog: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    write_file(out, PRICES_FILE, compact(file))
    catalog_body = compact(catalog)
    write_file(out, CATALOG_FILE, catalog_body)
    # After the catalog, so it never names one that isn't there yet.
    write_file(out, CATALOG_VERSION_FILE, catalog_version(catalog_body) + "\n")
    # Written last: it names a snapshot only once that snapshot's files are in place.
    write_file(out, LAST_UPDATED_FILE, file["snapshot"] + "\n")


def set_output(name: str, value: str) -> None:
    """Hands a value to later workflow steps (GitHub Actions), when run in one."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as output:
            output.write(f"{name}={value}\n")


def main(argv: Optional[list] = None, fetch: Fetch = fetch, gap: float = REQUEST_GAP_SECONDS,
         min_prices: int = MIN_PRICES, min_products: int = MIN_CATALOG_PRODUCTS) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=Path("public"), help="folder to write the files into")
    parser.add_argument("--previous", help="URL or path of the published last-updated.txt")
    parser.add_argument("--force", action="store_true", help="rebuild even if TCGCSV hasn't updated")
    args = parser.parse_args(argv)

    snapshot = normalized_snapshot(fetch(f"{BASE_URL}/last-updated.txt").decode())
    if not args.force and previous_snapshot(args.previous, fetch) == snapshot:
        print(f"Unchanged since {snapshot}; nothing written.")
        set_output("changed", "false")
        return 0

    file, catalog = build(snapshot, fetch, gap)
    try:
        check(file, catalog, min_prices, min_products)
    except SyncError as error:
        print(f"Not publishing: {error}", file=sys.stderr)
        set_output("changed", "false")
        return 1
    write(file, catalog, args.out)
    print(f"Wrote {price_count(file)} prices for {len(file['prices'])} products and a catalog of "
          f"{len(catalog['products'])} products from the {snapshot} snapshot "
          f"({len(file['skippedGroups'])} sets skipped).")
    set_output("changed", "true")
    set_output("snapshot", snapshot)
    return 0


if __name__ == "__main__":
    sys.exit(main())
