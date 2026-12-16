"""Package and restore GitHub Release database assets."""

import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile


MAX_ASSET_BYTES = 1_800_000_000
GITHUB_ASSET_LIMIT = 2 * 1024**3
CHUNK_SIZE = 1024 * 1024
SHA256_RE = re.compile(r"[a-f0-9]{64}")
ASSET_NAME_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]*")


class SplitWriter:
    def __init__(self, output_dir, prefix, part_size):
        if not isinstance(part_size, int) or not 1 <= part_size < GITHUB_ASSET_LIMIT:
            raise ValueError(f"part size must be between 1 and {GITHUB_ASSET_LIMIT - 1} bytes")
        if not ASSET_NAME_RE.fullmatch(prefix):
            raise ValueError(f"invalid asset prefix: {prefix!r}")
        self.output_dir = Path(output_dir)
        self.prefix = prefix
        self.part_size = part_size
        self.parts = []
        self.stream = None
        self.part_size_written = 0
        self.part_digest = None

    def _open_part(self):
        index = len(self.parts) + 1
        name = f"{self.prefix}.gz.part-{index:04d}"
        path = self.output_dir / name
        if path.exists():
            raise ValueError(f"release asset already exists: {path}")
        self.stream = path.open("xb")
        self.part_size_written = 0
        self.part_digest = hashlib.sha256()
        self.parts.append({"name": name, "path": path, "size": 0, "sha256": None})

    def write(self, data):
        written = 0
        while written < len(data):
            if self.stream is None or self.part_size_written == self.part_size:
                if self.stream is not None:
                    self._close_part()
                self._open_part()
            remaining = self.part_size - self.part_size_written
            chunk = data[written:written + remaining]
            self.stream.write(chunk)
            self.part_digest.update(chunk)
            self.part_size_written += len(chunk)
            self.parts[-1]["size"] = self.part_size_written
            written += len(chunk)
        return written

    def flush(self):
        if self.stream is not None:
            self.stream.flush()

    def _close_part(self):
        self.stream.close()
        self.parts[-1]["sha256"] = self.part_digest.hexdigest()
        self.stream = None

    def close(self):
        if self.stream is not None:
            self._close_part()

    def remove_parts(self):
        self.close()
        for part in self.parts:
            part["path"].unlink(missing_ok=True)


def package_database(database_path, output_dir, prefix, part_size=MAX_ASSET_BYTES):
    database_path = Path(database_path)
    output_dir = Path(output_dir)
    if not database_path.is_file():
        raise ValueError(f"database does not exist: {database_path}")
    output_dir.mkdir(parents=True, exist_ok=True)
    writer = SplitWriter(output_dir, prefix, part_size)
    digest = hashlib.sha256()
    size = 0
    complete = False
    try:
        with database_path.open("rb") as source, gzip.GzipFile(
            fileobj=writer, mode="wb", compresslevel=1, mtime=0
        ) as compressed:
            while chunk := source.read(CHUNK_SIZE):
                digest.update(chunk)
                size += len(chunk)
                compressed.write(chunk)
        writer.close()
        if size == 0:
            raise ValueError(f"database is empty: {database_path}")
        complete = True
    finally:
        if not complete:
            writer.remove_parts()
    return {
        "filename": database_path.name,
        "compression": "gzip",
        "uncompressed_size": size,
        "uncompressed_sha256": digest.hexdigest(),
        "compressed_size": sum(part["size"] for part in writer.parts),
        "parts": [
            {"name": part["name"], "size": part["size"], "sha256": part["sha256"]}
            for part in writer.parts
        ],
    }


def _validate_database_info(info):
    if not isinstance(info, dict):
        raise ValueError("invalid database entry in snapshot manifest")
    if info.get("compression") != "gzip":
        raise ValueError("snapshot database must use gzip compression")
    if not isinstance(info.get("uncompressed_size"), int) or info["uncompressed_size"] < 1:
        raise ValueError("invalid uncompressed database size in snapshot manifest")
    if not isinstance(info.get("uncompressed_sha256"), str) or not SHA256_RE.fullmatch(
        info["uncompressed_sha256"]
    ):
        raise ValueError("invalid database checksum in snapshot manifest")
    parts = info.get("parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("snapshot manifest has no database parts")
    for part in parts:
        if (
            not isinstance(part, dict)
            or not isinstance(part.get("name"), str)
            or Path(part["name"]).name != part["name"]
            or part["name"] in {".", ".."}
            or not ASSET_NAME_RE.fullmatch(part["name"])
            or not isinstance(part.get("size"), int)
            or not 0 < part["size"] < GITHUB_ASSET_LIMIT
            or not isinstance(part.get("sha256"), str)
            or not SHA256_RE.fullmatch(part["sha256"])
        ):
            raise ValueError("invalid database part in snapshot manifest")
    return parts


def _verify_part(path, part):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
    if size != part["size"] or digest.hexdigest() != part["sha256"]:
        raise ValueError(f"snapshot part checksum mismatch: {path.name}")


class ConcatRaw(io.RawIOBase):
    def __init__(self, paths):
        self.paths = paths
        self.index = 0
        self.stream = None

    def readable(self):
        return True

    def readinto(self, buffer):
        view = memoryview(buffer)
        offset = 0
        while offset < len(view):
            if self.stream is None:
                if self.index == len(self.paths):
                    break
                self.stream = self.paths[self.index].open("rb")
                self.index += 1
            count = self.stream.readinto(view[offset:])
            if count:
                offset += count
            else:
                self.stream.close()
                self.stream = None
        return offset

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        super().close()


def restore_database(manifest_path, database_format, output_path):
    manifest_path = Path(manifest_path)
    output_path = Path(output_path)
    if output_path.exists():
        raise ValueError(f"output already exists: {output_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("unsupported snapshot manifest")
    databases = manifest.get("databases")
    if not isinstance(databases, dict) or database_format not in databases:
        raise ValueError(f"snapshot does not contain {database_format!r}")
    info = databases[database_format]
    parts = _validate_database_info(info)
    paths = [manifest_path.parent / part["name"] for part in parts]
    for path, part in zip(paths, parts):
        if not path.is_file():
            raise ValueError(f"snapshot part is missing: {path}")
        _verify_part(path, part)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".uprn-restore-", dir=output_path.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    digest = hashlib.sha256()
    size = 0
    try:
        with ConcatRaw(paths) as raw, io.BufferedReader(raw) as compressed_parts:
            with gzip.GzipFile(fileobj=compressed_parts, mode="rb") as compressed:
                with temporary.open("wb") as output:
                    while chunk := compressed.read(CHUNK_SIZE):
                        output.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
        if size != info["uncompressed_size"] or digest.hexdigest() != info["uncompressed_sha256"]:
            raise ValueError(f"restored {database_format} database checksum mismatch")
        os.link(temporary, output_path)
    finally:
        temporary.unlink(missing_ok=True)
    return output_path
