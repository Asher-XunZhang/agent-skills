#!/usr/bin/env python3
"""Install and manage local Codex-to-Feishu completion notifications (Python 3.9+)."""

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time
import uuid
import hashlib
import io
import platform
import urllib.request
import zipfile
import struct
import zlib

from notify import load_json, write_json
from platform_support import hidden_process, lock_held, runtime_default

from bridge_delivery import BridgeDelivery

NAME = "codex-feishu-notify"
LABEL = "com.codex.feishu-task-notify"
SOURCE = Path(__file__).resolve().parent.parent
CLI_VERSION = "1.0.100"


def download_windows_cli(root, proxy=""):
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64"):
        arch, expected = "amd64", "93118ca1992b4e5f1a40c14301f6fbde703d5e9160a9113099e409b4bd1c1d8d"
    elif machine in ("arm64", "aarch64"):
        arch, expected = "arm64", "69bdaad4925567165086109b2ee02352dc81dc6b90e994095b14638e5cb8709e"
    else:
        raise RuntimeError("Windows CLI 支持 x64/ARM64，当前架构：" + machine)
    url = "https://github.com/larksuite/cli/releases/download/v{0}/lark-cli-{0}-windows-{1}.zip".format(CLI_VERSION, arch)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy, "http": proxy})) if proxy else urllib.request.build_opener()
    with opener.open(url, timeout=60) as response:
        data = response.read(50_000_001)
    if len(data) > 50_000_000 or hashlib.sha256(data).hexdigest() != expected:
        raise RuntimeError("Windows CLI 下载包 SHA-256 校验失败，未安装。")
    directory = root / "tools"
    directory.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = [n for n in archive.namelist() if n.rsplit("/", 1)[-1] == "lark-cli.exe"]
        if len(names) != 1:
            raise RuntimeError("CLI 压缩包内容不符合预期。")
        target = directory / "lark-cli.exe"
        temporary = directory / "lark-cli.download"
        temporary.write_bytes(archive.read(names[0]))
        os.replace(temporary, target)
    return str(target.resolve())


def windows_service(root, operation):
    executable = Path(sys.executable).resolve().with_name("pythonw.exe")
    if operation == "start" and not executable.is_file():
        raise RuntimeError("未找到 pythonw.exe；请安装 python.org 的 Windows Python。")
    arguments = subprocess.list2cmdline(["-E", "-s", "-X", "utf8", "-B", str(root / "notify.py"),
                                        "watch", "--runtime-dir", str(root)])
    powershell = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe")
    result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(SOURCE / "scripts/windows_service.ps1"), "-Operation", operation,
        "-RuntimeDir", str(root), "-PythonExecutable", str(executable), "-PythonArguments", arguments],
        capture_output=True, encoding="utf-8", errors="replace", timeout=45, **hidden_process())
    if result.returncode:
        raise RuntimeError("Windows 后台管理失败：" + (result.stderr or result.stdout).strip())
    return json.loads(result.stdout)


def environment(proxy=""):
    env = os.environ.copy()
    if proxy:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = proxy
        env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    return env


def cli_command(cli, profile=""):
    return [cli] + (["--profile", profile] if profile else [])


def resolve_cli(explicit=None, root=None):
    binary = "lark-cli.exe" if os.name == "nt" else "lark-cli"
    candidates = [explicit] if explicit else [shutil.which("lark-cli"),
        str((root or runtime_default()) / "tools" / binary),
        str(Path.home() / ".local/bin" / binary),
        str((root or runtime_default()) / "tools/node_modules/@larksuite/cli/bin" / binary)]
    for value in candidates:
        if not value:
            continue
        path = Path(value).expanduser().resolve()
        if path.name == "run.js":
            # Prefer the native binary: background services need no Node/PATH shim.
            path = path.parent.parent / "bin" / binary
        if os.name == "nt" and path.suffix.lower() != ".exe":
            continue
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def ensure_cli(root, explicit=None, install=False, proxy=""):
    cli = resolve_cli(explicit, root)
    if cli:
        return cli
    if explicit:
        raise RuntimeError("指定的 lark-cli 不可执行：" + explicit)
    if not install:
        raise RuntimeError("未找到 lark-cli；先运行 bootstrap --install-cli，或指定 --lark-cli。")
    if os.name == "nt":
        return download_windows_cli(root, proxy)
    npm = shutil.which("npm")
    if not npm:
        raise RuntimeError("请先安装 Node.js LTS（含 npm）：https://nodejs.org/ ，然后重试。")
    tools = root / "tools"
    tools.mkdir(parents=True, mode=0o700, exist_ok=True)
    subprocess.run([npm, "install", "--prefix", str(tools), "--no-audit", "--no-fund",
                    "--allow-scripts=@larksuite/cli", "@larksuite/cli@" + CLI_VERSION],
                   env=environment(proxy), check=True)
    cli = resolve_cli(root=root)
    if not cli:
        raise RuntimeError("npm 安装完成，但未找到原生 lark-cli；请检查下载或代理。")
    return cli


