#!/usr/bin/python3
"""Forward local Codex final results to Feishu without making model requests."""

import argparse
import datetime as dt
import hashlib
import json
import logging
import logging.handlers
import os
import re
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

from format_result import cleanup_media, prepare_parts
from attachment_transport import prepare_transport, progress
from bridge_delivery import BridgeDelivery
from platform_support import FileLock, hidden_process, runtime_default

ROOT = runtime_default().resolve()
LOG = logging.getLogger("codex-feishu-notify")


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        os.chmod(temporary, 0o600)
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def timestamp(value):
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return 0


def legacy_message_parts(event, size=3000):
    result = event.get("result") or "本轮已结束，未生成最终文本。"
    chunks = [result[i:i + size] for i in range(0, len(result), size)]
    title = event.get("title") or "Codex 对话"
    heading = "Codex 通知配置测试" if event.get("test") else "Codex 本轮已结束"
    metadata = "任务：" + title
    if event.get("cwd"):
        metadata += "\n目录：" + event["cwd"]
    if event.get("thread_id"):
        metadata += "\n会话：" + event["thread_id"]
    return ["{}{}\n{}\n\n{}".format(
        heading, "（{}/{}）".format(i + 1, len(chunks)) if len(chunks) > 1 else "",
        metadata, chunk) for i, chunk in enumerate(chunks)]


def send_message(settings, message, key):
    environment = os.environ.copy()
    if settings.get("proxy"):
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            environment[name] = settings["proxy"]
        environment["NO_PROXY"] = "localhost,127.0.0.1,::1"
    command = [settings["lark_cli"]]
    if settings.get("profile"):
        command.extend(["--profile", settings["profile"]])
    command.extend(["im", "+messages-send", "--as", "bot",
               "--chat-id" if settings.get("recipient_type") == "chat" else "--user-id", settings["recipient_id"],
               "--idempotency-key", hashlib.sha256(key.encode()).hexdigest()[:40]])
    directory, payload = None, None
    if message["kind"] == "post":
        command.extend(["--msg-type", "post", "--content", "-"])
        payload = json.dumps(message["content"], ensure_ascii=False)
    elif message["kind"] in ("image", "file"):
        source = message["source"]
        if source.startswith(("https://", "http://")):
            command.extend(["--" + message["kind"], source])
        else:
            path = Path(source).resolve()
            directory = str(path.parent)
            command.extend(["--" + message["kind"], path.name])
    else:
        command.extend(["--text", "-"])
        payload = message["text"]
    completed = subprocess.run(command, input=payload, text=True, capture_output=True,
                               cwd=directory, env=environment, timeout=90, encoding="utf-8", **hidden_process())
    response = None
    for output in (completed.stdout, completed.stderr):
        try:
            candidate = json.loads(output)
            if isinstance(candidate, dict):
                response = candidate
                break
        except ValueError:
            pass
    if response is None:
        detail = re.sub(r'(?i)(bearer\s+|(?:access_token|app_secret|refresh_token)[\"\s:=]+)[^\s,\"}]+',
                        r'\1[REDACTED]', (completed.stderr or completed.stdout or "no output"))
        raise DeliveryError("lark-cli exit {}: {}".format(completed.returncode, detail[:400]),
                            blocked=completed.returncode == 10)
    if completed.returncode or response.get("ok") is not True:
        error = response.get("error", {})
        raise DeliveryError("lark-cli exit {}: {} {}".format(
            completed.returncode, error.get("type", ""), error.get("message", "")), blocked=completed.returncode == 10)
    message_id = response.get("data", response).get("message_id")
    if not message_id:
        raise DeliveryError("lark-cli returned success without message_id")
    return message_id


class DeliveryError(RuntimeError):
    def __init__(self, message, blocked=False):
        super().__init__(message)
        self.blocked = blocked


