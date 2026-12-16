"""Build and query SQLite and DuckDB lookup databases."""

from contextlib import closing, contextmanager
import csv
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

from .adapters import SOURCES, ingest
from .common import sha256, valid_uprn


SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema"
SCHEMA = (SCHEMA_DIR / "tables.sql").read_text(encoding="utf-8")
INDEXES = (SCHEMA_DIR / "indexes.sql").read_text(encoding="utf-8")


def duckdb_module():
    try:
        import duckdb
    except ImportError as exc:
        raise ValueError("DuckDB output requires the duckdb Python package; "
                         "install requirements-duckdb.txt") from exc
    return duckdb


@contextmanager
def duckdb_connection(path, **kwargs):
    duckdb = duckdb_module()
    try:
        with closing(duckdb.connect(str(path), **kwargs)) as db:
            yield db
    except duckdb.Error as exc:
        raise ValueError(f"DuckDB error: {exc}") from exc


def export_duckdb(source, destination):
    tables = ("files", "records", "transaction_uprns", "transaction_inspire", "transactions")
    with tempfile.TemporaryDirectory(prefix=".uprn-export-", dir=destination.parent) as directory:
        with closing(sqlite3.connect(source)) as sqlite, duckdb_connection(destination) as db:
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            for table in tables:
                csv_path = Path(directory) / f"{table}.csv"
                with csv_path.open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
                    cursor = sqlite.execute(f"SELECT * FROM {table}")
                    while rows := cursor.fetchmany(10000):
                        writer.writerows(rows)
                if csv_path.stat().st_size:
                    db.execute(f"COPY {table} FROM ? (FORMAT CSV, FORCE_NOT_NULL *)", [str(csv_path)])
                csv_path.unlink()
            for statement in INDEXES.split(";"):
                if statement.strip():
                    db.execute(statement)


def build(manifest_path, output, database_format="sqlite"):
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sources"), list) or not manifest["sources"]:
        raise ValueError("manifest must contain a non-empty sources list")
    return build_entries(manifest["sources"], manifest_path.parent, output, database_format)


def build_entries(entries, base, output, database_format="sqlite"):
    if database_format not in {"sqlite", "duckdb"}:
        raise ValueError(f"unknown database format: {database_format}")
    if database_format == "duckdb":
        duckdb_module()
    if not entries:
        raise ValueError("at least one source file is required")
    if output.exists():
        raise ValueError(f"output already exists: {output}")
    base = Path(base).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".uprn-build-", suffix=".sqlite", dir=output.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with closing(sqlite3.connect(temporary)) as db:
            db.executescript(SCHEMA)
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("source") not in SOURCES:
                    raise ValueError(f"unknown source: {entry!r}")
                if not isinstance(entry.get("path"), str) or not entry["path"]:
                    raise ValueError("each source needs a path")
                if not isinstance(entry.get("release"), str) or not entry["release"].strip():
                    raise ValueError("each source needs a release")
                path = (base / entry["path"]).resolve()
                try:
                    stored_path = path.relative_to(base).as_posix()
                except ValueError:
                    stored_path = path.name
                digest = sha256(path)
                expected = entry.get("sha256")
                if expected is not None and (not isinstance(expected, str) or digest != expected.lower()):
                    raise ValueError(f"checksum mismatch for {path}")
                file_id = db.execute(
                    "INSERT INTO files(source, release, path, sha256) VALUES (?, ?, ?, ?)",
                    (entry["source"], entry["release"], stored_path, digest),
                ).lastrowid
                count, skipped = ingest(db, file_id, entry["source"], path)
                print(f"{entry['source']}: {count} records, {skipped} skipped", file=sys.stderr)
            db.executescript(INDEXES)
        if database_format == "sqlite":
            os.link(temporary, output)
        else:
            fd, duckdb_name = tempfile.mkstemp(prefix=".uprn-build-", suffix=".duckdb", dir=output.parent)
            os.close(fd)
            duckdb_path = Path(duckdb_name)
            duckdb_path.unlink()
            try:
                export_duckdb(temporary, duckdb_path)
                os.link(duckdb_path, output)
            finally:
                duckdb_path.unlink(missing_ok=True)
    finally:
        temporary.unlink(missing_ok=True)


def query_rows(db, sql, parameters):
    cursor = db.execute(sql, parameters)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def lookup(path, uprn):
    if not valid_uprn(uprn):
        raise ValueError(f"invalid UPRN: {uprn!r}")
    if not path.is_file():
        raise ValueError(f"database does not exist: {path}")
    with path.open("rb") as stream:
        is_sqlite = stream.read(16) == b"SQLite format 3\x00"
    if is_sqlite:
        connection = closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True))
    else:
        connection = duckdb_connection(path, read_only=True)
    with connection as db:
        records = []
        for row in query_rows(db,
            """SELECT r.record_type, r.record_id, r.data, f.source, f.release, f.sha256
               FROM records r JOIN files f ON f.id = r.file_id WHERE r.uprn = ?""", (uprn,)
        ):
            item = row
            item["data"] = json.loads(item["data"])
            records.append(item)
        transactions = []
        for row in query_rows(db,
            """SELECT u.transaction_id, f.release, f.sha256
               FROM transaction_uprns u JOIN files f ON f.id = u.file_id WHERE u.uprn = ?""", (uprn,)
        ):
            item = row
            item["relationship"] = "publisher_linked_transaction"
            transaction_id = item["transaction_id"]
            item["price_paid"] = [
                {"data": json.loads(r["data"]), "release": r["release"], "sha256": r["sha256"]}
                for r in query_rows(db,
                    """SELECT t.data, f.release, f.sha256 FROM transactions t
                       JOIN files f ON f.id = t.file_id WHERE t.transaction_id = ?""", (transaction_id,))
            ]
            item["inspire_candidates"] = [
                r for r in query_rows(db,
                    """SELECT i.inspire_id, f.release, f.sha256 FROM transaction_inspire i
                       JOIN files f ON f.id = i.file_id WHERE i.transaction_id = ?""", (transaction_id,))
            ]
            for candidate in item["inspire_candidates"]:
                candidate["relationship"] = "candidate_via_shared_transaction"
            transactions.append(item)
    return {"uprn": uprn, "records": records, "transactions": transactions}
