"""Download selected publisher releases into a local, provenance-checked cache."""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
import urllib.request
import zipfile

from . import catalog
from .adapters import SOURCES
from .common import sha256


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("publisher redirected to a non-HTTPS URL")
        redirected = super().redirect_request(request, fp, code, msg, headers, newurl)
        if redirected and urlsplit(request.full_url).netloc != urlsplit(newurl).netloc:
            redirected.remove_header("Authorization")
        return redirected


def open_url(url, token=None):
    if urlsplit(url).scheme != "https":
        raise ValueError("publisher URL must use HTTPS")
    headers = {"Accept": "application/json"} if token else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        return urllib.request.build_opener(SafeRedirect()).open(request, timeout=120)
    except HTTPError as exc:
        raise ValueError(f"publisher request failed with HTTP {exc.code}") from exc
    except URLError as exc:
        raise ValueError(f"publisher request failed: {type(exc.reason).__name__}") from exc


def get_json(url, token=None):
    with closing(open_url(url, token)) as response:
        return json.load(response)


def transfer(url, target, token=None, expected_md5=None):
    digest = hashlib.md5() if expected_md5 else None
    with closing(open_url(url, token)) as response, target.open("wb") as stream:
        while chunk := response.read(1024 * 1024):
            stream.write(chunk)
            if digest:
                digest.update(chunk)
    if digest and digest.hexdigest() != expected_md5.lower():
        raise ValueError("publisher download checksum mismatch")


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.urls.extend(value for key, value in attrs if key == "href" and value)


def publication_links(body):
    parser = Links()
    parser.feed(body)
    return parser.urls


def one(items, description):
    if len(items) != 1:
        raise ValueError(f"expected one {description}, found {len(items)}")
    return items[0]


def validate_component(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", value):
        raise ValueError("publisher release identifier is invalid")
    return value


def read_receipt(directory, source, release):
    receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))
    if not isinstance(receipt, list) or not receipt:
        raise ValueError(f"invalid source receipt: {directory}")
    entries = []
    for entry in receipt:
        name = entry.get("path") if isinstance(entry, dict) else None
        if (not isinstance(name, str) or not re.fullmatch(r"part-[0-9]+\.csv", name)
                or entry.get("source") != source or entry.get("release") != release):
            raise ValueError(f"invalid source receipt: {directory}")
        path = directory / name
        if sha256(path) != entry.get("sha256"):
            raise ValueError(f"cached source checksum mismatch: {path}")
        entries.append({**entry, "path": str(path.resolve())})
    return entries


def snapshot(root, source, variant, release, artifacts, token=None):
    release = validate_component(release)
    parent = root / source / variant
    destination = parent / release
    if destination.exists():
        entries = read_receipt(destination, source, release)
        expected = {item["md5"].lower() for item in artifacts if item.get("md5")}
        if expected and {entry.get("publisher_md5") for entry in entries} != expected:
            raise ValueError(f"{source}: publisher checksum changed for cached release {release}; "
                             f"remove {destination} and fetch again")
        return entries
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".download-", dir=parent) as name:
        stage = Path(name)
        entries = []
        for artifact in artifacts:
            archive = stage / "download"
            transfer(artifact["url"], archive, token, artifact.get("md5"))
            if artifact.get("zip"):
                with zipfile.ZipFile(archive) as zipped:
                    members = [member for member in zipped.infolist()
                               if not member.is_dir() and re.fullmatch(artifact["member"], member.filename, re.I)]
                    if not members:
                        raise ValueError(f"{source}: no matching CSV files in publisher archive")
                    for member in members:
                        target = stage / f"part-{len(entries):05d}.csv"
                        with zipped.open(member) as input_stream, target.open("wb") as output_stream:
                            shutil.copyfileobj(input_stream, output_stream, length=1024 * 1024)
                        entry = {"source": source, "release": release,
                                 "path": target.name, "sha256": sha256(target)}
                        if artifact.get("md5"):
                            entry["publisher_md5"] = artifact["md5"].lower()
                        entries.append(entry)
                archive.unlink()
            else:
                target = stage / f"part-{len(entries):05d}.csv"
                archive.rename(target)
                entries.append({"source": source, "release": release,
                                "path": target.name, "sha256": sha256(target)})
        if not entries:
            raise ValueError(f"{source}: no publisher files found")
        (stage / "receipt.json").write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
        if destination.exists():
            raise ValueError(f"source release already exists: {destination}")
        os.rename(stage, destination)
    return read_receipt(destination, source, release)


