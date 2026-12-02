import argparse
import datetime as dt
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import struct
import zlib
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import manage
import notify


class VisibleImageTest(unittest.TestCase):
    def test_test_card_is_valid_visible_rgb_png(self):
        data = manage.test_image_png()
        self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
        position, compressed, header = 8, b'', None
        while position < len(data):
            size = struct.unpack('>I', data[position:position + 4])[0]
            kind = data[position + 4:position + 8]
            payload = data[position + 8:position + 8 + size]
            crc = struct.unpack('>I', data[position + 8 + size:position + 12 + size])[0]
            self.assertEqual(crc, zlib.crc32(kind + payload) & 0xffffffff)
            if kind == b'IHDR':
                header = struct.unpack('>IIBBBBB', payload)
            if kind == b'IDAT':
                compressed += payload
            position += size + 12
        width, height, depth, color, _, _, _ = header
        self.assertGreaterEqual(width, 600)
        self.assertGreaterEqual(height, 300)
        self.assertEqual((depth, color), (8, 2))
        raw = zlib.decompress(compressed)
        self.assertEqual(len(raw), height * (width * 3 + 1))
        colors = set()
        for row in range(height):
            line = raw[row * (width * 3 + 1) + 1:(row + 1) * (width * 3 + 1)]
            colors.update(line[i:i + 3] for i in range(0, len(line), 3))
        self.assertGreaterEqual(len(colors), 6, 'Test card must not look blank')


class MacOSLaunchIdentityTest(unittest.TestCase):
    def test_framework_python_service_uses_the_authorized_bundle_executable(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            framework = base / "Python.framework/Versions/3.9"
            launcher = framework / "bin/python3.9"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"launcher")
            app = framework / "Resources/Python.app"
            executable = app / "Contents/MacOS/Python"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"bundle executable")
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable":"Python"}))
            with mock.patch.object(manage.sys, "platform", "darwin"), mock.patch.object(manage.sys, "executable", str(launcher)):
                spec = plistlib.loads(manage.service_spec(base / "runtime"))
            self.assertEqual(spec["ProgramArguments"][0], str(executable))
            self.assertIn(str(base / "runtime/notify.py"), spec["ProgramArguments"])
            self.assertEqual(spec["EnvironmentVariables"]["HOME"], str(Path.home()))
            with mock.patch.object(manage.sys, "platform", "linux"), mock.patch.object(manage.sys, "executable", str(launcher)):
                self.assertEqual(manage.service_python(), str(launcher))


class InstallationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="feishu test ")
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / "notification data"
        self.codex = self.base / "codex home"
        (self.codex / "sessions").mkdir(parents=True)
        # Installation only checks an executable path; all send calls below are
        # mocked inside the child, so no shell fixture or real CLI is needed.
        self.cli = Path(sys.executable).resolve()
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.base), "USERPROFILE": str(self.base)})
        self.env.start()
        self.windows = mock.patch.object(manage, "windows_service", return_value={})
        self.windows_mock = self.windows.start()
        self.args = argparse.Namespace(lark_cli=str(self.cli), recipient_id="ou_fixture",
                                       profile=None, proxy=None, no_start=True)

    def tearDown(self):
        self.windows.stop()
        self.env.stop()
        self.temporary.cleanup()

    def install(self):
        return manage.install(self.root, self.codex, self.args)

    def record(self, kind, payload, when=None):
        return json.dumps({"timestamp": when or dt.datetime.now(dt.timezone.utc).isoformat(),
                           "type": kind, "payload": payload}) + "\n"

    def test_isolated_install_has_no_service_side_effect_and_copies_only_code(self):
        with mock.patch.object(manage, "start") as start, mock.patch.object(manage, "stop") as stop:
            outcome = self.install()
        start.assert_not_called()
        stop.assert_not_called()
        self.assertFalse(outcome["started"])
        skill = Path(outcome["skill"])
        self.assertTrue((skill / "SKILL.md").is_file())
        self.assertFalse((skill / "settings.json").exists())
        self.assertTrue((self.root / "notify.py").is_file())
        self.assertTrue((self.root / "platform_support.py").is_file())
        if os.name != "nt":
            self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
            self.assertEqual((self.root / "settings.json").stat().st_mode & 0o777, 0o600)
        else:
            self.windows_mock.assert_called_once_with(self.root, "secure")

    def test_install_preserves_state_settings_and_seed_on_upgrade(self):
        self.install()
        settings = notify.load_json(self.root / "settings.json", {})
        settings["custom_setting"] = True
        notify.write_json(self.root / "settings.json", settings)
        state = {"armed_at": "2026-01-01T00:00:00Z", "files": {}, "pending": {},
                 "sent": {"already-sent": {"title": "previous"}}}
        notify.write_json(self.root / "state.json", state)
        before = (self.root / "seed.json").read_bytes()
        self.install()
        self.assertEqual(notify.load_json(self.root / "state.json", {}), state)
        self.assertEqual((self.root / "seed.json").read_bytes(), before)
        self.assertTrue(notify.load_json(self.root / "settings.json", {})["custom_setting"])

    def test_setup_baseline_ignores_old_result_but_captures_running_thread(self):
        path = self.codex / "sessions" / "existing.jsonl"
        yesterday = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat()
        path.write_text(self.record("session_meta", {"id": "existing", "cwd": str(self.base)}) +
                        self.record("event_msg", {"type": "task_complete", "turn_id": "old",
                                                 "last_agent_message": "old"}, yesterday))
        self.install()
        settings = notify.load_json(self.root / "settings.json", {})
        sent = []
        watcher = notify.Watcher(self.root, settings, lambda *args: sent.append(args) or "om_test")
        watcher.scan()
        watcher.deliver()
        self.assertFalse(sent)
        with path.open("a") as stream:
            stream.write(self.record("event_msg", {"type": "task_complete", "turn_id": "new",
                                                   "last_agent_message": "new result"}))
        watcher.scan()
        watcher.deliver()
        self.assertEqual(len(sent), 1)

    def test_switching_recipient_with_pending_results_is_rejected(self):
        self.install()
        notify.write_json(self.root / "state.json", {"pending": {"old": {"result": "private result"}}})
        self.args.recipient_id = "ou_other"
        with self.assertRaisesRegex(RuntimeError, "旧配置"):
            self.install()
        self.assertEqual(notify.load_json(self.root / "settings.json", {})["recipient_id"], "ou_fixture")

    def test_foreign_skill_directory_is_not_overwritten(self):
        target = self.codex / "skills" / manage.NAME
        target.mkdir(parents=True)
        (target / "unrelated.txt").write_text("preserve")
        with self.assertRaisesRegex(RuntimeError, "归属"):
            self.install()
        self.assertEqual((target / "unrelated.txt").read_text(), "preserve")

    def test_completion_queued_during_stop_cannot_reach_changed_recipient(self):
        self.install()
        self.args.recipient_id = "ou_other"
        self.args.no_start = False
        def completion_while_stopping(root):
            notify.write_json(root / "state.json", {"pending": {"old": {"result": "private"}}})
        with mock.patch.object(manage, "lock_held", return_value=True), \
             mock.patch.object(manage, "stop", side_effect=completion_while_stopping), \
             mock.patch.object(manage, "start") as start:
            with self.assertRaisesRegex(RuntimeError, "停止过程中"):
                self.install()
            start.assert_called_once_with(self.root)
        self.assertEqual(notify.load_json(self.root / "settings.json", {})["recipient_id"], "ou_fixture")

    def test_switching_codex_home_does_not_replay_new_directory_history(self):
        self.install()
        state = {"armed_at": "2026-01-01T00:00:00Z", "files": {}, "pending": {}, "sent": {"past": {}}}
        notify.write_json(self.root / "state.json", state)
        another = self.base / "another codex"
        (another / "sessions").mkdir(parents=True)
        path = another / "sessions" / "thread.jsonl"
        path.write_text(self.record("session_meta", {"id": "other"}) + self.record("event_msg",
            {"type": "task_complete", "turn_id": "before-switch", "last_agent_message": "history"}))
        manage.install(self.root, another, self.args)
        calls = []
        watcher = notify.Watcher(self.root, notify.load_json(self.root / "settings.json", {}),
                                 lambda *args: calls.append(args) or "om_test")
        watcher.scan()
        watcher.deliver()
        self.assertEqual(calls, [])
        self.assertIn("past", watcher.state["sent"])
        with path.open("a") as stream:
            stream.write(self.record("event_msg", {"type": "task_complete", "turn_id": "after-switch",
                                                   "last_agent_message": "new result"}))
        watcher.scan()
        watcher.deliver()
        self.assertEqual(len(calls), 1)

    def test_service_owner_rejects_wrong_runtime_before_calling_system(self):
        path = self.base / "agent.plist"
        path.write_bytes(plistlib.dumps({"ProgramArguments": ["python3", "/other/notify.py", "watch"]}))
        with mock.patch.object(manage.sys, "platform", "darwin"), \
             mock.patch.object(manage, "service_path", return_value=path), \
             mock.patch.object(manage.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "其他运行目录"):
                manage.stop(self.root)
            run.assert_not_called()

    def test_launchd_arguments_preserve_spaces_and_runtime_path(self):
        with mock.patch.object(manage.sys, "platform", "darwin"):
            spec = plistlib.loads(manage.service_spec(self.root))
        self.assertEqual(spec["ProgramArguments"][-2:], ["--runtime-dir", str(self.root)])
        self.assertEqual(spec["Umask"], 0o077)
        self.assertIn("HOME", spec["EnvironmentVariables"])

    def test_systemd_escapes_paths_and_does_not_use_shell(self):
        with mock.patch.object(manage.sys, "platform", "linux"):
            text = manage.service_spec(self.base / "name % $value").decode()
        self.assertIn("name %% $$value", text)
        self.assertIn("TimeoutStopSec=110", text)
        self.assertNotIn("sh -c", text)

    def test_end_to_end_watcher_subprocess_sends_fixture_and_stops_cleanly(self):
        self.install()
        queued = manage.enqueue_test(self.root, with_media=True)
        inbox = next((self.root / "inbox").glob("*.json"))
        event = notify.load_json(inbox, {})
        event["result"] += "\n中文与 emoji：🙂"
        notify.write_json(inbox, event)
        wrapper = self.base / "watcher fixture.py"
        wrapper.write_text(textwrap.dedent('''\
            import json
            from pathlib import Path
            import sys
            from types import SimpleNamespace
            sys.path.insert(0, sys.argv[1])
            import notify
            root = Path(sys.argv[1])
            def fake_cli(command, **kwargs):
                assert kwargs.get("encoding") == "utf-8", kwargs
                with (root / "captured.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"command": command, "input": kwargs.get("input")}, ensure_ascii=False) + "\\n")
                return SimpleNamespace(returncode=0, stdout='{"ok":true,"data":{"message_id":"om_fixture"}}', stderr="")
            notify.subprocess.run = fake_cli
            notify.ROOT = root
            settings = notify.load_json(root / "settings.json", {})
            settings["poll_seconds"] = 0.05
            notify.run_watch(settings)
            '''), encoding="utf-8")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        process = subprocess.Popen([sys.executable, "-X", "utf8", "-B", str(wrapper), str(self.root)],
                                   env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 12
            state = {}
            while time.monotonic() < deadline:
                state = notify.load_json(self.root / "state.json", {})
                if state.get("sent"):
                    break
                if process.poll() is not None:
                    self.fail(process.communicate()[1].decode())
                time.sleep(0.1)
            self.assertTrue(state.get("sent"))
            delivery = next(iter(state["sent"].values()))
            self.assertEqual(delivery["formats"], ["post", "image", "file"])
            self.assertEqual(len(delivery["message_ids"]), 3)
            self.assertIn(queued["key"], state["sent"])
            captured = (self.root / "captured.jsonl").read_text(encoding="utf-8")
            self.assertIn("中文与 emoji：🙂", captured)
            self.assertEqual(len(captured.splitlines()), 3)
            (self.root / "stop.request").touch()
            stdout, stderr = process.communicate(timeout=8)
            self.assertEqual(process.returncode, 0, stderr.decode())
            self.assertFalse(manage.lock_held(self.root))
            self.assertEqual(list((self.root / "test-inputs").rglob("test.png")), [])
            self.assertEqual(list((self.root / "media").rglob("test.csv")), [])
        finally:
            if process.poll() is None:
                (self.root / "stop.request").touch()
                try:
                    process.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    # Bounded cleanup only when the graceful-stop assertion has
                    # failed; never leave a test process running after failure.
                    process.kill()
                    process.communicate()


class DeliveryBoundariesTest(unittest.TestCase):
    def test_high_risk_cli_gate_immediately_blocks_without_yes_flag(self):
        response = mock.Mock(returncode=10, stdout='{"ok":false,"error":{"message":"approval required"}}', stderr="")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            watcher = notify.Watcher(root, {"lark_cli": "/fixture/lark-cli", "recipient_id": "ou_fixture"})
            watcher.enqueue({"key": "turn", "title": "test", "result": "result"})
            with mock.patch.object(notify.subprocess, "run", return_value=response) as run:
                watcher.deliver()
                watcher.deliver()
                self.assertEqual(run.call_count, 1)
                self.assertNotIn("--yes", run.call_args.args[0])
            self.assertTrue(watcher.state["pending"]["turn"]["blocked"])

    def test_retry_budget_blocks_queue_and_keeps_original_result(self):
        with tempfile.TemporaryDirectory() as temp:
            watcher = notify.Watcher(Path(temp), {"max_attempts": 2},
                lambda *a: (_ for _ in ()).throw(RuntimeError("offline")))
            watcher.enqueue({"key": "turn", "title": "test", "result": "retain me"})
            for _ in range(3):
                watcher.state["pending"]["turn"]["next_retry"] = 0
                watcher.deliver()
            event = watcher.state["pending"]["turn"]
            self.assertEqual(event["attempts"], 2)
            self.assertTrue(event["blocked"])
            self.assertEqual(event["result"], "retain me")

    def test_graceful_stop_checkpoint_retains_unsent_part(self):
        with tempfile.TemporaryDirectory() as temp:
            calls = []
            watcher = notify.Watcher(Path(temp), {}, lambda *a: calls.append(a) or "om_first")
            watcher.should_stop = lambda: len(calls) >= 1
            watcher.enqueue({"key": "turn", "title": "test", "result": "long result " * 800})
            watcher.deliver()
            self.assertEqual(len(calls), 1)
            persisted = notify.load_json(Path(temp) / "state.json", {})
            self.assertEqual(persisted["pending"]["turn"]["next_part"], 1)

    def test_group_and_profile_flags_are_explicit(self):
        response = mock.Mock(returncode=0, stdout='{"ok":true,"data":{"message_id":"om_test"}}', stderr="")
        with mock.patch.object(notify.subprocess, "run", return_value=response) as run:
            notify.send_message({"lark_cli": "/fixture/lark-cli", "recipient_type": "chat",
                "recipient_id": "oc_fixture", "profile": "my-app"}, {"kind": "text", "text": "test"}, "id")
            argv = run.call_args.args[0]
        self.assertEqual(argv[:3], ["/fixture/lark-cli", "--profile", "my-app"])
        self.assertIn("--chat-id", argv)
        self.assertNotIn("--user-id", argv)


if __name__ == "__main__":
    unittest.main()
