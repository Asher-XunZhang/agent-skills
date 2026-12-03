"""Deterministic Codex-result cleanup and Feishu post/media conversion."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import zipfile
from urllib.parse import unquote, urlsplit

FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
LINK = re.compile(r"(!?)\[([^\]\n]*)\]\((<[^>\n]+>|(?:[^()\n]|\([^()\n]*\))+)\)")
INLINE = re.compile(r"(`+)(.+?)\1")
TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
MAX_DIRECTORY_FILES = 1000
MAX_DIRECTORY_BYTES = 1024 * 1024 * 1024
BARE_PATH = re.compile(r'(?<![\w:/\\])(?:file://|[A-Za-z]:[\\/]|~?/|\\\\)[^\s`<>"\']+')
FILE_EXTENSIONS = {".svg", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                   ".log", ".jsonl", ".yaml", ".yml", ".toml", ".sh", ".py", ".ipynb", ".parquet", ".zst",
                   ".zip", ".tar", ".gz", ".csv", ".tsv", ".txt", ".md", ".json", ".html", ".mp4", ".mp3", ".heic", ".avif"}
USAGE_HEADER = "范围|输入|其中缓存输入|非缓存输入|输出（含推理）|总数"


def _attributes(text):
    attributes = {}
    for match in re.finditer(r'(\w+)=("(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27)', text):
        value = match.group(2)
        try:
            value = json.loads(value) if value.startswith('"') else value[1:-1]
        except ValueError:
            value = value[1:-1]
        attributes[match.group(1)] = value
    return attributes


def _directive(match):
    name, raw = match.group(1), match.group(2)
    data = _attributes(raw)
    if name == "code-comment":
        result = "**{}**\n{}".format(data.get("title", "代码反馈"), data.get("body", ""))
        if data.get("file"):
            result += "\n位置：`{}{}`".format(data["file"], ":" + data["start"] if data.get("start") else "")
        return result
    if name == "created-thread":
        return "新建会话：`{}`".format(data.get("threadId", data.get("clientThreadId", "")))
    return ""


def strip_usage_details(text):
    """Remove only complete accounting details blocks, preserving fenced examples."""
    lines, output, index, fence = text.splitlines(), [], 0, None
    while index < len(lines):
        line = lines[index]
        match = FENCE.match(line)
        if not fence and re.match(r"\s*<details(?:\s|>)", line, re.I):
            end = next((j for j in range(index, len(lines)) if "</details>" in lines[j].lower()), None)
            if end is not None:
                block = "\n".join(lines[index:end + 1])
                if re.search(r"<summary[^>]*>\s*(?:Token\s*用量|token usage)", block, re.I):
                    index = end + 1
                    continue
        output.append(line)
        if match:
            if fence and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
                fence = None
            elif not fence:
                fence = match.group(1)
        index += 1
    return "\n".join(output)


def clean_result(text, cwd=""):
    """Preserve result content; remove known UI-only metadata outside code."""
    output, media = [], []
    fence, memory_block, usage_table = None, False, False
    source_notice = False
    seen_media = set()

    def add_media(item):
        key = (item["kind"], item["source"])
        if key not in seen_media:
            seen_media.add(key)
            media.append(item)

    def reference(target, label, image, original, discover=False):
        # A drive letter is a local path, not a one-letter URI scheme.
        drive_path = bool(re.match(r"^/?[A-Za-z]:[\\/]", target))
        source_location = bool(re.fullmatch(r"[^:]+\.[A-Za-z0-9_]+:\d+(?::\d+)?", target))
        parsed = urlsplit(target)
        if parsed.scheme in ("http", "https"):
            if image:
                kind = "file" if Path(parsed.path).suffix.lower() in {".svg", ".heic", ".avif"} else "image"
                item = {"kind": kind, "source": target, "label": label or "图片"}
                add_media(item)
                return "{}：{}（[原图链接]({})）".format("图片" if kind == "image" else "附件", label or "图片", target)
            return original
        if not (drive_path or source_location) and parsed.scheme not in ("", "file"):
            return "{}（`{}`）".format(label, target)
        local = unquote(target if drive_path or (source_location and parsed.scheme != "file") else parsed.path)
        fragment = "" if drive_path else parsed.fragment
        if parsed.netloc and ((parsed.scheme == "file" and parsed.netloc.lower() != "localhost")
                              or (os.name == "nt" and not parsed.scheme)):
            # urlsplit treats //server/share as a URL authority. Restore it
            # before Windows pathlib interprets the UNC share anchor.
            local = "//" + parsed.netloc + unquote(parsed.path)
        # Codex links and file URIs commonly use /C:/..., while pathlib on
        # Windows needs C:/... to recognize an absolute drive path.
        if re.match(r"^/[A-Za-z]:[\\/]", local):
            local = local[1:]
        if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", local):
            # A Windows path in a foreign session is not a POSIX-relative file.
            return "{}（本机路径：`{}`）".format(label, local)
        if not local:
            return original
        # Source references such as report.md:12 are locations, not attachments.
        location = re.search(r":\d+(?::\d+)?$", local)
        location_suffix = location.group(0) if location else ""
        if location:
            local = local[:location.start()]
        path = Path(local).expanduser()
        if not path.is_absolute():
            if not cwd:
                return "{}（本机路径：`{}`）".format(label, local + location_suffix)
            path = Path(cwd) / path
        try:
            path = path.resolve()
        except OSError:
            # Keep the explicit reference so snapshotting can report access denial.
            path = path.absolute()
        extension = path.suffix.lower()
        kind = "image" if extension in IMAGE_EXTENSIONS else "file"
        if discover:
            if location_suffix or extension not in IMAGE_EXTENSIONS | FILE_EXTENSIONS:
                return original
            try:
                if not path.is_file():
                    return original
            except OSError:
                return original
        if not location_suffix:
            item = {"kind": kind, "source": str(path), "label": label or path.name}
            add_media(item)
            return "{}：{}".format("图片" if kind == "image" else "附件", label or path.name)
        suffix = location_suffix + (("#" + fragment) if fragment else "")
        return "{}（本机路径：`{}{}`）".format(label or path.name, path, suffix)

    def rewrite_link(match):
        image, label, raw = match.groups()
        return reference(raw.strip().strip("<>"), label, image, match.group(0))

    def discover_paths(fragment):
        for match in BARE_PATH.finditer(fragment):
            tail = fragment[match.start():]
            candidates = [match.group(0)] + [tail[:end.start()] for end in re.finditer(r"[\n\r，；。!?！？]|$", tail)]
            for candidate in candidates:
                target = candidate.strip().rstrip("，。；;,!！？:：)]}）】.")
                reference(target, Path(target).name, False, target, discover=True)
        return fragment

    for line in strip_usage_details((text or "").replace("\r\n", "\n")).splitlines():
        match = FENCE.match(line)
        if fence:
            output.append(line)
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
                fence = None
            continue
        if match:
            fence = match.group(1)
            output.append(line)
            continue
        if memory_block:
            if "</oai-mem-citation>" in line:
                memory_block = False
            continue
        if "<oai-mem-citation>" in line:
            memory_block = "</oai-mem-citation>" not in line
            continue
        compact = re.sub(r"\s+", "", line).strip("|")
        if compact == USAGE_HEADER:
            usage_table = True
            while output and not output[-1].strip():
                output.pop()
            if output and "已落盘" in output[-1] and len(output[-1]) < 200:
                output.pop()
            continue
        if usage_table:
            if line.lstrip().startswith("|") or not line.strip():
                continue
            usage_table = False
        # The accounting note can precede its table by a blank line.
        if "已落盘" in line and "快照" in line and len(line) < 200:
            continue

        def clean_inline(fragment):
            nonlocal source_notice
            if "\ue200cite" in fragment or "\ue200filecite" in fragment:
                source_notice = True
            fragment = re.sub(r"\ue200[^\ue201]*\ue201", "", fragment)
            fragment = re.sub(r":codex-annotation\{[^}]*\}", "", fragment)
            fragment = re.sub(r"::([\w-]+)\{([^}]*)\}", _directive, fragment)
            parts, last = [], 0
            for link in LINK.finditer(fragment):
                parts.append(discover_paths(fragment[last:link.start()]))
                parts.append(rewrite_link(link))
                last = link.end()
            parts.append(discover_paths(fragment[last:]))
            return "".join(parts)

        pieces, position = [], 0
        for span in INLINE.finditer(line):
            pieces.append(clean_inline(line[position:span.start()]))
            token = span.group(2).strip()
            reference(token, Path(token).name, False, span.group(0), discover=True)
            pieces.append(span.group(0))
            position = span.end()
        pieces.append(clean_inline(line[position:]))
        output.append("".join(pieces))
    cleaned = "\n".join(output).strip()
    if source_notice:
        cleaned += "\n\n引用来源请参阅原 Codex 对话。"
    return cleaned, media


def _blocks(text):
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        fence = FENCE.match(lines[i])
        if fence:
            start, marker = i, fence.group(1)
            i += 1
            while i < len(lines):
                closing = FENCE.match(lines[i])
                i += 1
                if closing and closing.group(1)[0] == marker[0] and len(closing.group(1)) >= len(marker) and not closing.group(2).strip():
                    break
            yield "code", lines[start:i]
        elif i + 1 < len(lines) and "|" in lines[i] and TABLE_RULE.match(lines[i + 1]):
            start = i
            i += 2
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                i += 1
            yield "table", lines[start:i]
        else:
            block = [lines[i]]
            i += 1
            while i < len(lines) and lines[i].strip() and not FENCE.match(lines[i]):
                if i + 1 < len(lines) and "|" in lines[i] and TABLE_RULE.match(lines[i + 1]):
                    break
                block.append(lines[i])
                i += 1
            yield "text", block


def _split_text(text, limit):
    while len(text) > limit:
        protected = [(m.start(), m.end()) for pattern in (LINK, INLINE) for m in pattern.finditer(text)]
        candidates = [m.end() for m in re.finditer(r"[\s。！？；，]", text[:limit + 1])
                      if not any(a < m.end() < b for a, b in protected)]
        cut = candidates[-1] if candidates else limit
        for start, end in protected:
            if start < cut < end:
                cut = start if start else end
                break
        yield text[:cut]
        text = text[cut:]
    if text:
        yield text


def split_markdown(text, limit=3000):
    """Split on block/line boundaries, balancing fences and repeating table headers."""
    fragments = []
    for kind, lines in _blocks(text):
        whole = "\n".join(lines)
        if len(whole) <= limit:
            fragments.append(whole)
            continue
        if kind in ("code", "table"):
            if kind == "code":
                marker = FENCE.match(lines[0]).group(1)
                opening, closing = lines[0], marker
                closed = len(lines) > 1 and re.fullmatch(r"\s*" + re.escape(marker) + r"\s*", lines[-1])
                body = lines[1:-1] if closed else lines[1:]
            else:
                opening, closing, body = "\n".join(lines[:2]), "", lines[2:]
            group = []
            for line in body:
                candidate = "\n".join([opening] + group + [line, closing])
                if group and len(candidate) > limit:
                    fragments.append("\n".join([opening] + group + ([closing] if closing else [])))
                    group = []
                group.append(line)
            fragments.append("\n".join([opening] + group + ([closing] if closing else [])))
        else:
            fragments.extend(_split_text(whole, limit))
    chunks, current = [], ""
    for fragment in fragments:
        if current and len(current) + len(fragment) + 2 > limit:
            chunks.append(current)
            current = ""
        current += ("\n\n" if current else "") + fragment
    if current:
        chunks.append(current)
    return chunks or ["本轮已结束，未生成最终文本。"]


def _is_image(path):
    with path.open("rb") as stream:
        header = stream.read(16)
    return (header.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"BM", b"II*\0", b"MM\0*"))
            or (header.startswith(b"RIFF") and header[8:12] == b"WEBP"))


class DirectoryAttachmentError(ValueError):
    pass


class DirectoryLimitError(DirectoryAttachmentError):
    pass


def archive_directory(source, destination):
    """Archive one explicitly referenced directory, without hidden files or links."""
    if (source.name.startswith(".") or source.suffix.lower() in {".app", ".framework", ".bundle"}
            or source == Path.home() or source == Path(source.anchor)
            or any((source / name).is_dir() for name in (".git", ".hg", ".svn"))):
        raise DirectoryAttachmentError("应用、隐藏目录、个人主目录或仓库根目录不自动打包，请引用具体交付文件")
    files, empty_dirs, total = [], [], 0
    def failed(error):
        raise error
    for folder, dirs, names in os.walk(source, followlinks=False, onerror=failed):
        folder = Path(folder)
        dirs[:] = sorted(n for n in dirs if not n.startswith(".") and not (folder / n).is_symlink())
        empty_dirs.append(folder)
        if len(empty_dirs) + len(files) > MAX_DIRECTORY_FILES:
            raise DirectoryLimitError("目录内容超过 {} 项，请改为引用具体文件或较小目录".format(MAX_DIRECTORY_FILES))
        for name in sorted(names):
            path = folder / name
            if name.startswith(".") or path.is_symlink():
                continue
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                continue
            total += info.st_size
            files.append(path)
            if len(files) + len(empty_dirs) > MAX_DIRECTORY_FILES or total > MAX_DIRECTORY_BYTES:
                raise DirectoryLimitError("目录超过 {} 个文件或 {} MiB，请改为引用具体文件或较小目录".format(
                    MAX_DIRECTORY_FILES, MAX_DIRECTORY_BYTES // (1024 * 1024)))
    try:
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
            for folder in empty_dirs:
                arcname = Path(source.name) / folder.relative_to(source)
                archive.writestr(arcname.as_posix().rstrip("/") + "/", b"")
            for path in files:
                archive.write(path, (Path(source.name) / path.relative_to(source)).as_posix())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def prepare_parts(event, root, size=3000, include_thread_id=False, settings=None):
    root = Path(root)
    result, media = clean_result(event.get("result", ""), event.get("cwd", ""))
    attachments, notices = [], []
    event["attachment_issues"] = []
    event["attachments_discovered"] = len(media)
    staging = root / "media" / hashlib.sha256(event["key"].encode()).hexdigest()[:20]
    for index, item in enumerate(media):
        source = item["source"]
        if urlsplit(source).scheme in ("http", "https"):
            from bundle_transport import fetch_remote
            name = Path(unquote(urlsplit(source).path)).name or "remote-attachment"
            destination = staging / ("{:02d}-".format(index) + name[-160:])
            event["media_dir"] = str(staging)
            try:
                fetch_remote(source, destination, settings)
                attachments.append(dict(item, source=str(destination), original_name=name))
            except (OSError, ValueError) as error:
                notices.append("远程图片未附上：{}；保留原链接。".format(item["label"]))
                event["attachment_issues"].append({"source": source, "reason": "remote_download_failed"})
            continue
        path = Path(source)
        destination = None
        try:
            directory = path.is_dir()
            if not directory and not path.is_file():
                event["attachment_issues"].append({"source": str(path), "reason": "not_found"})
                notices.append("附件未找到：{}（本机路径：`{}`）".format(item["label"], path))
                continue
            if not directory and item["kind"] == "image" and not _is_image(path):
                notices.append("图片格式无法识别：{}".format(item["label"]))
                continue
            staging.mkdir(parents=True, mode=0o700, exist_ok=True)
            event["media_dir"] = str(staging)
            name = "{:02d}-{}".format(index, path.name[-160:])
            destination = staging / (name + ".zip" if directory else name)
            if directory:
                archive_directory(path, destination)
            else:
                shutil.copyfile(path, destination)
            destination.chmod(0o600)
            attachments.append(dict(item, kind="file" if directory else item["kind"], source=str(destination),
                                    original_name=path.name + (".zip" if directory else ""), directory_archive=directory))
        except DirectoryAttachmentError as error:
            notices.append("目录未附上：{}（{}）".format(item["label"], error))
            event["attachment_issues"].append({"source": str(path), "reason": "directory_limit" if isinstance(error, DirectoryLimitError) else "directory_not_artifact"})
        except (PermissionError, FileNotFoundError) as error:
            event["attachment_issues"].append({"source": str(path), "reason": "permission_denied" if isinstance(error, PermissionError) else "not_found"})
            reason = "系统权限限制，未附上附件" if isinstance(error, PermissionError) else "附件已移动或删除"
            notices.append("{}：{}（本机路径：`{}`）".format(reason, item["label"], path))
            if destination is not None:
                try:
                    destination.unlink(missing_ok=True)
                except OSError:
                    pass

    if notices:
        result += "\n\n" + "\n\n".join(notices)
    chunks = split_markdown(result, size)
    title = "Codex 通知配置测试" if event.get("test") else "Codex 本轮结果"
    title += " · " + " ".join((event.get("title") or "Codex 对话").split())[:160]
    metadata = []
    if event.get("cwd"):
        metadata.append("工作目录：" + event["cwd"])
    if include_thread_id and event.get("thread_id"):
        metadata.append("会话：" + event["thread_id"])
    posts = []
    for index, chunk in enumerate(chunks):
        content = [[{"tag": "text", "text": line}] for line in metadata]
        content.append([{"tag": "md", "text": chunk}])
        suffix = "（{}/{}）".format(index + 1, len(chunks)) if len(chunks) > 1 else ""
        posts.append({"kind": "post", "content": {"zh_cn": {"title": title + suffix, "content": content}}})
    # A single unbreakable code/table row can exceed the normal message budget.
    if any(len(json.dumps(p["content"], ensure_ascii=False).encode()) > 24000 for p in posts):
        staging.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = staging / "完整结果.md"
        path.write_bytes(result.encode("utf-8"))
        path.chmod(0o600)
        event["media_dir"] = str(staging)
        posts = [{"kind": "post", "content": {"zh_cn": {"title": title, "content": [
            [{"tag": "text", "text": "结果包含超长连续内容，完整文本已作为 Markdown 附件发送。"}]]}}}]
        attachments.insert(0, {"kind": "file", "source": str(path), "label": "完整结果"})
    return posts + attachments


def cleanup_media(event, root):
    path = Path(event.get("media_dir", "/nonexistent"))
    if path.parent == Path(root) / "media" and path.is_dir():
        shutil.rmtree(path)
