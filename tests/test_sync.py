import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

import sync

GROUPS_URL = f"{sync.BASE_URL}/tcgplayer/3/groups"
JAPAN_GROUPS_URL = f"{sync.BASE_URL}/tcgplayer/85/groups"
LAST_UPDATED_URL = f"{sync.BASE_URL}/last-updated.txt"


def prices_url(group_id):
    return f"{sync.BASE_URL}/tcgplayer/3/{group_id}/prices"


def products_url(group_id):
    return f"{sync.BASE_URL}/tcgplayer/3/{group_id}/products"


def japan_url(group_id, kind):
    return f"{sync.BASE_URL}/tcgplayer/85/{group_id}/{kind}"


def no_japanese_sets():
    return json.dumps({"results": []}).encode()


# Shaped like TCGCSV's real products (trimmed): a card has Number and Rarity in its
# extendedData; sealed product has neither.
SILVER_TEMPEST_PRODUCTS = {
    "success": True,
    "errors": [],
    "results": [
        {"productId": 451396, "name": "Lugia VSTAR", "groupId": 3170,
         "extendedData": [{"name": "Number", "value": "139/195"}, {"name": "Rarity", "value": "Ultra Rare"},
                          {"name": "HP", "value": "280"}]},
        {"productId": 283388, "name": "Silver Tempest Booster Box", "groupId": 3170,
         "extendedData": [{"name": "UPC", "value": "820650851288"}]},
        {"productId": 283390, "name": "  ", "groupId": 3170, "extendedData": []},
    ],
}


def no_products():
    return json.dumps({"results": []}).encode()


# Shaped like TCGCSV's real responses (Silver Tempest, group 3170).
SILVER_TEMPEST = {
    "success": True,
    "errors": [],
    "results": [
        {"productId": 451396, "lowPrice": 4.49, "midPrice": 7.16, "highPrice": 96.95,
         "marketPrice": 6.38, "directLowPrice": 7.16, "subTypeName": "Holofoil"},
        {"productId": 283388, "lowPrice": 10.0, "midPrice": 15.61, "highPrice": 29.99,
         "marketPrice": 15.58, "directLowPrice": None, "subTypeName": "Normal"},
        {"productId": 283388, "lowPrice": 12.0, "midPrice": 18.0, "highPrice": 40.0,
         "marketPrice": 17.25, "directLowPrice": None, "subTypeName": "Reverse Holofoil"},
        {"productId": 283390, "lowPrice": 1.0, "midPrice": 2.0, "highPrice": 3.0,
         "marketPrice": None, "directLowPrice": None, "subTypeName": "Normal"},
    ],
}


def fake_fetch(responses):
    """A fetch that answers from `responses` (URL → bytes or an exception to raise)."""
    def fetch(url):
        answer = responses[url]
        if isinstance(answer, Exception):
            raise answer
        return answer
    return fetch


def groups_body(*group_ids):
    return json.dumps({"totalItems": len(group_ids), "success": True, "errors": [],
                       "results": [{"groupId": g, "name": f"SWSH12: Set {g}"} for g in group_ids]}).encode()


class CentsTests(unittest.TestCase):
    def test_exact_cents(self):
        # Float math gives 637.9999… for 6.38 * 100.
        self.assertEqual(sync.cents(6.38), 638)
        self.assertEqual(sync.cents(15.58), 1558)
        self.assertEqual(sync.cents(3050.99), 305099)
        self.assertEqual(sync.cents(0.1), 10)
        self.assertEqual(sync.cents(10), 1000)

    def test_rounds_half_cents_up(self):
        self.assertEqual(sync.cents(1.005), 101)

    def test_no_price(self):
        self.assertIsNone(sync.cents(None))
        self.assertIsNone(sync.cents(-1.0))
        self.assertIsNone(sync.cents(float("nan")))
        self.assertIsNone(sync.cents(float("inf")))
        self.assertIsNone(sync.cents("not a price"))
        self.assertIsNone(sync.cents(True))


