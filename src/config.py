import json
import os
import threading
from pathlib import Path

# Data storage directory
DATA_DIR = Path(os.environ.get("KICK_DATA_DIR", "/app/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

# File paths
COOKIES_FILE = DATA_DIR / "cookies.json"
COOKIES_TXT_FILE = DATA_DIR / "cookies.txt"
STATE_FILE = DATA_DIR / "state.json"
LOG_FILE = DATA_DIR / "farmer.log"
SETTINGS_FILE = DATA_DIR / "settings.json"
CLAIM_FAILED_FILE = DATA_DIR / "claim_failed.json"    # temporary claim errors (retry with cooldown)
CLAIM_BLOCKED_FILE = DATA_DIR / "claim_blocked.json"  # permanent claim errors (account not linked)
FOLLOWED_CHANNELS_FILE = DATA_DIR / "followed_channels.json"

# Obsolete settings from older versions (ignored on read, stripped on next save)
_OBSOLETE_SETTINGS = ("target_games", "target_campaign_id", "mining_strategy")

_SETTINGS_LOCK = threading.Lock()


def load_runtime_settings():
    """Load persisted settings.json if present."""
    with _SETTINGS_LOCK:
        try:
            if SETTINGS_FILE.exists():
                s = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(s, dict):
                    for key in _OBSOLETE_SETTINGS:
                        s.pop(key, None)
                    return s
        except Exception:
            pass
        return {}


def _clean_id_list(values, lowercase=False):
    seen = []
    if isinstance(values, list):
        for val in values:
            item = str(val or "").strip()
            if lowercase:
                item = item.lower()
            if item and item not in seen:
                seen.append(item)
    return seen


def get_campaign_queue():
    """Return ordered list of queued campaign IDs (Inventory: 'Mine This' / '+ Queue')."""
    return _clean_id_list(load_runtime_settings().get("campaign_queue"))


def get_excluded_campaigns():
    """Return list of excluded campaign IDs (Inventory: 'Exclude')."""
    return _clean_id_list(load_runtime_settings().get("excluded_campaigns"))


def get_followed_priority():
    """Return ordered list of prioritized followed channel slugs (lowercase)."""
    return _clean_id_list(load_runtime_settings().get("followed_priority"), lowercase=True)


def get_followed_only():
    """Return True when farmer should skip campaigns and only watch followed channels."""
    return bool(load_runtime_settings().get("followed_only", False))


def save_runtime_settings_fields(updates):
    """Merge updates into settings.json safely and atomically."""
    with _SETTINGS_LOCK:
        s = {}
        try:
            if SETTINGS_FILE.exists():
                loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    s = loaded
        except Exception:
            s = {}
        for key in _OBSOLETE_SETTINGS:
            s.pop(key, None)
        s.update(updates)
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_name(f"{SETTINGS_FILE.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(s, indent=4, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, SETTINGS_FILE)
        return s

def update_runtime_settings(mutator):
    """Atomically read, mutate, and write settings.json under _SETTINGS_LOCK."""
    with _SETTINGS_LOCK:
        s = {}
        try:
            if SETTINGS_FILE.exists():
                loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    s = loaded
        except Exception:
            s = {}
        for key in _OBSOLETE_SETTINGS:
            s.pop(key, None)
        mutator(s)
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_name(f"{SETTINGS_FILE.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(s, indent=4, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, SETTINGS_FILE)
        return s