def fetch_os(root, source):
    product, part, member = catalog.OS_PRODUCTS[source]
    metadata = get_json(f"{catalog.OS_API}/{product}")
    downloads = get_json(f"{catalog.OS_API}/{product}/downloads")
    choices = [item for item in downloads if item.get("format") == "CSV" and item.get("area") == "GB"
               and (part is None or part in item.get("fileName", ""))]
    selected = one(choices, f"{source} OS CSV download")
    checksum = selected.get("md5")
    if not isinstance(checksum, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", checksum):
        raise ValueError(f"{source}: missing OS download checksum")
    return snapshot(root, source, "releases", metadata.get("version"),
                    [{"url": selected["url"], "md5": checksum, "zip": True, "member": member}])


def fetch_nsul(root):
    return snapshot(root, "ons_nsul", "releases", catalog.NSUL_RELEASE,
                    [{"url": catalog.NSUL_URL, "zip": True, "member": r"Data/NSUL_.*\.csv"}])


def fetch_bduk(root):
    publication = get_json(catalog.BDUK_PUBLICATION)
    attachments = publication["details"]["attachments"]
    regions = [item["url"] for item in attachments
               if item.get("attachment_type") == "file" and item.get("content_type") == "application/zip"]
    no_region = [item["url"] for item in attachments
                 if item.get("attachment_type") == "file"
                 and "no geographical region" in item.get("title", "").lower()
                 and item.get("content_type") == "text/csv"]
    if len(regions) != 10 or len(no_region) != 1:
        raise ValueError("BDUK publication does not contain the expected ten regions and unassigned CSV")
    artifacts = [{"url": url, "zip": True, "member": r".*BDUK_uprn_release_.*\.csv"}
                 for url in regions]
    artifacts.append({"url": no_region[0]})
    return snapshot(root, "bduk_omr", "releases", catalog.BDUK_RELEASE, artifacts)


def validate_epc_token(token):
    if not token:
        raise ValueError("EPC requires EPC_API_TOKEN; obtain a bearer token from the publisher's account page")
    if not token.isascii() or any(char.isspace() or ord(char) < 33 or ord(char) == 127 for char in token):
        raise ValueError("EPC_API_TOKEN has an invalid format")
    return token


def fetch_epc(root, token):
    validate_epc_token(token)
    entries = []
    for variant in ("domestic", "non-domestic"):
        url = f"{catalog.EPC_API}/{variant}/csv"
        info = get_json(f"{url}/info", token)
        updated = info["data"]["lastUpdated"]
        try:
            timestamp = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                raise ValueError("missing timezone")
            release = timestamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H%M%S.%fZ")
        except (AttributeError, ValueError) as exc:
            raise ValueError("EPC API returned an invalid release timestamp") from exc
        entries.extend(snapshot(root, "epc", variant, release,
                                [{"url": url, "zip": True, "member": r".*\.csv"}], token))
    return entries


def fetch_hmlr(root, source):
    page, prefix = catalog.HMLR_LOOKUPS[source]
    data = get_json(catalog.HMLR_API + page)
    links = publication_links(data["details"]["body"])
    pattern = re.compile(rf"https://price-paid-data\.publicdata\.landregistry\.gov\.uk/{prefix}-([a-z]{{3}}-\d{{4}})\.csv")
    matches = [(url, pattern.fullmatch(url)) for url in links if pattern.fullmatch(url)]
    url, match = one(matches, f"{source} current HMLR CSV")
    try:
        release = datetime.strptime(match.group(1), "%b-%Y").strftime("%Y-%m")
    except ValueError as exc:
        raise ValueError(f"{source}: invalid publisher month") from exc
    snapshot(root, source, "months", release, [{"url": url}])
    parent = root / source / "months"
    entries = []
    for receipt in sorted(parent.glob("*/receipt.json")):
        if receipt.parent.name.startswith("."):
            continue
        entries.extend(read_receipt(receipt.parent, source, receipt.parent.name))
    return entries


def fetch_price_paid(root, accept_terms=False):
    data = get_json(catalog.HMLR_API + "price-paid-data-downloads")
    links = publication_links(data["details"]["body"])
    months = set()
    for link in links:
        match = re.fullmatch(r"/government/statistical-data-sets/price-paid-data-([a-z]+-\d{4})", link)
        if match:
            months.add(match.group(1))
    month = one(sorted(months), "current Price Paid release")
    try:
        release = datetime.strptime(month, "%B-%Y").strftime("%Y-%m")
    except ValueError as exc:
        raise ValueError("invalid Price Paid release month") from exc
    destination = root / "hmlr_price_paid" / "releases" / release
    if not destination.exists() and not accept_terms:
        raise ValueError(f"downloading Price Paid Data signifies agreement to its terms: {catalog.PRICE_PAID_TERMS}; "
                         "read them and rerun with --accept-price-paid-terms if you agree")
    return snapshot(root, "hmlr_price_paid", "releases", release,
                    [{"url": "https://price-paid-data.publicdata.landregistry.gov.uk/pp-complete.csv"}])


def selected_sources(sources):
    requested = list(dict.fromkeys(sources))
    if not requested:
        raise ValueError("select at least one source")
    unknown = set(requested) - SOURCES
    if unknown:
        raise ValueError(f"unknown source: {', '.join(sorted(unknown))}")
    if {"hmlr_inspire", "hmlr_price_paid"} & set(requested) and "hmlr_uprn" not in requested:
        requested.insert(0, "hmlr_uprn")
        print("Adding hmlr_uprn, required to connect HMLR data to UPRNs", file=sys.stderr)
    return requested


def fetch_sources(sources, root, accept_price_paid_terms=False):
    requested = selected_sources(sources)
    if "epc" in requested:
        validate_epc_token(os.environ.get("EPC_API_TOKEN"))
    if "hmlr_price_paid" in requested and not accept_price_paid_terms:
        raise ValueError(f"Price Paid Data has download terms: {catalog.PRICE_PAID_TERMS}; "
                         "read them and rerun with --accept-price-paid-terms if you agree")
    entries = []
    for source in requested:
        print(f"Preparing {source}", file=sys.stderr)
        try:
            if source in catalog.OS_PRODUCTS:
                entries.extend(fetch_os(root, source))
            elif source == "ons_nsul":
                entries.extend(fetch_nsul(root))
            elif source == "bduk_omr":
                entries.extend(fetch_bduk(root))
            elif source == "epc":
                entries.extend(fetch_epc(root, os.environ.get("EPC_API_TOKEN")))
            elif source in catalog.HMLR_LOOKUPS:
                entries.extend(fetch_hmlr(root, source))
            else:
                entries.extend(fetch_price_paid(root, accept_price_paid_terms))
        except (KeyError, TypeError) as exc:
            raise ValueError(f"{source}: invalid publisher metadata ({exc})") from exc
    return entries


def cached_sources(sources, root):
    entries = []
    for source in selected_sources(sources):
        variants = ("domestic", "non-domestic") if source == "epc" else (
            ("months",) if source in catalog.HMLR_LOOKUPS else ("releases",))
        for variant in variants:
            receipts = sorted(receipt for receipt in (root / source / variant).glob("*/receipt.json")
                              if not receipt.parent.name.startswith("."))
            if not receipts:
                raise ValueError(f"no cached {source} {variant} data; run fetch first")
            if variant != "months":
                receipts = receipts[-1:]
            for receipt in receipts:
                entries.extend(read_receipt(receipt.parent, source, receipt.parent.name))
    return entries
