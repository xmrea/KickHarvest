import json
import os
from pathlib import Path

# 数据存储路径
DATA_DIR = Path(os.environ.get("KICK_DATA_DIR", "/app/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

# 文件路径
COOKIES_FILE = DATA_DIR / "cookies.json"
COOKIES_TXT_FILE = DATA_DIR / "cookies.txt"
STATE_FILE = DATA_DIR / "state.json"
LOG_FILE = DATA_DIR / "farmer.log"
SETTINGS_FILE = DATA_DIR / "settings.json"
CLAIM_FAILED_FILE = DATA_DIR / "claim_failed.json"    # geçici hatalar (cooldown'lu tekrar)
CLAIM_BLOCKED_FILE = DATA_DIR / "claim_blocked.json"  # kalıcı hatalar (hesap bağlı değil) - tekrar denenmez

# Eski sürümlerden kalan, artık kullanılmayan ayarlar (okunurken yok sayılır, bir sonraki kayıtta silinir)
_OBSOLETE_SETTINGS = ("target_games", "target_campaign_id", "mining_strategy")


def load_runtime_settings():
    """Load persisted settings.json if present."""
    try:
        if SETTINGS_FILE.exists():
            s = json.loads(SETTINGS_FILE.read_text())
            if isinstance(s, dict):
                for key in _OBSOLETE_SETTINGS:
                    s.pop(key, None)
                return s
    except Exception:
        pass
    return {}


def get_campaign_queue():
    """Return ordered list of queued campaign IDs (Inventory: 'Mine This' / '+ Queue')."""
    q = load_runtime_settings().get("campaign_queue")
    seen = []
    if isinstance(q, list):
        for cid in q:
            val = str(cid or "").strip()
            if val and val not in seen:
                seen.append(val)
    return seen


def save_runtime_settings_fields(updates):
    """Merge updates into settings.json safely."""
    s = load_runtime_settings()
    s.update(updates)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(s, indent=4, ensure_ascii=False))
    return s