class AddPricesTests(unittest.TestCase):
    def test_files_by_product_then_printing(self):
        prices = {}
        sync.add_prices(prices, SILVER_TEMPEST["results"])
        self.assertEqual(prices["451396"], {"Holofoil": 638})
        self.assertEqual(prices["283388"], {"Normal": 1558, "Reverse Holofoil": 1725})

    def test_leaves_out_missing_market_prices(self):
        prices = {}
        sync.add_prices(prices, SILVER_TEMPEST["results"])
        self.assertNotIn("283390", prices)

    def test_skips_malformed_rows(self):
        prices = {}
        sync.add_prices(prices, [{"productId": 1, "marketPrice": 2.0},
                                 {"subTypeName": "Normal", "marketPrice": 2.0}])
        self.assertEqual(prices, {})


class SnapshotTests(unittest.TestCase):
    def test_normalizes_to_utc_z(self):
        self.assertEqual(sync.normalized_snapshot("2026-12-03T20:06:15+0000\n"), "2026-12-03T20:06:15Z")
        self.assertEqual(sync.normalized_snapshot("2026-12-03T13:06:15-0700"), "2026-12-03T20:06:15Z")


class SetNameTests(unittest.TestCase):
    def test_drops_era_codes(self):
        self.assertEqual(sync.set_name("SWSH12: Silver Tempest"), "Silver Tempest")
        self.assertEqual(sync.set_name("SV: Scarlet & Violet 151"), "Scarlet & Violet 151")
        self.assertEqual(sync.set_name("SWSH: Crown Zenith: Galarian Gallery"), "Crown Zenith: Galarian Gallery")
        self.assertEqual(sync.set_name("SM - Cosmic Eclipse"), "Cosmic Eclipse")
        self.assertEqual(sync.set_name("MEE: Mega Evolution Energies"), "Mega Evolution Energies")

    def test_leaves_plain_names(self):
        for name in ["Base Set", "Celebrations", "McDonald's Promos 2024", "Pokemon GO", "EX Dragon Frontiers",
                     "Hidden Fates: Shiny Vault", "XY Trainer Kit: Latias & Latios", "M-P Promotional Cards",
                     "Battle Theme Deck: Victini", "Magma VS Aqua: Two Ambitions"]:
            self.assertEqual(sync.set_name(name), name)

    def test_drops_japanese_set_codes(self):
        self.assertEqual(sync.set_name("SV8a: Terastal Fest ex"), "Terastal Fest ex")
        self.assertEqual(sync.set_name("m1L: Mega Brave"), "Mega Brave")
        self.assertEqual(sync.set_name("SV11B: Black Bolt"), "Black Bolt")
        self.assertEqual(sync.set_name("M2a: High Class Pack: MEGA Dream ex"), "High Class Pack: MEGA Dream ex")
        self.assertEqual(sync.set_name("sA: Fire Starter Set V"), "Fire Starter Set V")
        self.assertEqual(sync.set_name("sEK: Blastoise Starter Set VMAX"), "Blastoise Starter Set VMAX")
        self.assertEqual(sync.set_name("mG: Mega Feraligatr ex Special Deck Set"), "Mega Feraligatr ex Special Deck Set")
        self.assertEqual(sync.set_name("L-P: Legends Promos"), "Legends Promos")
        self.assertEqual(sync.set_name("SM5+: Ultra Force"), "Ultra Force")
        self.assertEqual(sync.set_name("XY-Bx: Collection X"), "Collection X")
        self.assertEqual(sync.set_name("Pt: Arceus LV.X Deck: Grass & Fire"), "Arceus LV.X Deck: Grass & Fire")
        self.assertEqual(sync.set_name("PtM: Mewtwo LV.X Collection Pack"), "Mewtwo LV.X Collection Pack")


class AddProductsTests(unittest.TestCase):
    def test_files_name_set_number_and_rarity(self):
        products = {}
        sync.add_products(products, SILVER_TEMPEST_PRODUCTS["results"], 3170)
        self.assertEqual(products["451396"], ["Lugia VSTAR", 3170, "139/195", "Ultra Rare"])
        self.assertEqual(products["283388"], ["Silver Tempest Booster Box", 3170, None, None])
        self.assertNotIn("283390", products)


