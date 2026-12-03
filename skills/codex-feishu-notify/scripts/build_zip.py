#!/usr/bin/env python3
"""Build a reproducible, allowlisted Skill archive without runtime/account data."""
import argparse
import hashlib
from pathlib import Path
import re
import stat
import zipfile

ROOT = Path(__file__).resolve().parent.parent
FILES = (
    "LICENSE", "COMPATIBILITY.md", "SKILL.md", "INSTALL.md", "package.json", "install.command", "agents/openai.yaml",
    "references/setup.md", "references/operations.md", "scripts/manage.py",
    "scripts/notify.py", "scripts/format_result.py", "scripts/test_notify.py",
    "scripts/test_manage.py", "scripts/build_zip.py", "install.ps1",
    "scripts/platform_support.py", "scripts/windows_service.ps1",
    "references/bridge-integration.md", "scripts/bridge_delivery.py", "scripts/test_bridge_delivery.py",
    "scripts/test_paths.py", "scripts/test_platform.py", "references/validation.md",
    "scripts/bundle_transport.py", "scripts/drive_delivery.py", "scripts/lark_client.py", "scripts/test_bundle.py",
    "scripts/attachment_transport.py", "scripts/restore_attachments.py", "scripts/test_attachments.py",
)


def build(output):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = {}
    for name in FILES:
        path = ROOT / name
        if path.is_symlink():
            raise RuntimeError("Refusing symlink: " + name)
        data = path.read_bytes()
        if re.search(rb"/Users/[A-Za-z0-9._-]+/", data) or re.search(rb"\b(?:ou|oc|cli)_[0-9a-f]{12,}\b", data):
            raise RuntimeError("Machine path or real account ID in " + name)
        payload[name] = data
    manifest = "".join(hashlib.sha256(data).hexdigest() + "  " + name + "\n"
                       for name, data in sorted(payload.items()))
    payload["MANIFEST.sha256"] = manifest.encode()
    (ROOT / "MANIFEST.sha256").write_bytes(payload["MANIFEST.sha256"])
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(payload.items()):
            entry = zipfile.ZipInfo("codex-feishu-notify/" + name, (2026, 1, 1, 0, 0, 0))
            mode = 0o755 if name == "install.command" else 0o644
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | mode) << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix + ".sha256").write_text(digest + "  " + output.name + "\n", encoding="utf-8")
    print(str(output.resolve()))
    print("SHA256 " + digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
