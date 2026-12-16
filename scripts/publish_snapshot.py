"""Build, package, and optionally publish the full public UPRN baseline."""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from uprnlib.database import build_entries, duckdb_module
from uprnlib.release_assets import GITHUB_ASSET_LIMIT, package_database
from uprnlib.source_downloads import cached_sources, fetch_sources


REPOSITORY = "Geovation/uprn-lookup"
PUBLISHED_SOURCES = (
    "os_open_uprn",
    "ons_nsul",
    "bduk_omr",
    "os_linked_usrn",
    "os_linked_building_toid",
    "os_linked_road_toid",
    "hmlr_inspire",
)
MINIMUM_FREE_BYTES = 300 * 1024**3


def release_notes(tag, manifest):
    source_releases = sorted({
        (source["source"], source["release"]) for source in manifest["sources"]
    })
    release_list = "\n".join(f"- `{source}`: {release}" for source, release in source_releases)
    attributions = "\n".join(f"- {item}" for item in manifest["attribution"])
    return f"""# UPRN lookup snapshot {tag}

This release contains SQLite and DuckDB lookup databases as gzip-compressed
multipart assets. Download `snapshot-manifest.json` and every part asset, then
reassemble a database with `python3 scripts/restore_snapshot.py`.

The databases combine current public releases; source dates differ:

{release_list}

The database `files` table and the manifest record source releases and
SHA-256 checksums. HMLR lookup releases are collected from the cache's start
date; this is not a historical backfill. INSPIRE links through a shared
transaction are candidate relationships, not confirmed property matches.
This snapshot excludes EPC and Price Paid data.

## Required attribution

{attributions}

Check each publisher's current terms before reuse. This software release does
not change the licences or terms of the source data.
"""


def source_provenance(entries):
    return [
        {
            "source": entry["source"],
            "release": entry["release"],
            "sha256": entry["sha256"],
        }
        for entry in sorted(entries, key=lambda item: (
            item["source"], item["release"], item["sha256"]
        ))
    ]


def validate_tag(tag):
    if not re.fullmatch(r"uprn-data-\d{4}-\d{2}-\d{2}", tag):
        raise ValueError("tag must use the form uprn-data-YYYY-MM-DD")


def ensure_clean_worktree():
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=normal"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    if status:
        raise ValueError("snapshot builds require a clean working tree")


def ensure_publish_ready(tag):
    ensure_clean_worktree()
    upstream = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        cwd=ROOT, capture_output=True, text=True,
    )
    if upstream.returncode:
        raise ValueError("publish requires the current branch to track a remote branch")
    ahead = subprocess.run(
        ["git", "merge-base", "--is-ancestor", "HEAD", upstream.stdout.strip()],
        cwd=ROOT, capture_output=True,
    )
    if ahead.returncode:
        raise ValueError("publish requires the current commit to be pushed to its upstream branch")
    subprocess.run(["gh", "auth", "status"], cwd=ROOT, check=True)
    existing = subprocess.run(
        ["gh", "release", "view", tag, "--repo", REPOSITORY],
        cwd=ROOT, capture_output=True, text=True,
    )
    if existing.returncode == 0:
        raise ValueError(f"release already exists: {tag}")
    if "release not found" not in (existing.stdout + existing.stderr).lower():
        raise ValueError(f"could not check whether release exists: {existing.stderr.strip()}")


def publish_snapshot(tag, destination, preflight=True):
    validate_tag(tag)
    if preflight:
        ensure_publish_ready(tag)
    manifest_path = destination / "snapshot-manifest.json"
    notes_path = destination / "release-notes.md"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1 or manifest.get("tag") != tag:
        raise ValueError(f"invalid prepared snapshot: {manifest_path}")
    databases = manifest.get("databases")
    if not isinstance(databases, dict) or set(databases) != {"sqlite", "duckdb"}:
        raise ValueError("prepared snapshot must contain SQLite and DuckDB")
    software_commit = manifest.get("software_commit")
    current_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
        text=True, check=True,
    ).stdout.strip()
    if software_commit != current_commit:
        raise ValueError("prepared snapshot was built from a different software commit")
    assets = [manifest_path]
    for database_format, info in databases.items():
        if not isinstance(info, dict) or not isinstance(info.get("parts"), list) or not info["parts"]:
            raise ValueError(f"invalid {database_format} assets in snapshot manifest")
        for part in info["parts"]:
            name = part.get("name") if isinstance(part, dict) else None
            if (
                not isinstance(name, str)
                or Path(name).name != name
                or not name.startswith(f"uprn-lookup-{tag}-{database_format}.gz.part-")
                or not isinstance(part.get("size"), int)
                or not 0 < part["size"] < GITHUB_ASSET_LIMIT
            ):
                raise ValueError(f"invalid {database_format} asset name in snapshot manifest")
            path = destination / name
            if not path.is_file() or path.stat().st_size != part.get("size"):
                raise ValueError(f"missing or incorrect snapshot asset: {path}")
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
            if digest.hexdigest() != part.get("sha256"):
                raise ValueError(f"snapshot asset checksum mismatch: {path}")
            assets.append(path)
    if not notes_path.is_file():
        raise ValueError(f"release notes are missing: {notes_path}")
    subprocess.run(
        [
            "gh", "release", "create", tag,
            "--repo", REPOSITORY,
            "--title", f"UPRN lookup data snapshot {tag}",
            "--notes-file", str(notes_path),
            "--target", software_commit,
            "--latest",
            *map(str, assets),
        ],
        cwd=ROOT, check=True,
    )