class BuildTests(unittest.TestCase):
    def test_builds_from_every_group(self):
        other = {"results": [{"productId": 9, "marketPrice": 1.5, "subTypeName": "Normal"}]}
        fetch = fake_fetch({
            GROUPS_URL: groups_body(3170, 3171),
            JAPAN_GROUPS_URL: groups_body(23909),
            prices_url(3170): json.dumps(SILVER_TEMPEST).encode(),
            products_url(3170): json.dumps(SILVER_TEMPEST_PRODUCTS).encode(),
            prices_url(3171): json.dumps(other).encode(),
            products_url(3171): no_products(),
            japan_url(23909, "prices"): json.dumps({"results": [
                {"productId": 602363, "marketPrice": 4.12, "subTypeName": "Holofoil"}]}).encode(),
            japan_url(23909, "products"): json.dumps({"results": [
                {"productId": 602363, "name": "Hearthflame Mask Ogerpon ex - 026/187",
                 "extendedData": [{"name": "Number", "value": "026/187"}, {"name": "Rarity", "value": "Double Rare"}]}]}).encode(),
        })
        file, catalog = sync.build("2026-12-03T20:06:15Z", fetch, gap=0)
        self.assertEqual(file["groups"], 3)
        self.assertEqual(file["prices"]["602363"], {"Holofoil": 412})
        self.assertEqual(catalog["japanese"], ["23909"])
        self.assertEqual(catalog["products"]["602363"][2], "026/187")
        del catalog["sets"]["23909"]
        self.assertEqual(catalog["sets"], {"3170": "Set 3170", "3171": "Set 3171"})
        self.assertEqual(catalog["products"]["451396"], ["Lugia VSTAR", 3170, "139/195", "Ultra Rare"])
        self.assertNotIn("snapshot", catalog)
        self.assertEqual(file["v"], 1)
        self.assertEqual(file["snapshot"], "2026-12-03T20:06:15Z")
        self.assertEqual(file["groups"], 3)
        self.assertEqual(file["skippedGroups"], [])
        self.assertEqual(file["prices"]["9"], {"Normal": 150})
        self.assertEqual(sync.price_count(file), 5)

    def test_records_a_group_that_failed(self):
        fetch = fake_fetch({
            GROUPS_URL: groups_body(3170, 3171),
            JAPAN_GROUPS_URL: no_japanese_sets(),
            prices_url(3170): json.dumps(SILVER_TEMPEST).encode(),
            products_url(3170): json.dumps(SILVER_TEMPEST_PRODUCTS).encode(),
            prices_url(3171): urllib.error.URLError("timed out"),
        })
        file, catalog = sync.build("2026-12-03T20:06:15Z", fetch, gap=0)
        self.assertEqual(file["skippedGroups"], [3171])
        self.assertIn("451396", file["prices"])
        self.assertNotIn("3171", catalog["sets"])

    def test_a_group_whose_products_fail_is_skipped_in_both(self):
        fetch = fake_fetch({
            GROUPS_URL: groups_body(3170),
            JAPAN_GROUPS_URL: no_japanese_sets(),
            prices_url(3170): json.dumps(SILVER_TEMPEST).encode(),
            products_url(3170): urllib.error.URLError("timed out"),
        })
        file, catalog = sync.build("s", fetch, gap=0)
        self.assertEqual(file["skippedGroups"], [3170])
        self.assertEqual(file["prices"], {})
        self.assertEqual(catalog["products"], {})

    def test_records_a_group_with_a_corrupt_body(self):
        fetch = fake_fetch({GROUPS_URL: groups_body(1), JAPAN_GROUPS_URL: no_japanese_sets(), prices_url(1): b"<html>oops"})
        self.assertEqual(sync.build("s", fetch, gap=0)[0]["skippedGroups"], [1])


