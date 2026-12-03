# tcgledgr-prices

TCGplayer market prices for every Pokémon product, rebuilt once a day for the TCGLedgr app.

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

## How it runs

`.github/workflows/sync.yml` runs daily at 21:30 UTC, after TCGCSV's update at about 20:00 UTC:

1. Runs the tests.
2. `sync.py` checks TCGCSV's `last-updated.txt` and stops if the published file already has that snapshot.
3. Otherwise it downloads the price list for each Pokémon set (about 222 requests, 0.25 s apart) and writes `public/`.
4. The file is published only if under 5% of sets failed and it holds at least 15,000 prices. A bad night leaves yesterday's file in place.
5. `public/` is pushed to the `gh-pages` branch as a single fresh commit, which GitHub Pages serves.

Run it by hand from **Actions → Sync prices → Run workflow**, with **force** ticked to rebuild an unchanged snapshot.

## Locally

```sh
python3 -m unittest discover -s tests -t .
python3 sync.py --out public --previous public/last-updated.txt
```

Standard library only; Python 3.9 or newer.