def auth_info(cli, profile="", proxy=""):
    try:
        p = subprocess.run(cli_command(cli, profile) + ["auth", "status", "--json"],
                           capture_output=True, text=True, encoding="utf-8", timeout=30, env=environment(proxy), **hidden_process())
        data = json.loads(p.stdout)
        return data if p.returncode == 0 and isinstance(data, dict) else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def install_skill(codex_home):
    target = codex_home / "skills" / NAME
    if target.resolve() == SOURCE:
        return target
    if target.exists():
        if target.is_symlink() or load_json(target / "package.json", {}).get("name") != NAME:
            raise RuntimeError("目标 Skill 目录已存在且无法确认归属；请先检查：" + str(target))
    shutil.copytree(SOURCE, target, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    return target


def service_path():
    if sys.platform == "darwin":
        return Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    if sys.platform.startswith("linux"):
        return Path.home() / ".config/systemd/user" / (NAME + ".service")
    raise RuntimeError("当前平台没有文件型服务定义；Windows 使用任务计划程序管理分支。")


def service_python():
    interpreter = Path(sys.executable).resolve()
    if sys.platform == "darwin":
        # launchd must start the bundle executable whose FDA grant the user
        # enabled. The unbundled Framework/bin launcher gets a path-based TCC
        # identity even though it re-execs the same Python.app binary.
        for parent in interpreter.parents:
            if parent.suffix.lower() == ".app":
                return str(interpreter)
        app = interpreter.parent.parent / "Resources" / "Python.app"
        try:
            info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
            binary = app / "Contents/MacOS" / info["CFBundleExecutable"]
            if binary.is_file():
                return str(binary)
        except (OSError, ValueError, KeyError):
            pass
    return str(interpreter)


def service_spec(root):
    args = [service_python(), "-E", "-s", "-X", "utf8", "-B", str(root / "notify.py"),
            "watch", "--runtime-dir", str(root)]
    if sys.platform == "darwin":
        return plistlib.dumps({"Label": LABEL, "ProgramArguments": args, "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 10, "ProcessType": "Background",
            "Umask": 0o077, "ExitTimeOut": 810,
            "EnvironmentVariables": {"HOME": str(Path.home()),
                "PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:" + str(Path.home() / ".local/bin")},
            "StandardOutPath": str(root / "launchd.stdout.log"),
            "StandardErrorPath": str(root / "launchd.stderr.log")})
    def quoted(value):
        # systemd expands % specifiers and $ environment references, even in quotes.
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'
    return ("[Unit]\nDescription=Codex result notifications to Feishu\nAfter=network-online.target\n\n"
            "[Service]\nType=simple\nExecStart=" + " ".join(quoted(v) for v in args) +
            "\nRestart=on-failure\nRestartSec=10\nTimeoutStopSec=810\nUMask=0077\n"
            "Environment=" + quoted("HOME=" + str(Path.home())) + "\n\n[Install]\nWantedBy=default.target\n").encode()


def check_service_owner(root):
    if sys.platform == "win32":
        windows_service(root, "check")
        return
    path = service_path()
    if not path.exists():
        return
    if sys.platform == "darwin":
        spec = plistlib.loads(path.read_bytes())
        arguments = spec.get("ProgramArguments", [])
        owned = str(root / "notify.py") in arguments
    else:
        owned = str(root / "notify.py").replace("%", "%%").replace("$", "$$") in path.read_text()
    if not owned:
        raise RuntimeError("同名服务属于其他运行目录，未操作该服务：" + str(path))


def stop(root):
    if sys.platform == "win32":
        windows_service(root, "disable")
        if root.exists():
            (root / "stop.request").touch()
        deadline = time.monotonic() + 810
        while lock_held(root):
            if time.monotonic() > deadline:
                raise RuntimeError("通知进程尚未退出；已禁用自动启动并保留状态，请检查日志。")
            time.sleep(0.25)
        windows_service(root, "remove")
        return
    check_service_owner(root)
    path = service_path()
    if path.exists():
        if sys.platform == "darwin":
            subprocess.run(["launchctl", "bootout", "gui/" + str(os.getuid()), str(path)],
                           capture_output=True, timeout=820)
        else:
            subprocess.run(["systemctl", "--user", "disable", "--now", NAME + ".service"],
                           capture_output=True, timeout=820)
    deadline = time.monotonic() + 810
    while lock_held(root):
        if time.monotonic() > deadline:
            raise RuntimeError("通知进程尚未退出；未改写代码或状态，请检查进程与服务日志。")
        time.sleep(0.25)
    # Persist pause across login/reboot; start() regenerates the service definition.
    path.unlink(missing_ok=True)


def start(root):
    check_service_owner(root)
    (root / "stop.request").unlink(missing_ok=True)
    if sys.platform == "win32":
        windows_service(root, "start")
        for _ in range(60):
            if lock_held(root):
                return
            time.sleep(0.25)
        raise RuntimeError("任务已注册，但监听器未运行；请检查任务计划程序和 notify.log。")
    path = service_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(service_spec(root))
    path.chmod(0o600)
    if sys.platform == "darwin":
        domain = "gui/" + str(os.getuid())
        # unload first so a modified plist (notably EnvironmentVariables) is reloaded.
        subprocess.run(["launchctl", "bootout", domain, str(path)], capture_output=True, timeout=820)
        for attempt in range(3):
            p = subprocess.run(["launchctl", "bootstrap", domain, str(path)], capture_output=True, text=True)
            if p.returncode == 0:
                break
            time.sleep(0.5 * (attempt + 1))
        else:
            raise RuntimeError("launchctl bootstrap 失败：" + p.stderr.strip())
    else:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", NAME + ".service"], check=True)
    for _ in range(20):
        if lock_held(root):
            return
        time.sleep(0.25)
    raise RuntimeError("服务已提交，但尚未取得运行锁；请运行 doctor 并检查服务日志。")


def baseline(root, codex_home, reset=False):
    if not reset and ((root / "state.json").exists() or (root / "seed.json").exists()):
        return
    # Timestamp precedes enumeration: completions racing setup are not lost.
    armed = dt.datetime.now(dt.timezone.utc).isoformat()
    offsets = {}
    for path in (codex_home / "sessions").rglob("*.jsonl"):
        offsets[str(path)] = {"offset": 0}
    if reset:
        state = load_json(root / "state.json", {})
        if state:
            state.update(armed_at=armed, files={})
            write_json(root / "state.json", state)
    write_json(root / "seed.json", {"armed_at": armed, "active_offsets": offsets})


def install(root, codex_home, args):
    old = load_json(root / "settings.json", {})
    cli = ensure_cli(root, args.lark_cli or old.get("lark_cli"))
    recipient = args.recipient_id or old.get("recipient_id", "")
    if not re.fullmatch(r"(?:ou|oc)_[A-Za-z0-9]+", recipient):
        raise RuntimeError("需要当前应用下的接收人 open_id（ou_…）或群 chat_id（oc_…）。")
    if not (codex_home / "sessions").is_dir():
        raise RuntimeError("Codex sessions 目录不存在；先在 Codex 完成一次对话，或指定正确 --codex-home。")
    pending = load_json(root / "state.json", {}).get("pending", {})
    changed = (old.get("recipient_id") and old["recipient_id"] != recipient)
    changed = changed or (old.get("codex_home") and old["codex_home"] != str(codex_home))
    changed = changed or (args.profile is not None and args.profile != old.get("profile", ""))
    if pending and changed:
        raise RuntimeError("旧配置仍有待发送结果；先处理旧队列，避免把旧结果发给新接收人。")
    skill = install_skill(codex_home)
    was_running = lock_held(root)
    if not args.no_start:
        stop(root)
        # A completion may have been queued after the first check but before SIGTERM.
        pending = load_json(root / "state.json", {}).get("pending", {})
        if pending and changed:
            if was_running:
                start(root)
            raise RuntimeError("停止过程中产生了旧配置待发结果，已保留原接收人；先处理旧队列。")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    root.chmod(0o700)
    if sys.platform == "win32":
        windows_service(root, "secure")
    write_json(root / "runtime-owner.json", {"name": NAME, "runtime": str(root)})
    for name in ("notify.py", "format_result.py", "platform_support.py", "bridge_delivery.py",
                 "attachment_transport.py", "restore_attachments.py", "bundle_transport.py",
                 "lark_client.py", "drive_delivery.py"):
        shutil.copyfile(SOURCE / "scripts" / name, root / name)
        (root / name).chmod(0o600)
    settings = dict(old, codex_home=str(codex_home), lark_cli=cli, recipient_id=recipient,
                    recipient_type="chat" if recipient.startswith("oc_") else "user")
    settings.setdefault("excluded_originators", ["cc-connect-codex-agent"])
    settings.setdefault("poll_seconds", 3)
    settings.setdefault("max_attempts", 8)
    if args.profile is not None:
        settings["profile"] = args.profile
    if args.proxy is not None:
        settings["proxy"] = args.proxy
    if getattr(args, "drive_folder_token", None) is not None:
        settings["drive_folder_token"] = args.drive_folder_token
    if getattr(args, "drive_shared_folder", False):
        settings["drive_shared_folder"] = True
    write_json(root / "settings.json", settings)
    baseline(root, codex_home, reset=bool(old.get("codex_home") and old["codex_home"] != str(codex_home)))
    if not args.no_start:
        start(root)
    return {"skill": str(skill), "runtime": str(root), "started": not args.no_start}


def macos_file_access_target():
    if sys.platform != "darwin":
        return None
    try:
        spec = plistlib.loads(service_path().read_bytes())
        interpreter = Path(spec["ProgramArguments"][0]).resolve()
    except (OSError, ValueError, KeyError, IndexError):
        interpreter = Path(sys.executable).resolve()
    for parent in interpreter.parents:
        if parent.suffix.lower() == ".app":
            return str(parent)
    app = interpreter.parent.parent / "Resources" / "Python.app"
    return str(app if app.is_dir() else interpreter)


def doctor(root):
    settings = load_json(root / "settings.json", {})
    state = load_json(root / "state.json", {})
    cli = resolve_cli(settings.get("lark_cli"), root)
    auth = auth_info(cli, settings.get("profile", ""), settings.get("proxy", "")) if cli else {}
    pending = state.get("pending", {})
    return {"runtime": str(root), "platform": sys.platform, "python": sys.version.split()[0],
        "macos_file_access_target": macos_file_access_target(),
        "configured": bool(settings.get("recipient_id") and cli), "watcher_running": lock_held(root),
        "sessions_present": (Path(settings.get("codex_home", "")) / "sessions").is_dir(),
        "lark_cli": cli, "profile": settings.get("profile", ""), "app_configured": bool(auth.get("appId")),
        "bot_available": auth.get("identities", {}).get("bot", {}).get("available", False),
        "attachment_policy": "single-zip-or-drive", "drive_identity": "user",
        "drive_folder_configured": bool(settings.get("drive_folder_token")),
        "cloud_uploads_pending": sum(bool(e.get("cloud_uploads")) for e in pending.values()),
        "cloud_uploads_uncertain": sum(any(r.get("uncertain") or r.get("uploading") for r in e.get("cloud_uploads", {}).values()) for e in pending.values()),
        "pending": len(pending), "blocked": sum(bool(e.get("blocked")) for e in pending.values()),
        "recent_errors": [e["last_error"] for e in pending.values() if e.get("last_error")][-3:],
        "recent_attachment_issues": [dict(issue, observed_at=e.get("sent_at"), title=e.get("title")) for e in sorted(state.get("sent", {}).values(), key=lambda e: e.get("sent_at", 0))[-10:] for issue in e.get("attachment_issues", [])][-5:],
        "sent": len(state.get("sent", {})), "armed_at": state.get("armed_at"),
        "model_requests": 0, "log": str(root / "notify.log"),
        "per_turn_bridge_dedupe": BridgeDelivery(settings).enabled() if settings.get("codex_home") else False}


def test_image_png():
    """Generate a visible 720x360 RGB test card using only the standard library."""
    width, height = 720, 360
    pixels = bytearray(bytes((242, 246, 251)) * width * height)

    def rectangle(x, y, w, h, color):
        for row in range(max(0, y), min(height, y + h)):
            left, right = max(0, x), min(width, x + w)
            pixels[(row * width + left) * 3:(row * width + right) * 3] = bytes(color) * (right - left)

    glyphs = {
        'A': ['01110','10001','10001','11111','10001','10001','10001'],
        'C': ['01111','10000','10000','10000','10000','10000','01111'],
        'D': ['11110','10001','10001','10001','10001','10001','11110'],
        'E': ['11111','10000','10000','11110','10000','10000','11111'],
        'F': ['11111','10000','10000','11110','10000','10000','10000'],
        'G': ['01111','10000','10000','10111','10001','10001','01111'],
        'H': ['10001','10001','10001','11111','10001','10001','10001'],
        'I': ['11111','00100','00100','00100','00100','00100','11111'],
        'K': ['10001','10010','10100','11000','10100','10010','10001'],
        'M': ['10001','11011','10101','10101','10001','10001','10001'],
        'O': ['01110','10001','10001','10001','10001','10001','01110'],
        'S': ['01111','10000','10000','01110','00001','00001','11110'],
        'T': ['11111','00100','00100','00100','00100','00100','00100'],
        'U': ['10001','10001','10001','10001','10001','10001','01110'],
        'X': ['10001','10001','01010','00100','01010','10001','10001'],
    }

    def text(value, x, y, scale, color):
        for letter in value:
            for row, bits in enumerate(glyphs.get(letter, [])):
                for col, bit in enumerate(bits):
                    if bit == '1':
                        rectangle(x + col * scale, y + row * scale, scale, scale, color)
            x += 6 * scale

    rectangle(0, 0, width, 100, (40, 62, 133))
    text('CODEX FEISHU', 48, 28, 6, (255, 255, 255))
    text('IMAGE TEST OK', 48, 145, 7, (20, 80, 64))
    for i, color in enumerate([(49, 103, 223), (18, 157, 117), (242, 168, 49), (178, 84, 182)]):
        rectangle(48 + i * 158, 250, 140, 65, color)
    raw = b''.join(b'\x00' + pixels[row * width * 3:(row + 1) * width * 3] for row in range(height))

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def enqueue_test(root, with_media=False, cloud=False):
    if not load_json(root / "settings.json", {}).get("recipient_id"):
        raise RuntimeError("先完成 install，再发送测试。")
    token = uuid.uuid4().hex
    result = "**完成通知已接通**\n\n| 检查 | 结果 |\n| --- | --- |\n| 富文本 | 通过 |\n\n```text\n无需额外调用模型\n```"
    event = {"key": "setup-test:" + token, "title": "图文和附件测试", "test": True, "result": result}
    if with_media or cloud:
        directory = root / "test-inputs" / token
        directory.mkdir(parents=True, mode=0o700)
        image = directory / "test.png"
        image.write_bytes(test_image_png())
        report = directory / "test.csv"
        report.write_text("检查,结果\n附件,通过\n", encoding="utf-8")
        event["result"] += "\n\n![测试图片](<{}>)\n\n[测试附件](<{}>)".format(image, report)
        if cloud:
            large = directory / "synthetic-data.bin"
            with large.open("wb") as stream:
                for _ in range(32):
                    stream.write(os.urandom(1024 * 1024))
            large.chmod(0o600)
            event["result"] += "\n\n[合成大附件](<{}>)".format(large)
            event["title"] = "单一云盘结果包测试"
        event["test_input_dir"] = str(directory)
    inbox = root / "inbox"
    inbox.mkdir(mode=0o700, exist_ok=True)
    write_json(inbox / (token + ".json"), event)
    return {"queued": True, "key": event["key"], "expected_types": ["post", "cloud"] if cloud else (["post", "file"] if with_media else ["post"])}


def setup(root, codex_home, args):
    if not sys.stdin.isatty():
        raise RuntimeError("setup 是终端向导；Codex 请使用 bootstrap、install 等非交互命令，详见 SKILL.md。")
    cli = ensure_cli(root, args.lark_cli, install=True, proxy=args.proxy or "")
    old = load_json(root / "settings.json", {})
    profile = args.profile if args.profile is not None else old.get("profile", "")
    auth = auth_info(cli, profile, args.proxy or "")
    if not auth.get("appId"):
        print("将创建自己的飞书应用；按终端二维码或链接完成授权。")
        profile = NAME
        subprocess.run([cli, "config", "init", "--new", "--name", profile], check=True,
                       env=environment(args.proxy or ""))
        auth = auth_info(cli, profile, args.proxy or "")
    proposed = old.get("recipient_id") or auth.get("identities", {}).get("user", {}).get("openId", "")
    print("接收人使用当前应用下的 ou_…；也可填写已添加机器人的群 oc_…，获取方法见 references/setup.md。")
    recipient = input("接收人/群 ID" + (" [" + proposed + "]" if proposed else "") + "：").strip() or proposed
    install_args = argparse.Namespace(lark_cli=cli, recipient_id=recipient, profile=profile,
                                     proxy=args.proxy, no_start=False)
    outcome = install(root, codex_home, install_args)
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
    if input("向以上接收人发送一条图文和附件测试？[y/N] ").strip().lower() == "y":
        print(json.dumps(enqueue_test(root, True), ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=runtime_default())
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))))
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "bootstrap", "install"):
        command = sub.add_parser(name)
        command.add_argument("--lark-cli")
        command.add_argument("--proxy", help="可选 HTTP(S)/SOCKS 代理；传空字符串可清除")
        command.add_argument("--profile", help="使用指定 lark-cli profile；不修改全局默认身份")
        if name == "bootstrap":
            command.add_argument("--install-cli", action="store_true")
        if name == "install":
            command.add_argument("--recipient-id")
            command.add_argument("--drive-folder-token", help="超限 ZIP 上传目录；省略时本人私聊使用自己的云盘根目录")
            command.add_argument("--drive-shared-folder", action="store_true", help="确认指定目录已对通知接收人共享；不修改权限")
            command.add_argument("--no-start", action="store_true", help="只写入隔离目录，不操作任何系统服务")
    for name in ("doctor", "start", "stop", "retry"):
        sub.add_parser(name)
    test = sub.add_parser("test", help="向已配置接收人发送一次测试（不调用模型）")
    test.add_argument("--with-media", action="store_true")
    test.add_argument("--cloud", action="store_true", help="生成合成大附件，验证超限 ZIP 的云盘上传和单卡片通知")
    uninstall = sub.add_parser("uninstall")
    uninstall.add_argument("--purge-data", action="store_true", help="同时删除本通知运行数据；不删除飞书凭证或 Codex 会话")
    args = parser.parse_args()
    root, codex_home = args.runtime_dir.expanduser().resolve(), args.codex_home.expanduser().resolve()
    os.umask(0o077)
    if args.command == "bootstrap":
        result = {"lark_cli": ensure_cli(root, args.lark_cli, args.install_cli, args.proxy or "")}
    elif args.command == "setup":
        setup(root, codex_home, args)
        return
    elif args.command == "install":
        if args.no_start and lock_held(root):
            raise RuntimeError("--no-start 不允许覆盖正在运行的实例；请选择隔离 runtime 目录。")
        result = install(root, codex_home, args)
    elif args.command == "doctor":
        result = doctor(root)
    elif args.command == "test":
        result = enqueue_test(root, args.with_media, args.cloud)
    elif args.command == "start":
        if not (root / "settings.json").is_file():
            raise RuntimeError("先完成 install。")
        stop(root)
        start(root)
        result = {"started": True}
    elif args.command == "stop":
        stop(root)
        result = {"stopped": True}
    elif args.command == "retry":
        was_running = lock_held(root)
        stop(root)
        state = load_json(root / "state.json", {})
        for event in state.get("pending", {}).values():
            event.update(blocked=False, next_retry=0, attempts=0)
            event.pop("gate_blocked", None)
            event.pop("last_error", None)
            event["part_failures"] = {}
        write_json(root / "state.json", state)
        if was_running:
            start(root)
        result = {"rearmed": len(state.get("pending", {})), "started": was_running}
    else:
        stop(root)
        if sys.platform != "win32":
            service_path().unlink(missing_ok=True)
        if args.purge_data:
            owner = load_json(root / "runtime-owner.json", {})
            if owner != {"name": NAME, "runtime": str(root)} or root in (Path.home(), codex_home, SOURCE):
                raise RuntimeError("无法确认该目录是通知数据目录，拒绝删除：" + str(root))
            shutil.rmtree(root)
        result = {"uninstalled": True, "data_kept": not args.purge_data,
                  "skill_kept": True, "lark_credentials_kept": True}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("错误：" + str(error), file=sys.stderr)
        sys.exit(1)