class Watcher:
    def __init__(self, root, settings, sender=send_message):
        self.root = Path(root)
        self.settings = settings
        self.sender = sender
        self.bridge = BridgeDelivery(settings)
        seed = load_json(self.root / "seed.json", {})
        self.state = load_json(self.root / "state.json", None) or {
            "armed_at": seed.get("armed_at", dt.datetime.now(dt.timezone.utc).isoformat()),
            "files": {}, "pending": {}, "sent": {},
        }
        self.seed_offsets = seed.get("active_offsets", {})
        self.titles = dict(settings.get("thread_titles", {}))
        self.title_mtime = None
        self.dirty = False
        self.should_stop = lambda: False

    def save(self):
        if self.dirty:
            write_json(self.root / "state.json", self.state)
            self.dirty = False

    def update_titles(self):
        path = Path(self.settings["codex_home"]) / "session_index.jsonl"
        try:
            modified = path.stat().st_mtime_ns
            if modified == self.title_mtime:
                return
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if item.get("id") and item.get("thread_name"):
                        self.titles[item["id"]] = item["thread_name"]
            self.title_mtime = modified
        except OSError:
            pass

    def metadata(self, path):
        with path.open("rb") as stream:
            for _ in range(4):
                line = stream.readline()
                if not line:
                    break
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("type") == "session_meta":
                    meta = record.get("payload", {})
                    source = meta.get("source")
                    ignored = (isinstance(source, dict) and "subagent" in source)
                    ignored = ignored or bool(meta.get("parent_thread_id"))
                    return {"thread_id": meta.get("id", ""), "cwd": meta.get("cwd", ""),
                            "ignored": ignored, "originator": meta.get("originator", "")}
        return None

    def enqueue(self, event):
        key = event["key"]
        if key in self.state["sent"] or key in self.state["pending"]:
            return
        self.state["pending"][key] = dict(event, next_part=0, attempts=0,
                                          next_retry=0, message_ids=[])
        self.dirty = True
        LOG.info("Queued completion thread=%s turn=%s", event.get("thread_id"), event.get("turn_id"))

    def observe_file(self, path):
        file_key = str(path)
        stat = path.stat()
        tracked = self.state["files"].get(file_key)
        if tracked is not None and "originator" not in tracked:
            # Migrate v1.1.2's cached creation-source filter without rewinding offsets.
            meta = self.metadata(path)
            if meta:
                tracked.update(meta)
                self.dirty = True
        if tracked and tracked.get("mtime") == stat.st_mtime_ns and tracked.get("size") == stat.st_size:
            return
        if tracked is None:
            meta = self.metadata(path)
            if not meta:
                return
            offset = self.seed_offsets.get(file_key, {}).get("offset")
            if offset is None:
                # Filesystem mtime can lag the clock or be preserved on restore.
                # Filter by completion timestamps below, never skip new events
                # based only on a newly discovered file's mtime.
                offset = 0
            tracked = dict(meta, offset=offset)
            self.state["files"][file_key] = tracked
        if stat.st_size < tracked["offset"]:
            tracked["offset"] = 0
        if not tracked["ignored"]:
            with path.open("rb") as stream:
                stream.seek(tracked["offset"])
                while True:
                    line = stream.readline()
                    if not line or not line.endswith(b"\n"):
                        break
                    tracked["offset"] = stream.tell()
                    if b'"task_complete"' not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        LOG.warning("Invalid completion record in %s", path.name)
                        continue
                    payload = record.get("payload", {})
                    if record.get("type") != "event_msg" or payload.get("type") != "task_complete":
                        continue
                    if timestamp(record.get("timestamp", "")) < timestamp(self.state["armed_at"]):
                        continue
                    thread_id = tracked["thread_id"]
                    turn_id = payload.get("turn_id") or record.get("timestamp", "")
                    self.enqueue({"key": thread_id + ":" + turn_id,
                                  "thread_id": thread_id, "turn_id": turn_id,
                                  "title": self.titles.get(thread_id, "Codex 对话 " + thread_id[:8]),
                                  "cwd": tracked["cwd"],
                                  "result": payload.get("last_agent_message", ""),
                                  "originator": tracked.get("originator", ""), "observed_at": time.time()})
        else:
            tracked["offset"] = stat.st_size
        tracked["mtime"] = stat.st_mtime_ns
        tracked["size"] = stat.st_size
        self.dirty = True

    def scan(self):
        self.update_titles()
        directory = Path(self.settings["codex_home"]) / "sessions"
        for path in directory.rglob("*.jsonl"):
            try:
                self.observe_file(path)
            except OSError as error:
                LOG.warning("Could not read %s: %s", path.name, error)
        inbox = self.root / "inbox"
        for path in sorted(inbox.glob("*.json")):
            event = load_json(path, {})
            if event.get("key"):
                self.enqueue(event)
                self.save()
                path.unlink(missing_ok=True)
        self.save()

    def deliver(self):
        for key, event in list(self.state["pending"].items()):
            # Old queues must migrate even if the oversized legacy part exhausted retries.
            if event.get("transport_version") == 1 and (event.get("blocked") or time.time() < event.get("next_retry", 0)):
                continue
            try:
                if event["next_part"] == 0 and not event.get("message_ids"):
                    decision = self.bridge.decision(event)
                    if decision == "wait":
                        continue
                    if decision in ("bridge-delivered", "legacy-filter"):
                        self.state["sent"][key] = {"sent_at": time.time(), "title": event["title"],
                                                   "parts": 0, "message_ids": [], "delivery": decision}
                        del self.state["pending"][key]
                        self.dirty = True
                        self.save()
                        cleanup_media(event, self.root)
                        LOG.info("Completion handled by %s thread=%s turn=%s", decision, event.get("thread_id"), event.get("turn_id"))
                        continue
                if "rendered_parts" not in event:
                    if event["next_part"]:
                        # Finish any already-started legacy delivery without changing indexes.
                        event["rendered_parts"] = [{"kind": "text", "text": text}
                                                   for text in legacy_message_parts(event)]
                    else:
                        event["rendered_parts"] = prepare_parts(
                            event, self.root, include_thread_id=self.settings.get("include_thread_id", False))
                    self.dirty = True
                    self.save()
                force_retry = event.get("next_retry", 0) == 0
                prepare_transport(event, self.root)
                progress(event)
                self.dirty = True
                self.save()
                parts = event["rendered_parts"]
                if event.get("attachment_issues"):
                    LOG.warning("Attachments omitted thread=%s reasons=%s", event.get("thread_id"),
                                [issue["reason"] for issue in event["attachment_issues"]])
                for part in parts:
                    delivery_key = part["delivery_key"]
                    if delivery_key in event["part_receipts"]:
                        continue
                    failure = event["part_failures"].get(delivery_key, {})
                    if event.get("gate_blocked"):
                        break
                    if failure.get("blocked") or (not force_retry and time.time() < (failure.get("next_retry") or 0)):
                        continue
                    if self.should_stop():
                        self.save()
                        return
                    try:
                        message_id = self.sender(self.settings, part, delivery_key)
                        if not message_id:
                            raise DeliveryError("Missing message_id")
                        event["part_receipts"][delivery_key] = message_id
                        event["part_failures"].pop(delivery_key, None)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                        attempts = (failure.get("attempts") or 0) + 1
                        gate = bool(getattr(error, "blocked", False))
                        event["part_failures"][delivery_key] = {
                            "attempts": attempts, "next_retry": time.time() + min(300, 5 * 2 ** min(attempts, 6)),
                            "last_error": str(error)[:500],
                            "blocked": gate or attempts >= self.settings.get("max_attempts", 8)}
                        event["last_error"] = str(error)[:500]
                        if gate:
                            event["gate_blocked"] = True
                        LOG.error("Part deferred thread=%s key=%s: %s", event.get("thread_id"), delivery_key, error)
                    progress(event)
                    self.dirty = True
                    self.save()
                if event["next_part"] != len(parts):
                    continue
                self.state["sent"][key] = {"sent_at": time.time(), "title": event["title"],
                                           "parts": len(parts), "message_ids": event["message_ids"],
                                           "formats": [part["kind"] for part in parts],
                                           "attachments_discovered": event.get("attachments_discovered", 0),
                                           "attachment_issues": event.get("attachment_issues", []),
                                           "multipart_files": event.get("multipart_files", []),
                                           "delivery_parts": [{"kind": p["kind"], "name": Path(p.get("source", "")).name,
                                                               "message_id": event["part_receipts"][p["delivery_key"]]}
                                                              for p in parts]}
                del self.state["pending"][key]
                self.dirty = True
                self.save()
                cleanup_media(event, self.root)
                test_input = Path(event.get("test_input_dir", "/nonexistent"))
                if test_input.parent == self.root / "test-inputs" and test_input.is_dir():
                    import shutil
                    shutil.rmtree(test_input)
                LOG.info("Delivered completion thread=%s parts=%s", event.get("thread_id"), len(parts))
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                event["attempts"] += 1
                event["next_retry"] = time.time() + min(300, 5 * 2 ** min(event["attempts"], 6))
                event["last_error"] = str(error)[:500]
                event["blocked"] = (getattr(error, "blocked", False)
                                    or event["attempts"] >= self.settings.get("max_attempts", 8))
                LOG.error("Delivery deferred thread=%s: %s", event.get("thread_id"), error)
            self.dirty = True
            self.save()