def build_snapshot(tag, data_dir, release_root, publish):
    validate_tag(tag)
    ensure_clean_worktree()
    destination = release_root / tag
    if destination.exists():
        raise ValueError(f"release output already exists: {destination}")
    release_root.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(release_root).free
    if free_bytes < MINIMUM_FREE_BYTES:
        raise ValueError(
            f"at least {MINIMUM_FREE_BYTES // 1024**3} GiB free disk space is required "
            f"for the full snapshot build; found {free_bytes // 1024**3} GiB"
        )
    if publish:
        ensure_publish_ready(tag)
    duckdb_module()
    fetch_sources(PUBLISHED_SOURCES, data_dir)
    entries = cached_sources(PUBLISHED_SOURCES, data_dir)
    with tempfile.TemporaryDirectory(prefix=f".{tag}-", dir=release_root) as temp_name:
        stage = Path(temp_name)
        database_info = {}
        for database_format, suffix in (("sqlite", "sqlite"), ("duckdb", "duckdb")):
            database = stage / f"uprn-lookup.{suffix}"
            build_entries(entries, ROOT, database, database_format)
            prefix = f"uprn-lookup-{tag}-{database_format}"
            database_info[database_format] = package_database(
                database, stage, prefix,
            )
            database.unlink()

        year = datetime.now(timezone.utc).year
        attribution = [
            f"Contains OS data © Crown copyright and database right {year}.",
            f"Contains Royal Mail data © Royal Mail copyright and database right {year}.",
            f"Contains GeoPlace data © Local Government Information House Limited "
            f"copyright and database right {year}.",
            "Source: Office for National Statistics licensed under the Open "
            "Government Licence v3.0.",
            f"Contains HM Land Registry data © Crown copyright and database right "
            f"{year}. This data is licensed under the Open Government Licence v3.0.",
            f"Contains Building Digital UK data © Crown copyright {year}, licensed "
            "under the Open Government Licence v3.0 except where otherwise stated.",
        ]
        manifest = {
            "schema_version": 1,
            "tag": tag,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "software_commit": subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                text=True, check=True,
            ).stdout.strip(),
            "sources": source_provenance(entries),
            "attribution": attribution,
            "databases": database_info,
        }
        manifest_path = stage / "snapshot-manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        notes_path = stage / "release-notes.md"
        notes_path.write_text(release_notes(tag, manifest), encoding="utf-8")
        os.rename(stage, destination)

    if publish:
        publish_snapshot(tag, destination, preflight=False)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tag",
        default=f"uprn-data-{datetime.now(timezone.utc):%Y-%m-%d}",
        help="snapshot release tag (default: today's UTC date)",
    )
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data" / "sources")
    parser.add_argument("--release-dir", type=Path, default=ROOT / "data" / "releases")
    parser.add_argument(
        "--publish", action="store_true",
        help="upload assets and publish a GitHub Release after building",
    )
    args = parser.parse_args()
    try:
        validate_tag(args.tag)
        destination = args.release_dir.resolve() / args.tag
        if args.publish and destination.exists():
            publish_snapshot(args.tag, destination)
        else:
            destination = build_snapshot(
                args.tag, args.data_dir.resolve(), args.release_dir.resolve(), args.publish,
            )
    except (
        OSError, ValueError, sqlite3.Error, csv.Error, http.client.HTTPException,
        subprocess.CalledProcessError,
    ) as exc:
        parser.exit(1, f"error: {exc}\n")
    print(f"Snapshot assets ready at {destination}")
    if not args.publish:
        print("Review the manifest and release-notes.md before publishing.")


if __name__ == "__main__":
    main()
