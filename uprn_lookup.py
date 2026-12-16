"""Build and query a local, provenance-preserving UPRN lookup."""

import argparse
import csv
import http.client
import json
from pathlib import Path
import sqlite3
import zipfile

from uprnlib.adapters import SOURCES
from uprnlib.database import build, build_entries, lookup
from uprnlib.downloads import download
from uprnlib.source_downloads import cached_sources, fetch_sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fetch_parser = commands.add_parser("fetch", help="download selected publisher datasets")
    fetch_parser.add_argument("--sources", nargs="+", choices=sorted(SOURCES), required=True)
    fetch_parser.add_argument("--data-dir", type=Path, default=Path("data/sources"))
    fetch_parser.add_argument("--accept-price-paid-terms", action="store_true")
    selected_parser = commands.add_parser("build-selected", help="build from downloaded datasets")
    selected_parser.add_argument("--sources", nargs="+", choices=sorted(SOURCES), required=True)
    selected_parser.add_argument("--data-dir", type=Path, default=Path("data/sources"))
    selected_parser.add_argument("--format", choices=("sqlite", "duckdb"), default="sqlite")
    selected_parser.add_argument("--output", type=Path, help="output path (default: lookup.sqlite or lookup.duckdb)")
    build_parser = commands.add_parser("build", help="build a new lookup from CSV files")
    build_parser.add_argument("manifest", type=Path)
    build_parser.add_argument("output", type=Path)
    build_parser.add_argument("--format", choices=("sqlite", "duckdb"), default="sqlite")
    query_parser = commands.add_parser("lookup", help="query a UPRN as JSON")
    query_parser.add_argument("database", type=Path)
    query_parser.add_argument("uprn")
    download_parser = commands.add_parser("download", help="download a release with a known SHA-256")
    download_parser.add_argument("url")
    download_parser.add_argument("output", type=Path)
    download_parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        if args.command == "build":
            build(args.manifest, args.output, args.format)
        elif args.command == "fetch":
            fetch_sources(args.sources, args.data_dir, args.accept_price_paid_terms)
        elif args.command == "build-selected":
            output = args.output or Path(f"lookup.{args.format}")
            if output.exists():
                raise ValueError(f"output already exists: {output}")
            build_entries(cached_sources(args.sources, args.data_dir), Path.cwd(), output, args.format)
        elif args.command == "lookup":
            print(json.dumps(lookup(args.database, args.uprn), indent=2, ensure_ascii=False))
        else:
            download(args.url, args.output, args.sha256)
    except (OSError, ValueError, sqlite3.Error, csv.Error, zipfile.BadZipFile, http.client.HTTPException) as exc:
        parser.exit(1, f"error: {exc}\n")


if __name__ == "__main__":
    main()
