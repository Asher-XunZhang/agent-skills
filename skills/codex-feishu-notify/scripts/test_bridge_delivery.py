import datetime as dt
import json
from pathlib import Path
import tempfile
import time
import unittest

from bridge_delivery import BridgeDelivery, digest
from notify import Watcher, write_json


class BridgeDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="notify bridge 中文 ")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.home = self.base / "codex"
        self.root = self.base / "runtime"
        self.root.mkdir()
        self.sessions = self.home / "sessions"
        self.sessions.mkdir(parents=True)
        self.registry = self.home / "integrations" / "cc-connect"
        (self.registry / "turns").mkdir(parents=True)
        self.settings = {"codex_home": str(self.home), "excluded_originators": ["cc-connect-codex-agent"], "bridge_claim_grace_seconds": 0}
        self.sent = []
        self.watcher = Watcher(self.root, self.settings, lambda *args: self.sent.append(args) or "om_fixture")

    def enable(self):
        write_json(self.registry / "registry.json", {"schema": 1, "owner": "cc-connect", "per_turn": True})

    def completion(self, turn="turn", origin="Codex Desktop"):
        path = self.sessions / "thread.jsonl"
        if not path.exists():
            path.write_text(json.dumps({"type": "session_meta", "payload": {"id": "thread", "originator": origin, "source": "vscode"}}) + "\n", encoding="utf-8")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": "event_msg", "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
                                     "payload": {"type": "task_complete", "turn_id": turn, "last_agent_message": "测试结果"}}) + "\n")
        self.watcher.scan()
        return path

    def claim(self, turn, state, **extra):
        record = dict(schema=1, owner="cc-connect", thread_id="thread", turn_id=turn, state=state)
        record.update(extra)
        write_json(self.registry / "turns" / (digest("thread", turn) + ".json"), record)

    def test_desktop_created_session_bridge_turn_skips_but_next_desktop_turn_sends(self):
        self.enable()
        self.completion("bridge")
        self.claim("bridge", "delivered")
        self.watcher.deliver()
        self.assertEqual(self.sent, [])
        self.completion("desktop")
        self.watcher.deliver()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.watcher.state["pending"])

    def test_bridge_created_session_desktop_turn_is_not_filtered(self):
        self.enable()
        self.completion(origin="cc-connect-codex-agent")
        self.watcher.deliver()
        self.assertEqual(len(self.sent), 1)

    def test_pending_waits_then_ack_skips_and_survives_watcher_restart(self):
        self.enable()
        self.completion()
        self.claim("turn", "pending")
        self.watcher.deliver()
        self.assertFalse(self.sent)
        self.assertIn("thread:turn", self.watcher.state["pending"])
        self.watcher = Watcher(self.root, self.settings, lambda *args: self.sent.append(args) or "om_fixture")
        self.claim("turn", "delivered")
        self.watcher.deliver()
        self.assertFalse(self.sent)
        self.assertEqual(self.watcher.state["sent"]["thread:turn"]["delivery"], "bridge-delivered")

    def test_failed_bridge_delivery_falls_back_to_notification(self):
        self.enable()
        self.completion()
        self.claim("turn", "failed")
        self.watcher.deliver()
        self.assertEqual(len(self.sent), 1)

    def test_unacknowledged_claim_eventually_falls_back(self):
        self.enable()
        self.completion()
        self.claim("turn", "pending")
        self.watcher.state["pending"]["thread:turn"]["observed_at"] = time.time() - 181
        self.watcher.deliver()
        self.assertEqual(len(self.sent), 1)

    def test_completion_before_claim_waits_without_consuming_retry_budget(self):
        self.enable()
        self.watcher.bridge.grace = 5
        self.completion()
        self.watcher.deliver()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.watcher.state["pending"]["thread:turn"]["attempts"], 0)
        self.claim("turn", "delivered")
        self.watcher.deliver()
        self.assertEqual(self.sent, [])

    def test_same_turn_id_in_different_thread_does_not_suppress(self):
        self.enable()
        self.completion()
        self.claim("turn", "delivered", thread_id="another-thread")
        self.watcher.deliver()
        self.assertEqual(len(self.sent), 1)

    def test_migrates_legacy_ignored_cache_without_replaying_history(self):
        self.completion("old", origin="cc-connect-codex-agent")
        self.watcher.deliver()
        path = self.sessions / "thread.jsonl"
        tracked = self.watcher.state["files"][str(path)]
        tracked.pop("originator")
        tracked["ignored"] = True
        offset = tracked["offset"]
        self.watcher.dirty = True
        self.watcher.save()
        self.enable()
        self.watcher = Watcher(self.root, self.settings, lambda *args: self.sent.append(args) or "om_fixture")
        self.completion("new", origin="cc-connect-codex-agent")
        self.watcher.deliver()
        self.assertEqual(len(self.sent), 1)
        self.assertGreater(self.watcher.state["files"][str(path)]["offset"], offset)
        self.assertIn("thread:new", self.watcher.state["sent"])

    def test_old_bridge_without_registry_keeps_legacy_filter(self):
        self.completion(origin="cc-connect-codex-agent")
        self.watcher.deliver()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.watcher.state["sent"]["thread:turn"]["delivery"], "legacy-filter")


if __name__ == "__main__":
    unittest.main()
