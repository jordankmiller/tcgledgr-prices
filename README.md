# tcgledgr-prices

TCGplayer market prices for every Pokémon product, English and Japanese, rebuilt once a day for the TCGLedgr app.

**The file:** https://jordankmiller.github.io/tcgledgr-prices/pokemon-prices.json

The data comes from [TCGCSV](https://tcgcsv.com), which republishes TCGplayer's prices daily. TCGCSV asks apps not to call it from user-facing clients, so this repo fetches it once a night and every phone downloads the one file instead.

## The file

```json
{
  "v": 1,
  "snapshot": "2026-12-03T20:06:15Z",
  "generated": "2026-12-03T21:31:02Z",
  "groups": 222,
  "skippedGroups": [],
  "prices": {
    "451396": { "Holofoil": 638 },
    "283388": { "Normal": 1558, "Reverse Holofoil": 1725 }
  }
}
```

- `prices` is keyed by TCGplayer product ID (the number in a `tcgplayer.com/product/<id>` link), then by printing (`Normal`, `Holofoil`, `Reverse Holofoil`, `1st Edition`, `Unlimited`, `1st Edition Holofoil`, `Unlimited Holofoil`).
- Values are TCGplayer's market price in **whole US cents**. A printing with no recent sales has no market price and is left out.
- `snapshot` is when TCGCSV took the data. It's also in `last-updated.txt` beside the file.
- `v` changes only if the format does.

## The catalog

**The file:** https://jordankmiller.github.io/tcgledgr-prices/pokemon-catalog.json

Every Pokémon product's name, set, card number and rarity, so a pasted TCGplayer link can fill in a card's details:

```json
{
  "v": 1,
  "sets": { "3170": "Silver Tempest", "23909": "Terastal Fest ex" },
  "japanese": ["23909"],
  "products": {
    "451396": ["Lugia VSTAR", 3170, "139/195", "Ultra Rare"],
    "283388": ["Silver Tempest Booster Box", 3170, null, null]
  }
}
```

- `products` is keyed by TCGplayer product ID, as `[name, set ID, card number, rarity]`. Sealed product has no card number or rarity.
- `sets` names each set ID, without TCGplayer's set code ("SWSH12: Silver Tempest" → "Silver Tempest", "SV8a: Terastal Fest ex" → "Terastal Fest ex").
- `japanese` lists the sets from TCGplayer's Pokémon Japan category. Their cards have English names and their own product IDs.
- It has no dates in it, so it only changes when TCGplayer adds products. `pokemon-catalog-version.txt` beside it holds a fingerprint of it; the app downloads the catalog again only when that changes.

## How it runs

`.github/workflows/sync.yml` runs daily at 10:00 UTC — 3 AM MST, 4 AM in Denver during daylight time — after TCGCSV's update at about 20:00 UTC the day before:

1. Runs the tests.
2. `sync.py` checks TCGCSV's `last-updated.txt` and stops if the published file already has that snapshot.
3. Otherwise it downloads the prices and products for every English and Japanese Pokémon set (about 1,370 requests, 0.25 s apart, about 10 minutes) and writes `public/`.
4. The files are published only if under 5% of sets failed, the prices number at least 15,000 and the catalog at least 25,000 products. A bad night leaves yesterday's files in place.
5. `public/` is pushed to the `gh-pages` branch as a single fresh commit, which GitHub Pages serves.

Run it by hand from **Actions → Sync prices → Run workflow**, with **force** ticked to rebuild an unchanged snapshot.

## Locally

```sh
python3 -m unittest discover -s tests -t .
python3 sync.py --out public --previous public/last-updated.txt
```

Standard library only; Python 3.9 or newer.
