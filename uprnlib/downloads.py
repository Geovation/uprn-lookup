"""Download source data."""

import os
from pathlib import Path
import tempfile
import urllib.request

from .common import sha256


def download(url, output, expected):
    if not url.startswith("https://"):
        raise ValueError("download URL must use HTTPS")
    if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected.lower()):
        raise ValueError("SHA-256 must be 64 hexadecimal characters")
    if output.exists():
        raise ValueError(f"output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".uprn-download-", dir=output.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        with urllib.request.urlopen(url, timeout=60) as response, temporary.open("wb") as stream:
            if not response.url.startswith("https://"):
                raise ValueError("download redirected to a non-HTTPS URL")
            while chunk := response.read(1024 * 1024):
                stream.write(chunk)
        if sha256(temporary) != expected.lower():
            raise ValueError("download checksum mismatch")
        os.link(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
