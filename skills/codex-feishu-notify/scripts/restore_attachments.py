#!/usr/bin/env python3
"""Restore Feishu attachment volumes and verify every SHA-256 (Python 3.9+)."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


def safe_name(value):
    if not isinstance(value, str) or not value or value in (".", "..") or any(c in value for c in "/\\\0"):
        raise ValueError("Unsafe attachment name")
    return value


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def restore(folder):
    folder = Path(folder).resolve()
    manifest = json.loads((folder / "attachments.json").read_text(encoding="utf-8"))
    if manifest.get("version") != 1:
        raise ValueError("Unsupported manifest")
    restored = []
    for item in manifest["files"]:
        destination = folder / safe_name(item["name"])
        if destination.exists() or destination.is_symlink():
            if not destination.is_symlink() and destination.is_file() and sha256(destination) == item["sha256"]:
                restored.append(destination)
                continue
            raise ValueError("Existing output differs; refusing to overwrite: " + destination.name)
        temporary = None
        try:
            digest, size = hashlib.sha256(), 0
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".restore-", delete=False) as output:
                temporary = Path(output.name)
                for part in item["chunks"]:
                    source = folder / safe_name(part["name"])
                    if source.is_symlink() or source.stat().st_size != part["size"] or sha256(source) != part["sha256"]:
                        raise ValueError("Part verification failed: " + source.name)
                    with source.open("rb") as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b""):
                            output.write(block)
                            digest.update(block)
                            size += len(block)
                output.flush()
                os.fsync(output.fileno())
            if size != item["size"] or digest.hexdigest() != item["sha256"]:
                raise ValueError("Restored file verification failed: " + item["name"])
            # Exclusive creation works on Windows/macOS/Linux and never overwrites.
            created = False
            try:
                with destination.open("xb") as output, temporary.open("rb") as stream:
                    created = True
                    shutil.copyfileobj(stream, output)
            except BaseException:
                if created:
                    destination.unlink(missing_ok=True)
                raise
            restored.append(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return restored


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        for path in restore(Path(__file__).resolve().parent):
            print("Verified: " + path.name)
    except (OSError, ValueError, KeyError) as error:
        print("Restore failed: " + str(error), file=sys.stderr)
        sys.exit(1)
