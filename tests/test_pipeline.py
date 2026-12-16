import csv
import hashlib
import importlib.util
import io
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import uprn_lookup


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.entries = []

    def source(self, name, rows):
        path = self.root / f"{len(self.entries)}.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rows)
        self.entries.append({"source": name, "release": "test-release", "path": path.name})
        return path

    def build(self, database_format="sqlite"):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"sources": self.entries}), encoding="utf-8")
        output = self.root / f"lookup.{database_format}"
        uprn_lookup.build(manifest, output, database_format)
        return output

    def test_merge_and_provenance(self):
        self.source("os_open_uprn", [
            ["UPRN", "X_COORDINATE", "Y_COORDINATE", "LATITUDE", "LONGITUDE"],
            ["1001", "1", "2", "3", "4"],
        ])
        self.source("ons_nsul", [["uprn", "oa21", "pcds"], ["1001", "E000001", "AA1 1AA"]])
        self.source("epc", [
            ["CERTIFICATE_NUMBER", "UPRN", "UPRN_SOURCE", "ADDRESS1", "CURRENT_ENERGY_RATING"],
            ["epc-1", "1001", "Address Matched", "restricted", "C"],
            ["epc-2", "", "", "restricted", "D"],
        ])
        self.source("os_linked_usrn", [
            ["IDENTIFIER_1", "IDENTIFIER_2", "CONFIDENCE"],
            ["1001", "500", "Version information is correct"],
        ])
        self.source("os_linked_building_toid", [
            ["IDENTIFIER_1", "IDENTIFIER_2", "CONFIDENCE"],
            ["1001", "osgb1234567890123", "Version information is correct"],
        ])
        self.source("hmlr_uprn", [["{sale}", "1001"], ["{sale}", "1002"]])
        self.source("hmlr_inspire", [["{sale}", "123"], ["{sale}", "456"]])
        self.source("hmlr_price_paid", [
            ["{sale}", "250000", "2026-01-01", "POSTCODE", "D", "N", "F",
             "restricted", "", "restricted", "", "", "", "", "A", "A"],
        ])
        db = self.build()
        result = uprn_lookup.lookup(db, "1001")
        self.assertEqual(len(result["records"]), 5)
        epc = next(r for r in result["records"] if r["record_type"] == "epc")
        self.assertEqual(epc["data"]["uprn_source"], "Address Matched")
        self.assertEqual(epc["release"], "test-release")
        self.assertEqual(len(epc["sha256"]), 64)
        self.assertNotIn("restricted", json.dumps(result))
        self.assertNotIn("AA1 1AA", json.dumps(result))
        transaction = result["transactions"][0]
        self.assertEqual(transaction["price_paid"][0]["data"]["price"], "250000")
        self.assertEqual([x["inspire_id"] for x in transaction["inspire_candidates"]], ["123", "456"])
        self.assertEqual(transaction["inspire_candidates"][0]["relationship"],
                         "candidate_via_shared_transaction")
        self.assertEqual(len(uprn_lookup.lookup(db, "1002")["transactions"]), 1)
        self.assertEqual(uprn_lookup.lookup(db, "999")["records"], [])

    def test_epc_non_domestic_rating(self):
        self.source("epc", [
            ["CERTIFICATE_NUMBER", "UPRN", "UPRN_SOURCE", "ASSET_RATING_BAND", "REPORT_TYPE"],
            ["epc-1", "1001", "Address Matched", "C", "Non-Domestic"],
        ])
        data = uprn_lookup.lookup(self.build(), "1001")["records"][0]["data"]
        self.assertEqual(data["asset_rating_band"], "C")
        self.assertEqual(data["report_type"], "Non-Domestic")

    def test_missing_header_and_partial_build_leave_no_output(self):
        self.source("epc", [["UPRN", "CERTIFICATE_NUMBER"], ["1001", "a"]])
        with self.assertRaisesRegex(ValueError, "UPRN_SOURCE"):
            self.build()
        self.assertFalse((self.root / "lookup.sqlite").exists())

    def test_monthly_price_paid_changes_are_rejected(self):
        self.source("hmlr_price_paid", [
            ["{sale}", "1", "2026-01-01", "", "D", "N", "F", "", "", "", "", "", "", "", "A", "D"],
        ])
        with self.assertRaisesRegex(ValueError, "complete snapshot"):
            self.build()
        self.assertFalse((self.root / "lookup.sqlite").exists())

    def test_bduk_imports_published_fields_but_not_postcodes(self):
        self.source("bduk_omr", [
            ["uprn", "struprn", "postcode", "subsidy_control_status", "current_gigabit",
             "future_gigabit", "bduk_gis_contract_name", "unknown_field"],
            ["1001", "str1001", "AA1 1AA", "Gigabit Grey/Black", "true", "false", "Lot A", "exclude"],
        ])
        result = uprn_lookup.lookup(self.build(), "1001")["records"][0]
        self.assertEqual(result["data"]["current_gigabit"], "true")
        self.assertEqual(result["data"]["bduk_gis_contract_name"], "Lot A")
        self.assertNotIn("AA1 1AA", json.dumps(result))
        self.assertNotIn("unknown_field", result["data"])

    def test_bduk_rejects_missing_core_fields(self):
        self.source("bduk_omr", [["uprn", "postcode"], ["1001", "AA1 1AA"]])
        with self.assertRaisesRegex(ValueError, "SUBSIDY_CONTROL_STATUS"):
            self.build()
        self.assertFalse((self.root / "lookup.sqlite").exists())

    def test_invalid_uprn_and_checksum_rejected(self):
        self.source("hmlr_uprn", [["{sale}", "not-a-uprn"]])
        with self.assertRaisesRegex(ValueError, "invalid UPRN"):
            self.build()
        self.entries[0]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.build()

    def test_existing_database_is_not_overwritten(self):
        self.source("hmlr_uprn", [["{sale}", "1001"]])
        output = self.build()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.build()
        self.assertEqual(uprn_lookup.lookup(output, "1001")["transactions"][0]["transaction_id"], "{sale}")

    def test_build_does_not_store_absolute_source_paths(self):
        source = self.source("hmlr_uprn", [["{sale}", "1001"]])
        self.entries[0]["path"] = str(source.resolve())
        output = self.root / "lookup.sqlite"
        uprn_lookup.build_entries(
            self.entries, self.root / "manifest-directory", output,
        )
        with closing(sqlite3.connect(output)) as db:
            path = db.execute("SELECT path FROM files").fetchone()[0]
        self.assertEqual(path, source.name)
        self.assertFalse(Path(path).is_absolute())

    def test_command_line_build_and_lookup(self):
        self.source("hmlr_uprn", [["{sale}", "1001"]])
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"sources": self.entries}), encoding="utf-8")
        db = self.root / "lookup.sqlite"
        script = Path(uprn_lookup.__file__)
        subprocess.run([sys.executable, str(script), "build", str(manifest), str(db)],
                       check=True, capture_output=True, text=True)
        result = subprocess.run(
            [sys.executable, str(script), "lookup", str(db), "1001"],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(json.loads(result.stdout)["transactions"][0]["transaction_id"], "{sale}")

    def test_download_checks_digest_before_publishing(self):
        class Response(io.BytesIO):
            url = "https://example.org/data.csv"

        output = self.root / "download.csv"
        with patch("uprnlib.downloads.urllib.request.urlopen", side_effect=lambda *a, **k: Response(b"data")):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                uprn_lookup.download("https://example.org/data.csv", output, "0" * 64)
            self.assertFalse(output.exists())
            uprn_lookup.download("https://example.org/data.csv", output, hashlib.sha256(b"data").hexdigest())
        self.assertEqual(output.read_bytes(), b"data")

    @unittest.skipUnless(importlib.util.find_spec("duckdb"), "optional duckdb package not installed")
    def test_duckdb_matches_sqlite_lookup(self):
        self.source("ons_nsul", [["UPRN", "OA21", "PCDS"], ["1001", "", "AA1 1AA"]])
        self.source("hmlr_uprn", [["{sale}", "1001"]])
        self.source("hmlr_inspire", [["{sale}", "123"]])
        self.source("hmlr_price_paid", [
            ["{sale}", "250000", "2026-01-01", "", "D", "N", "F", "", "", "", "", "", "", "", "A", "A"],
        ])
        sqlite = self.build()
        duckdb = self.build("duckdb")
        self.assertEqual(uprn_lookup.lookup(sqlite, "1001"), uprn_lookup.lookup(duckdb, "1001"))
        self.assertEqual(uprn_lookup.lookup(duckdb, "999")["records"], [])

    @unittest.skipUnless(importlib.util.find_spec("duckdb"), "optional duckdb package not installed")
    def test_duckdb_build_with_empty_transaction_tables(self):
        self.source("bduk_omr", [
            ["uprn", "subsidy_control_status", "current_gigabit", "future_gigabit"],
            ["1001", "White", "false", "false"],
        ])
        result = uprn_lookup.lookup(self.build("duckdb"), "1001")
        self.assertEqual(result["records"][0]["data"]["subsidy_control_status"], "White")
        self.assertEqual(result["transactions"], [])
        output = self.root / "cli.duckdb"
        subprocess.run(
            [sys.executable, str(Path(uprn_lookup.__file__)), "build",
             str(self.root / "manifest.json"), str(output), "--format", "duckdb"],
            check=True, capture_output=True, text=True,
        )
        command = subprocess.run(
            [sys.executable, str(Path(uprn_lookup.__file__)), "lookup", str(output), "1001"],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(json.loads(command.stdout), result)

    def test_missing_duckdb_dependency_does_not_create_output(self):
        self.source("hmlr_uprn", [["{sale}", "1001"]])
        with patch.dict(sys.modules, {"duckdb": None}):
            with self.assertRaisesRegex(ValueError, "requires the duckdb Python package"):
                self.build("duckdb")
        self.assertFalse((self.root / "lookup.duckdb").exists())


if __name__ == "__main__":
    unittest.main()
