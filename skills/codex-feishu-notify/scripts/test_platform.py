"""Exercise native locking and Unicode persistence without touching services."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).parent))
from platform_support import FileLock, hidden_process, lock_held
from notify import load_json, write_json


class PlatformTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="notify lock 中文 ")
        self.root = Path(self.temp.name)
        self.scripts = str(Path(__file__).parent)

    def tearDown(self):
        self.temp.cleanup()

    def probe_lock(self):
        code = """\
import sys
sys.path.insert(0, sys.argv[1])
from platform_support import FileLock
try:
    with FileLock(sys.argv[2]):
        print("acquired")
except BlockingIOError:
    print("blocked")
    sys.exit(23)
"""
        return subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", code,
                               self.scripts, str(self.root / "watch.lock")],
                              capture_output=True, encoding="utf-8", timeout=10,
                              **hidden_process())

    def test_lock_excludes_other_process_and_releases_for_restart(self):
        self.assertFalse(lock_held(self.root))
        with FileLock(self.root / "watch.lock"):
            self.assertTrue(lock_held(self.root))
            blocked = self.probe_lock()
            self.assertEqual(blocked.returncode, 23, blocked.stderr)
            self.assertEqual(blocked.stdout.strip(), "blocked")
        self.assertFalse(lock_held(self.root))
        restarted = self.probe_lock()
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        self.assertEqual(restarted.stdout.strip(), "acquired")
        self.assertFalse(lock_held(self.root))

    def test_process_exit_releases_lock_without_explicit_cleanup(self):
        code = """\
import os, sys
sys.path.insert(0, sys.argv[1])
from platform_support import FileLock
lock = FileLock(sys.argv[2]).acquire()
os._exit(7)
"""
        child = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", code,
                                self.scripts, str(self.root / "watch.lock")],
                               capture_output=True, timeout=10, **hidden_process())
        self.assertEqual(child.returncode, 7, child.stderr)
        self.assertFalse(lock_held(self.root))
        self.assertEqual(self.probe_lock().returncode, 0)

    def test_json_persists_utf8_chinese_emoji_and_replaces_atomically(self):
        path = self.root / "中文 状态.json"
        value = {"结果": "中文🙂", "files": ["路径/附件📄.csv"], "pending": {}}
        write_json(path, value)
        self.assertEqual(json.loads(path.read_bytes().decode("utf-8")), value)
        self.assertEqual(load_json(path, {}), value)
        replacement = dict(value, pending={"轮次": "重试✅"})
        write_json(path, replacement)
        self.assertEqual(load_json(path, {}), replacement)
        self.assertFalse(path.with_name(path.name + ".tmp").exists())

    def test_missing_and_invalid_json_return_default(self):
        path = self.root / "missing.json"
        self.assertEqual(load_json(path, {"missing": True}), {"missing": True})
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(load_json(path, {"invalid": True}), {"invalid": True})


if __name__ == "__main__":
    unittest.main()
