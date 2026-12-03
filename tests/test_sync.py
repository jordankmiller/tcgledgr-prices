import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

import sync

GROUPS_URL = f"{sync.BASE_URL}/tcgplayer/3/groups"
LAST_UPDATED_URL = f"{sync.BASE_URL}/last-updated.txt"


def prices_url(group_id):
    return f"{sync.BASE_URL}/tcgplayer/3/{group_id}/prices"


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
                       "results": [{"groupId": g, "name": f"Set {g}"} for g in group_ids]}).encode()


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


class BuildTests(unittest.TestCase):
    def test_builds_from_every_group(self):
        other = {"results": [{"productId": 9, "marketPrice": 1.5, "subTypeName": "Normal"}]}
        fetch = fake_fetch({
            GROUPS_URL: groups_body(3170, 3171),
            prices_url(3170): json.dumps(SILVER_TEMPEST).encode(),
            prices_url(3171): json.dumps(other).encode(),
        })
        file = sync.build("2026-12-03T20:06:15Z", fetch, gap=0)
        self.assertEqual(file["v"], 1)
        self.assertEqual(file["snapshot"], "2026-12-03T20:06:15Z")
        self.assertEqual(file["groups"], 2)
        self.assertEqual(file["skippedGroups"], [])
        self.assertEqual(file["prices"]["9"], {"Normal": 150})
        self.assertEqual(sync.price_count(file), 4)

    def test_records_a_group_that_failed(self):
        fetch = fake_fetch({
            GROUPS_URL: groups_body(3170, 3171),
            prices_url(3170): json.dumps(SILVER_TEMPEST).encode(),
            prices_url(3171): urllib.error.URLError("timed out"),
        })
        file = sync.build("2026-12-03T20:06:15Z", fetch, gap=0)
        self.assertEqual(file["skippedGroups"], [3171])
        self.assertIn("451396", file["prices"])

    def test_records_a_group_with_a_corrupt_body(self):
        fetch = fake_fetch({GROUPS_URL: groups_body(1), prices_url(1): b"<html>oops"})
        self.assertEqual(sync.build("s", fetch, gap=0)["skippedGroups"], [1])


class CheckTests(unittest.TestCase):
    def file(self, groups, skipped, prices):
        return {"groups": groups, "skippedGroups": list(range(skipped)),
                "prices": {str(i): {"Normal": 100} for i in range(prices)}}

    def test_passes_a_good_night(self):
        sync.check(self.file(222, 11, 20_000))

    def test_refuses_too_many_failed_sets(self):
        with self.assertRaises(sync.SyncError):
            sync.check(self.file(222, 12, 20_000))

    def test_refuses_a_thin_file(self):
        with self.assertRaises(sync.SyncError):
            sync.check(self.file(222, 0, 14_999))

    def test_refuses_no_groups(self):
        with self.assertRaises(sync.SyncError):
            sync.check(self.file(0, 0, 20_000))


class MainTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.out = Path(self.folder.name) / "public"
        self.previous = Path(self.folder.name) / "previous.txt"
        self.responses = {
            LAST_UPDATED_URL: b"2026-12-03T20:06:15+0000",
            GROUPS_URL: groups_body(3170),
            prices_url(3170): json.dumps(SILVER_TEMPEST).encode(),
        }

    def tearDown(self):
        self.folder.cleanup()

    def run_main(self, *extra):
        return sync.main(["--out", str(self.out), "--previous", str(self.previous), *extra],
                         fetch=fake_fetch(self.responses), gap=0, min_prices=1)

    def test_writes_the_file_and_its_snapshot(self):
        self.assertEqual(self.run_main(), 0)
        file = json.loads((self.out / sync.PRICES_FILE).read_text())
        self.assertEqual(file["prices"]["451396"], {"Holofoil": 638})
        self.assertEqual((self.out / sync.LAST_UPDATED_FILE).read_text(), "2026-12-03T20:06:15Z\n")
        # Compact: no spaces after separators.
        self.assertNotIn(": ", (self.out / sync.PRICES_FILE).read_text())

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