def run_watch(settings):
    # The manager removes the stop marker before starting; never remove it here.
    with FileLock(ROOT / "watch.lock"):
        handler = logging.handlers.RotatingFileHandler(
            ROOT / "notify.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOG.setLevel(logging.INFO)
        LOG.addHandler(handler)
        running = [True]
        def stop(_signum, _frame):
            running[0] = False
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        watcher = Watcher(ROOT, settings)
        watcher.should_stop = lambda: not running[0] or (ROOT / "stop.request").exists()
        LOG.info("Watcher started; model requests are never used")
        try:
            while not watcher.should_stop():
                try:
                    watcher.scan()
                    watcher.deliver()
                except Exception:
                    LOG.exception("Watcher iteration failed")
                deadline = time.monotonic() + settings.get("poll_seconds", 3)
                while not watcher.should_stop() and time.monotonic() < deadline:
                    time.sleep(0.2)
            watcher.save()
            LOG.info("Watcher stopped")
        finally:
            LOG.removeHandler(handler)
            handler.close()


def main():
    global ROOT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["watch"])
    parser.add_argument("--runtime-dir", type=Path, default=ROOT)
    args = parser.parse_args()
    ROOT = args.runtime_dir.expanduser().resolve()
    settings = load_json(ROOT / "settings.json", {})
    if not settings.get("recipient_id") or not settings.get("lark_cli"):
        parser.error("Run manage.py setup or install first")
    run_watch(settings)


if __name__ == "__main__":
    main()
