"""Watchdog: satu instance, restart daemon kalau mati, log ke data dir."""
from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import time
from pathlib import Path

from . import config as cfgmod

_MUTEX_NAME = "Local\\JeStoreAutoReplyBotWatchdog"


def _acquire_single_instance():
    if os.name != "nt":
        return object()
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
        if not handle:
            return object()
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return handle
    except Exception:
        return object()


def _setup_log(data_dir: Path):
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("jestorebot.watchdog")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fh = logging.handlers.RotatingFileHandler(log_dir / "watchdog.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(fh)
    return logger


def run_watchdog(data_dir: str | None = None, extra_args: list[str] | None = None) -> int:
    base = Path(data_dir) if data_dir else cfgmod.default_data_dir()
    logger = _setup_log(base)
    guard = _acquire_single_instance()
    if guard is None:
        return 0
    repo_root = cfgmod.REPO_ROOT
    cmd = [sys.executable, "-m", "jestorebot", "daemon"]
    if data_dir:
        cmd += ["--data-dir", str(base)]
    cmd += list(extra_args or [])
    logger.info("watchdog start: %s", " ".join(cmd))
    backoff = 5.0
    while True:
        started = time.time()
        try:
            proc = subprocess.Popen(cmd, cwd=str(repo_root))
        except Exception as exc:
            logger.error("gagal start daemon: %s", type(exc).__name__)
            proc = None
        if proc is not None:
            code = proc.wait()
            uptime = time.time() - started
            logger.warning("daemon exited code=%s uptime=%.0fs", code, uptime)
            if uptime > 120:
                backoff = 5.0
        time.sleep(min(backoff, 300.0))
        backoff = min(backoff * 2.0, 300.0)
