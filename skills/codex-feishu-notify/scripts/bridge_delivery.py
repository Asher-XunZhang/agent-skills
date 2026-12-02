"""Read cc-connect's optional per-turn delivery registry; never modify it."""
import hashlib
import json
from pathlib import Path
import time


def read_record(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def digest(thread_id, turn_id):
    return hashlib.sha256((thread_id + "\0" + turn_id).encode("utf-8")).hexdigest()


class BridgeDelivery:
    def __init__(self, settings):
        configured = settings.get("bridge_registry")
        home = settings.get("codex_home")
        self.root = Path(configured) if configured else (Path(home) / "integrations" / "cc-connect" if home else None)
        self.excluded = settings.get("excluded_originators", [])
        self.grace = settings.get("bridge_claim_grace_seconds", 5)
        self.timeout = settings.get("bridge_delivery_timeout_seconds", 180)

    def enabled(self):
        if self.root is None:
            return False
        marker = read_record(self.root / "registry.json")
        return marker.get("schema") == 1 and marker.get("owner") == "cc-connect" and marker.get("per_turn") is True

    def decision(self, event):
        """Return send, wait, bridge-delivered, or legacy-filter."""
        if event.get("test") or not event.get("thread_id") or not event.get("turn_id"):
            return "send"
        if not self.enabled():
            return "legacy-filter" if event.get("originator") in self.excluded else "send"
        record = read_record(self.root / "turns" / (digest(event["thread_id"], event["turn_id"]) + ".json"))
        valid = (record.get("schema") == 1 and record.get("owner") == "cc-connect"
                 and record.get("thread_id") == event["thread_id"] and record.get("turn_id") == event["turn_id"])
        elapsed = time.time() - event.get("observed_at", 0)
        if valid:
            if record.get("state") == "delivered":
                return "bridge-delivered"
            if record.get("state") == "failed":
                return "send"
            if record.get("state") == "pending" and elapsed < self.timeout:
                return "wait"
            return "send"
        # Completion can be written before turn/started or the RPC response is
        # handled. Give the bridge a short opportunity to publish its claim.
        return "wait" if elapsed < self.grace else "send"
