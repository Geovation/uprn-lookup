"""Shared source-file and identifier utilities."""

import hashlib


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid_uprn(value):
    return value.isascii() and value.isdigit() and 1 <= len(value) <= 12
