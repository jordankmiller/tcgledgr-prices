#!/usr/bin/env python3
"""Builds pokemon-prices.json: TCGplayer market prices for every Pokémon product,
from TCGCSV's daily copy of TCGplayer's data.

TCGLedgr downloads that one file instead of calling TCGCSV from every phone, which
TCGCSV asks apps not to do (https://tcgcsv.com/docs). Run once a day, after TCGCSV
updates (around 20:00 UTC); a run with nothing new since the published file exits
without writing anything.

    python sync.py --out public --previous https://jordankmiller.github.io/tcgledgr-prices/last-updated.txt
"""
from __future__ import annotations

import argparse
import json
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
POKEMON_CATEGORY = 3
USER_AGENT = "TCGLedgr-PriceSync/1.0 (+https://github.com/jordankmiller/tcgledgr-prices)"
FORMAT_VERSION = 1

# TCGCSV asks for at least 100ms between requests.
REQUEST_GAP_SECONDS = 0.25
# A night where more sets than this fail, or the file comes out smaller than this,
# is published as nothing: the app keeps yesterday's file rather than losing prices.
MAX_FAILED_SHARE = 0.05
MIN_PRICES = 15_000

PRICES_FILE = "pokemon-prices.json"
LAST_UPDATED_FILE = "last-updated.txt"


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


def build(snapshot: str, fetch: Fetch, gap: float = REQUEST_GAP_SECONDS) -> dict:
    groups = json.loads(fetch(f"{BASE_URL}/tcgplayer/{POKEMON_CATEGORY}/groups"))["results"]
    prices: dict = {}
    skipped = []
    for group in groups:
        group_id = group["groupId"]
        time.sleep(gap)
        try:
            body = json.loads(fetch(f"{BASE_URL}/tcgplayer/{POKEMON_CATEGORY}/{group_id}/prices"))
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            print(f"Skipped group {group_id} ({group.get('name')}): {error}", file=sys.stderr)
            skipped.append(group_id)
            continue
        add_prices(prices, body.get("results") or [])
    return {
        "v": FORMAT_VERSION,
        "snapshot": snapshot,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "groups": len(groups),
        "skippedGroups": skipped,
        "prices": prices,
    }


def price_count(file: dict) -> int:
    return sum(len(printings) for printings in file["prices"].values())


def check(file: dict, min_prices: int = MIN_PRICES) -> None:
    """Raises rather than let a bad night replace a good file."""
    groups, skipped = file["groups"], len(file["skippedGroups"])
    if groups == 0 or skipped / groups > MAX_FAILED_SHARE:
        raise SyncError(f"{skipped} of {groups} sets failed to download")
    count = price_count(file)
    if count < min_prices:
        raise SyncError(f"Only {count} prices, expected at least {min_prices}")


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


def write(file: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    # Compact and sorted, so a day's file is small and two days' files diff cleanly.
    body = json.dumps(file, separators=(",", ":"), sort_keys=True)
    temporary = out / (PRICES_FILE + ".tmp")
    temporary.write_text(body)
    temporary.replace(out / PRICES_FILE)
    # Written last: it names a snapshot only once that snapshot's prices are in place.
    (out / LAST_UPDATED_FILE).write_text(file["snapshot"] + "\n")


def set_output(name: str, value: str) -> None:
    """Hands a value to later workflow steps (GitHub Actions), when run in one."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as output:
            output.write(f"{name}={value}\n")


def main(argv: Optional[list] = None, fetch: Fetch = fetch, gap: float = REQUEST_GAP_SECONDS,
         min_prices: int = MIN_PRICES) -> int:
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

    file = build(snapshot, fetch, gap)
    try:
        check(file, min_prices)
    except SyncError as error:
        print(f"Not publishing: {error}", file=sys.stderr)
        set_output("changed", "false")
        return 1
    write(file, args.out)
    print(f"Wrote {price_count(file)} prices for {len(file['prices'])} products "
          f"from the {snapshot} snapshot ({len(file['skippedGroups'])} sets skipped).")
    set_output("changed", "true")
    set_output("snapshot", snapshot)
    return 0


if __name__ == "__main__":
    sys.exit(main())
