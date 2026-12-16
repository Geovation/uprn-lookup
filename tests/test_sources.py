import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request
import zipfile

from uprnlib import source_downloads as downloads
from uprnlib.adapters import SOURCES


def archive(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zipped:
        for name, content in files.items():
            zipped.writestr(name, content)
    return buffer.getvalue()


class SourceDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_extract_cache_and_detect_corruption(self):
        data = archive({"Data/NSUL_1.csv": "UPRN,OA\n1001,A\n",
                        "Documents/NSUL_guide.csv": "not data",
                        "../Data/NSUL_bad.csv": "not data"})
        def fake_transfer(url, target, token=None, expected_md5=None):
            target.write_bytes(data)
        artifact = {"url": "https://example.test/data.zip", "zip": True,
                    "member": r"Data/NSUL_.*\.csv"}
        with patch.object(downloads, "transfer", side_effect=fake_transfer) as transfer:
            result = downloads.snapshot(self.root, "ons_nsul", "releases", "2026-09", [artifact])
            self.assertEqual(len(result), 1)
            self.assertEqual(Path(result[0]["path"]).read_text(), "UPRN,OA\n1001,A\n")
            self.assertEqual(downloads.snapshot(self.root, "ons_nsul", "releases", "2026-09", [artifact]), result)
            self.assertEqual(transfer.call_count, 1)
            Path(result[0]["path"]).write_text("corrupted")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                downloads.snapshot(self.root, "ons_nsul", "releases", "2026-09", [artifact])

    def test_failed_or_unexpected_archives_are_not_published(self):
        data = archive({"unexpected.csv": "data"})
        with patch.object(downloads, "transfer", side_effect=lambda url, target, *a: target.write_bytes(data)):
            with self.assertRaisesRegex(ValueError, "no matching CSV"):
                downloads.snapshot(self.root, "ons_nsul", "releases", "2026-09",
                                   [{"url": "https://example.test", "zip": True, "member": r"Data/NSUL_.*\.csv"}])
        self.assertFalse((self.root / "ons_nsul/releases/2026-09").exists())

    def test_os_metadata_and_checksum(self):
        content = archive({"osopenuprn_202612.csv": "UPRN\n1001\n"})
        metadata = [{"version": "2026-12"}, [{
            "format": "CSV", "area": "GB", "fileName": "osopenuprn_202612_csv.zip",
            "url": "https://example.test/zip", "md5": hashlib.md5(content).hexdigest(),
        }]]
        with patch.object(downloads, "get_json", side_effect=metadata), \
             patch.object(downloads, "open_url", return_value=io.BytesIO(content)):
            result = downloads.fetch_os(self.root, "os_open_uprn")
        self.assertEqual(result[0]["release"], "2026-12")
        changed = [metadata[0], [{**metadata[1][0], "md5": "0" * 32}]]
        with patch.object(downloads, "get_json", side_effect=changed), \
             patch.object(downloads, "open_url") as network:
            with self.assertRaisesRegex(ValueError, "publisher checksum changed"):
                downloads.fetch_os(self.root, "os_open_uprn")
            network.assert_not_called()
        with patch.object(downloads, "open_url", return_value=io.BytesIO(content)):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                downloads.transfer("https://example.test", self.root / "bad", expected_md5="0" * 32)

    def test_bduk_includes_all_regions_and_unassigned_not_sample(self):
        attachments = [{"attachment_type": "file", "content_type": "application/zip",
                        "url": f"https://example.test/{n}.zip"} for n in range(10)]
        attachments += [
            {"attachment_type": "file", "content_type": "text/csv", "title": "sample",
             "url": "https://example.test/sample.csv"},
            {"attachment_type": "file", "content_type": "text/csv", "title": "No geographical region",
             "url": "https://example.test/no-region.csv"},
        ]
        def fake_transfer(url, target, token=None, expected_md5=None):
            self.assertNotIn("sample", url)
            content = archive({"BDUK_uprn_release_part.csv": "UPRN\n1001\n"}) if url.endswith(".zip") else b"UPRN\n1002\n"
            target.write_bytes(content)
        with patch.object(downloads, "get_json", return_value={"details": {"attachments": attachments}}), \
             patch.object(downloads, "transfer", side_effect=fake_transfer):
            result = downloads.fetch_bduk(self.root)
        self.assertEqual(len(result), 11)

    def test_epc_api_downloads_both_certificate_types(self):
        content = archive({"2026.csv": "UPRN,CERTIFICATE_NUMBER,UPRN_SOURCE\n1001,abc,Assessor\n"})
        def fake_transfer(url, target, token=None, expected_md5=None):
            self.assertEqual(token, "secret-token")
            target.write_bytes(content)
        with patch.object(downloads, "get_json", return_value={"data": {"lastUpdated": "2026-11-01T00:31:19Z"}}) as api, \
             patch.object(downloads, "transfer", side_effect=fake_transfer):
            result = downloads.fetch_epc(self.root, "secret-token")
        self.assertEqual(len(result), 2)
        self.assertTrue(any("non-domestic/csv/info" in call.args[0] for call in api.call_args_list))
        self.assertNotIn("secret-token", json.dumps(result))

    def test_auth_header_never_redirects_to_another_host(self):
        handler = downloads.SafeRedirect()
        request = Request("https://api.example.test/start", headers={"Authorization": "Bearer secret"})
        same_host = handler.redirect_request(request, None, 302, "", {}, "https://api.example.test/archive")
        self.assertEqual(same_host.get_header("Authorization"), "Bearer secret")
        redirected = handler.redirect_request(request, None, 302, "", {}, "https://files.example.test/archive")
        self.assertIsNone(redirected.get_header("Authorization"))
        with self.assertRaisesRegex(ValueError, "non-HTTPS"):
            handler.redirect_request(request, None, 302, "", {}, "http://api.example.test/archive")

    def test_hmlr_accumulates_months_and_builds_from_cache(self):
        month = ["sep"]
        def metadata(url):
            prefix = "pp-inspire-id-lookup" if "inspire" in url else "pp-uprn-lookup"
            return {"details": {"body": f'<a href="https://price-paid-data.publicdata.landregistry.gov.uk/{prefix}-{month[0]}-2026.csv">CSV</a>'}}
        def fake_transfer(url, target, token=None, expected_md5=None):
            target.write_text("{sale},123\n" if "inspire" in url else "{sale},1001\n")
        with patch.object(downloads, "get_json", side_effect=metadata), \
             patch.object(downloads, "transfer", side_effect=fake_transfer):
            downloads.fetch_sources(["hmlr_inspire"], self.root)
            month[0] = "oct"
            downloads.fetch_sources(["hmlr_inspire"], self.root)
        entries = downloads.cached_sources(["hmlr_inspire"], self.root)
        self.assertEqual([(x["source"], x["release"]) for x in entries], [
            ("hmlr_uprn", "2026-09"), ("hmlr_uprn", "2026-10"),
            ("hmlr_inspire", "2026-09"), ("hmlr_inspire", "2026-10"),
        ])
        output = self.root / "lookup.sqlite"
        script = Path(__file__).resolve().parents[1] / "uprn_lookup.py"
        subprocess.run([sys.executable, str(script), "build-selected", "--sources", "hmlr_inspire",
                        "--data-dir", str(self.root), "--output", str(output)],
                       check=True, capture_output=True, text=True)
        result = subprocess.run([sys.executable, str(script), "lookup", str(output), "1001"],
                                check=True, capture_output=True, text=True)
        self.assertEqual(len(json.loads(result.stdout)["transactions"]), 2)

    def test_required_authorization_and_terms_fail_before_download(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(downloads, "get_json") as metadata:
            with self.assertRaisesRegex(ValueError, "EPC_API_TOKEN"):
                downloads.fetch_sources(["os_open_uprn", "epc"], self.root)
            with self.assertRaisesRegex(ValueError, "accept-price-paid-terms"):
                downloads.fetch_sources(["os_open_uprn", "hmlr_price_paid"], self.root)
            metadata.assert_not_called()
        with patch.dict(os.environ, {"EPC_API_TOKEN": "secret\ninvalid"}):
            with self.assertRaisesRegex(ValueError, "invalid format") as error:
                downloads.fetch_sources(["epc"], self.root)
            self.assertNotIn("secret", str(error.exception))

    def test_selector_sources_match_available_adapters(self):
        js = (Path(__file__).resolve().parents[1] / "docs" / "data-selector.js").read_text()
        self.assertEqual(set(re.findall(r'^\s*\["([a-z0-9_]+)",', js, re.MULTILINE)), SOURCES)

    def test_missing_cached_data_is_an_error(self):
        incomplete = self.root / "ons_nsul" / "releases" / ".download-in-progress"
        incomplete.mkdir(parents=True)
        (incomplete / "receipt.json").write_text("[]")
        with self.assertRaisesRegex(ValueError, "run fetch first"):
            downloads.cached_sources(["ons_nsul"], self.root)


if __name__ == "__main__":
    unittest.main()