class CheckTests(unittest.TestCase):
    def file(self, groups, skipped, prices):
        return {"groups": groups, "skippedGroups": list(range(skipped)),
                "prices": {str(i): {"Normal": 100} for i in range(prices)}}

    def catalog(self, products=30_000):
        return {"products": {str(i): ["Card", 1, "1/1", "Rare"] for i in range(products)}}

    def test_passes_a_good_night(self):
        sync.check(self.file(222, 11, 20_000), self.catalog())

    def test_refuses_too_many_failed_sets(self):
        with self.assertRaises(sync.SyncError):
            sync.check(self.file(222, 12, 20_000), self.catalog())

    def test_refuses_a_thin_file(self):
        with self.assertRaises(sync.SyncError):
            sync.check(self.file(222, 0, 14_999), self.catalog())

    def test_refuses_a_thin_catalog(self):
        with self.assertRaises(sync.SyncError):
            sync.check(self.file(222, 0, 20_000), self.catalog(24_999))

    def test_refuses_no_groups(self):
        with self.assertRaises(sync.SyncError):
            sync.check(self.file(0, 0, 20_000), self.catalog())


class MainTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.out = Path(self.folder.name) / "public"
        self.previous = Path(self.folder.name) / "previous.txt"
        self.responses = {
            LAST_UPDATED_URL: b"2026-12-03T20:06:15+0000",
            GROUPS_URL: groups_body(3170),
            JAPAN_GROUPS_URL: no_japanese_sets(),
            prices_url(3170): json.dumps(SILVER_TEMPEST).encode(),
            products_url(3170): json.dumps(SILVER_TEMPEST_PRODUCTS).encode(),
        }

    def tearDown(self):
        self.folder.cleanup()

    def run_main(self, *extra):
        return sync.main(["--out", str(self.out), "--previous", str(self.previous), *extra],
                         fetch=fake_fetch(self.responses), gap=0, min_prices=1, min_products=1)

    def test_writes_the_file_and_its_snapshot(self):
        self.assertEqual(self.run_main(), 0)
        file = json.loads((self.out / sync.PRICES_FILE).read_text())
        self.assertEqual(file["prices"]["451396"], {"Holofoil": 638})
        self.assertEqual((self.out / sync.LAST_UPDATED_FILE).read_text(), "2026-12-03T20:06:15Z\n")
        # Compact: no spaces after separators.
        self.assertNotIn(": ", (self.out / sync.PRICES_FILE).read_text())

    def test_writes_the_catalog_and_its_version(self):
        self.assertEqual(self.run_main(), 0)
        body = (self.out / sync.CATALOG_FILE).read_text()
        catalog = json.loads(body)
        self.assertEqual(catalog["sets"], {"3170": "Set 3170"})
        self.assertEqual(catalog["products"]["451396"], ["Lugia VSTAR", 3170, "139/195", "Ultra Rare"])
        version = (self.out / sync.CATALOG_VERSION_FILE).read_text().strip()
        self.assertEqual(version, sync.catalog_version(body))
        self.assertEqual(len(version), 16)

    def test_an_unchanged_catalog_keeps_its_version(self):
        self.run_main()
        first = (self.out / sync.CATALOG_VERSION_FILE).read_text()
        self.run_main("--force")
        self.assertEqual((self.out / sync.CATALOG_VERSION_FILE).read_text(), first)

    def test_stops_when_nothing_is_new(self):
        self.previous.write_text("2026-12-03T20:06:15Z\n")
        self.assertEqual(self.run_main(), 0)
        self.assertFalse(self.out.exists())

    def test_force_rebuilds_anyway(self):
        self.previous.write_text("2026-12-03T20:06:15Z\n")
        self.assertEqual(self.run_main("--force"), 0)
        self.assertTrue((self.out / sync.PRICES_FILE).exists())

    def test_a_missing_previous_file_counts_as_new(self):
        self.assertEqual(self.run_main(), 0)
        self.assertTrue((self.out / sync.PRICES_FILE).exists())

    def test_a_bad_night_writes_nothing(self):
        self.responses[prices_url(3170)] = urllib.error.URLError("down")
        self.assertEqual(self.run_main(), 1)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
