"""Konfigurasi runtime bot JeStore.

Token, sesi, dan data runtime selalu di luar repo:
  %LOCALAPPDATA%\\userbotjestore  (Windows)
  ~/.local/share/userbotjestore   (Linux/macOS)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

APP_NAME = "userbotjestore"
REPO_ROOT = Path(__file__).resolve().parent.parent

# Hanya dua grup ini + semua private chat yang boleh dibalas otomatis.
ALLOWED_GROUP_IDS: frozenset[int] = frozenset({-1003876421426, -1001971615721})
APPROVAL_GROUP_ID = -1005964588506
OWNER_USER_ID = 7861744132

# Reseller JeStore: ngurus pembeli sendiri lalu setoran/transfer ke owner.
# Chat reseller JANGAN pernah dibalas otomatis dengan harga retail/QRIS;
# selalu diteruskan ke owner lewat approval.
RESELLER_CHAT_IDS: frozenset[int] = frozenset({8036128342})
RESELLER_USERNAMES: frozenset[str] = frozenset({"mrfatulalit"})

DISAPPROVE_TIMEOUT_SEC = 1800.0
# 0 = nonaktif (default). Cooldown hanya opt-in untuk private chat;
# grup tidak pernah di-mute oleh aktivitas owner.
OWNER_COOLDOWN_SEC = float(os.getenv("JESTORE_OWNER_COOLDOWN_SEC", "0"))
DEBOUNCE_SEC = 2.0
LEARN_INTERVAL_SEC = 3600.0
APPROVAL_POLL_TIMEOUT = 10
# Semua approval wajib mendarat di supergroup Reply Bot -1005964588506; kalau Telegram putus
# sesaat, sendMessage diulang dengan jeda ini sebelum dicoba lagi di poll/resend.
APPROVAL_SEND_RETRY_DELAYS = (0.5, 1.5, 3.0)
CONFIDENCE_THRESHOLD = 0.72
MAX_REPLY_CHARS = 900
MAX_APPROVAL_DRAFT_CHARS = 2500

AI_PORT = int(os.getenv("JESTORE_AI_PORT", "28995"))
AI_HOST = "127.0.0.1"
AI_MODEL = os.getenv("JESTORE_AI_MODEL", "deepseek-v4.1-flash-free")
# Model gratis cadangan saat model utama kena limit 503 / gangguan.
AI_FALLBACK_MODELS = os.getenv(
    "JESTORE_AI_FALLBACK_MODELS",
    "muse-ember-1.1-free,hy4-flash-free,mimo-v2.6-flash-free,flint-v1.1-free,"
    "nemotron-3.5-lightning-free,nemotron-3.5-super-vl-free,iceman-free,big-pickle",
)
AI_PROVIDER = "opencode"
AI_TIMEOUT_SEC = 120
# Saat model utama kena limit gratis, tunggu dan ulangi model yang sama dulu
# (limit OpenCode Infinite reset otomatis). Total delay default 75 detik.
AI_LIMIT_RETRY_DELAYS = (5.0, 10.0, 20.0, 40.0)

# Watchdog: daemon menulis heartbeat berkala; watchdog restart kalau macet.
HEARTBEAT_FILE = "daemon.heartbeat"
HEARTBEAT_INTERVAL_SEC = 10.0
WATCHDOG_HEARTBEAT_STALE_SEC = float(os.getenv("JESTORE_WATCHDOG_HEARTBEAT_SEC", "360"))


def default_data_dir() -> Path:
    explicit = (os.getenv("JESTORE_BOT_DATA") or os.getenv("TG_USERBOT_DATA") or "").strip()
    if explicit:
        base = Path(explicit).expanduser()
    elif os.name == "nt":
        root = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(root) / APP_NAME
    else:
        base = Path.home() / ".local" / "share" / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def default_memory_path() -> Path:
    explicit = (os.getenv("JESTORE_MEMORY_PATH") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return REPO_ROOT / "memory" / "telegram-reply-style.md"


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        values[key.strip()] = val
    return values


def load_bot_env(data_dir: Path | None = None) -> dict[str, str]:
    """Env proses + .env data dir. Jangan pernah mencetak nilainya."""
    env = dict(os.environ)
    if data_dir is not None:
        env.update(parse_env_file(Path(data_dir) / ".env"))
    return env


def load_approval_bot(data_dir: Path) -> dict:
    """Token bot approval (bot terpisah dari bridge @jestorereply_bot)."""
    env_token = (os.getenv("JESTORE_APPROVAL_BOT_TOKEN") or "").strip()
    path = Path(data_dir) / "approval_bot.json"
    data: dict = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}
    token = env_token or str(data.get("token") or "").strip()
    return {
        "token": token,
        "bot_id": data.get("bot_id"),
        "username": data.get("username", ""),
    }


def load_json(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
