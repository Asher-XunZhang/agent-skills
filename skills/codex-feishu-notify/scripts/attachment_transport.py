"""Freeze stable per-part identities and split files below the IM upload limit."""
import hashlib
import json
from pathlib import Path
import re
import shutil

MAX_FILE_BYTES = 20 * 1024 * 1024  # below Feishu IM's 30 MB ceiling


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prepare_transport(event, root, limit=MAX_FILE_BYTES):
    parts = event["rendered_parts"]
    for index, part in enumerate(parts):
        part.setdefault("delivery_key", event["key"] + ":" + str(index))
    if "part_receipts" not in event:
        event["part_receipts"] = {parts[i]["delivery_key"]: event.get("message_ids", [])[i]
                                  for i in range(min(event.get("next_part", 0), len(event.get("message_ids", []))))}
    if "part_failures" not in event:
        event["part_failures"] = {}
        index = event.get("next_part", 0)
        if index < len(parts) and event.get("attempts"):
            event["part_failures"][parts[index]["delivery_key"]] = {
                key: event.get(key) for key in ("attempts", "next_retry", "last_error", "blocked")}
    if event.get("transport_version") != 1 and "exit 10" in event.get("last_error", ""):
        event["gate_blocked"] = True
    if event.get("transport_version") == 1:
        return
    staging = Path(event.get("media_dir") or (Path(root) / "media" / hashlib.sha256(event["key"].encode()).hexdigest()[:20]))
    transport = staging / "transport"
    transport.mkdir(parents=True, mode=0o700, exist_ok=True)
    event["media_dir"] = str(staging)
    regular, chunks, files, used_names = [], [], [], set()
    for index, part in enumerate(parts):
        if part["kind"] not in ("file", "image") or part.get("source", "").startswith(("http://", "https://")):
            regular.append(part)
            continue
        source = Path(part["source"])
        # Old snapshots used NN-name at the media root. Preserve their original names.
        name = part.get("original_name") or (re.sub(r"^\d+-", "", source.name, count=1) if source.parent == staging else source.name)
        part["original_name"] = name
        if part["delivery_key"] in event["part_receipts"]:
            regular.append(part)
            continue
        if source.stat().st_size <= limit:
            if source.name != name:
                normalized = transport / str(index) / name
                normalized.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                shutil.copyfile(source, normalized)
                normalized.chmod(0o600)
                part["source"] = str(normalized)
            regular.append(part)
            continue
        info = {"name": name, "size": source.stat().st_size, "sha256": "", "chunks": []}
        if name.casefold() in used_names:
            name = "{}-{}".format(index, name)
            info["name"] = name
        used_names.add(name.casefold())
        digest = hashlib.sha256()
        directory = transport / ("split-" + hashlib.sha256(part["delivery_key"].encode()).hexdigest()[:12])
        directory.mkdir(mode=0o700, exist_ok=True)
        with source.open("rb") as stream:
            number = 0
            while True:
                block = stream.read(limit)
                if not block:
                    break
                number += 1
                chunk = directory / (name + ".part{:03d}".format(number))
                chunk.write_bytes(block)
                chunk.chmod(0o600)
                digest.update(block)
                info["chunks"].append({"name": chunk.name, "size": len(block), "sha256": hashlib.sha256(block).hexdigest()})
                chunks.append({"kind": "file", "source": str(chunk), "label": part.get("label", name),
                               "delivery_key": part["delivery_key"] + ":chunk:" + str(number)})
        info["sha256"] = digest.hexdigest()
        files.append(info)
    if files:
        manifest = transport / "attachments.json"
        manifest.write_text(json.dumps({"version": 1, "files": files}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        helper = transport / "restore_attachments.py"
        shutil.copyfile(Path(__file__).with_name(helper.name), helper)
        for path in (manifest, helper):
            path.chmod(0o600)
        names = "\n".join("- {}（{} 卷）".format(item["name"], len(item["chunks"])) for item in files)
        regular.append({"kind": "post", "delivery_key": event["key"] + ":transport:notice", "content": {"zh_cn": {
            "title": "大附件分卷 · " + (event.get("title") or "Codex 结果"), "content": [[{"tag": "md", "text":
            names + "\n\n文件超过单件传输大小，已分卷发送。请将本条通知的分卷、`attachments.json` 和 `restore_attachments.py` 下载到同一目录，运行 `python3 restore_attachments.py`（Windows 用 `python -X utf8 restore_attachments.py`）。不同通知的分卷请放入不同目录。脚本校验所有 SHA-256 并还原原文件，不覆盖不同内容的已有文件。"}]]}}})
        regular.extend({"kind": "file", "source": str(path), "delivery_key": event["key"] + ":transport:" + path.name} for path in (manifest, helper))
    event["rendered_parts"] = regular + chunks
    keys = {part["delivery_key"] for part in event["rendered_parts"]}
    event["part_failures"] = {key: value for key, value in event["part_failures"].items() if key in keys}
    event["multipart_files"] = files
    event["transport_version"] = 1


def progress(event):
    parts, receipts = event["rendered_parts"], event["part_receipts"]
    event["message_ids"] = [receipts[p["delivery_key"]] for p in parts if p["delivery_key"] in receipts]
    event["next_part"] = next((i for i, p in enumerate(parts) if p["delivery_key"] not in receipts), len(parts))
    failures = [event["part_failures"].get(p["delivery_key"], {}) for p in parts if p["delivery_key"] not in receipts]
    event["blocked"] = bool(event.get("gate_blocked")) or (bool(failures) and all(f.get("blocked") for f in failures))
    event["attempts"] = max((f.get("attempts", 0) or 0 for f in failures), default=0)
    event["next_retry"] = min((f.get("next_retry", 0) or 0 for f in failures if not f.get("blocked")), default=0)
