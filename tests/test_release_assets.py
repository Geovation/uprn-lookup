import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from uprnlib.release_assets import package_database, restore_database


class ReleaseAssetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_round_trip_split_compressed_database(self):
        database = self.root / "lookup.sqlite"
        content = os.urandom(4096)
        database.write_bytes(content)
        info = package_database(database, self.root, "snapshot-sqlite", part_size=256)
        self.assertGreater(len(info["parts"]), 1)
        self.assertTrue(all(part["size"] <= 256 for part in info["parts"]))

        manifest = self.root / "snapshot-manifest.json"
        manifest.write_text(
            json.dumps({"schema_version": 1, "databases": {"sqlite": info}}),
            encoding="utf-8",
        )
        output = self.root / "restored.sqlite"
        restore_database(manifest, "sqlite", output)
        self.assertEqual(output.read_bytes(), content)
        self.assertEqual(info["uncompressed_sha256"], hashlib.sha256(content).hexdigest())

    def test_restore_rejects_a_corrupt_part_without_creating_output(self):
        database = self.root / "lookup.sqlite"
        database.write_bytes(os.urandom(1024))
        info = package_database(database, self.root, "snapshot-sqlite", part_size=128)
        manifest = self.root / "snapshot-manifest.json"
        manifest.write_text(
            json.dumps({"schema_version": 1, "databases": {"sqlite": info}}),
            encoding="utf-8",
        )
        part = self.root / info["parts"][0]["name"]
        part.write_bytes(part.read_bytes() + b"bad")
        output = self.root / "restored.sqlite"
        with self.assertRaisesRegex(ValueError, "part checksum mismatch"):
            restore_database(manifest, "sqlite", output)
        self.assertFalse(output.exists())

    def test_restore_does_not_overwrite_existing_output(self):
        database = self.root / "lookup.sqlite"
        database.write_bytes(b"database")
        info = package_database(database, self.root, "snapshot-sqlite")
        manifest = self.root / "snapshot-manifest.json"
        manifest.write_text(
            json.dumps({"schema_version": 1, "databases": {"sqlite": info}}),
            encoding="utf-8",
        )
        output = self.root / "restored.sqlite"
        output.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "already exists"):
            restore_database(manifest, "sqlite", output)
        self.assertEqual(output.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
