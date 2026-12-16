"""Reassemble and verify one database from downloaded snapshot assets."""

import argparse
import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from uprnlib.release_assets import restore_database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="downloaded snapshot-manifest.json")
    parser.add_argument("format", choices=("sqlite", "duckdb"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        output = restore_database(args.manifest, args.format, args.output)
    except (OSError, ValueError, EOFError, gzip.BadGzipFile, json.JSONDecodeError) as exc:
        parser.exit(1, f"error: {exc}\n")
    print(f"Restored {args.format} database to {output}")


if __name__ == "__main__":
    main()
