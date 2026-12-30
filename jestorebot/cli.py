"""CLI bot JeStore."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

from . import __version__, config as cfgmod

LEGACY_COMMANDS = {"login", "export", "sync", "learn", "suggest", "stats", "ask"}
_DAEMON_MUTEX_NAME = "Local\\JeStoreAutoReplyBotDaemon"


def _acquire_daemon_instance():
    """Mutex named satu daemon per mesin; mirror guard di watchdog.py."""
    if os.name != "nt":
        return object()
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, _DAEMON_MUTEX_NAME)
        if not handle:
            return object()
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return handle
    except Exception:
        return object()


def _run_daemon(argv: list[str]) -> int:
    instance = _acquire_daemon_instance()
    if instance is None:
        print("daemon sudah berjalan (single-instance mutex); keluar", file=sys.stderr)
        return 1
    p = argparse.ArgumentParser(prog="jeStorebot daemon")
    p.add_argument("--data-dir", default=None)
    p.add_argument("--memory-file", default=None)
    p.add_argument("--debounce", type=float, default=None)
    p.add_argument("--learn-interval", type=float, default=None)
    args = p.parse_args(argv)
    from .daemon import AutoReplyDaemon

    data_dir = cfgmod.default_data_dir() if not args.data_dir else __import__("pathlib").Path(args.data_dir)
    daemon = AutoReplyDaemon(
        data_dir=data_dir,
        memory_path=__import__("pathlib").Path(args.memory_file) if args.memory_file else None,
        debounce_sec=args.debounce,
        learn_interval_sec=args.learn_interval,
    )
    try:
        asyncio.run(daemon.start())
    except KeyboardInterrupt:
        return 130
    return 0


def _run_watchdog(argv: list[str]) -> int:
    from .watchdog import run_watchdog

    p = argparse.ArgumentParser(prog="jeStorebot watchdog")
    p.add_argument("--data-dir", default=None)
    p.add_argument("--memory-file", default=None)
    args = p.parse_args(argv)
    return run_watchdog(data_dir=args.data_dir, extra_args=(["--memory-file", args.memory_file] if args.memory_file else []))


def _windows_cmd(argv: list[str], action: str) -> int:
    from . import windows

    p = argparse.ArgumentParser(prog=f"jeStorebot {action}")
    p.add_argument("--data-dir", default=None)
    p.add_argument("--no-start", action="store_true")
    args = p.parse_args(argv)
    data_dir = cfgmod.default_data_dir() if not args.data_dir else __import__("pathlib").Path(args.data_dir)
    if action == "install-windows":
        return windows.install_windows(data_dir, start_now=not args.no_start)
    if action == "uninstall-windows":
        return windows.uninstall_windows(data_dir)
    return windows.status_windows(data_dir)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(
            "JeStore auto-reply bot v" + __version__ + "\n\n"
            "Perintah:\n"
            "  login | export | sync | learn | suggest | stats | ask   (userbot/learning)\n"
            "  daemon                    jalankan auto-reply (foreground)\n"
            "  watchdog                  jaga daemon tetap hidup\n"
            "  install-windows           pasang autostart setelah reboot (Task Scheduler + Startup)\n"
            "  uninstall-windows         lepas autostart\n"
            "  status-windows            cek status autostart & proses\n"
            "  maintain-history          prinsip buang riwayat lama (default dry-run; --vacuum untuk kompres)\n"
        )
        return 0
    if argv[0] in ("-V", "--version", "version"):
        print("userbotjestore", __version__)
        return 0
    if argv[0] in LEGACY_COMMANDS:
        from . import telegram_userbot as ub
        return ub.main(argv)
    if argv[0] == "daemon":
        return _run_daemon(argv[1:])
    if argv[0] == "watchdog":
        return _run_watchdog(argv[1:])
    if argv[0] in ("install-windows", "uninstall-windows", "status-windows"):
        return _windows_cmd(argv[1:], argv[0])
    if argv[0] == "maintain-history":
        import argparse as _ap
        from . import telegram_userbot as _ub
        p = _ap.ArgumentParser(prog="jeStorebot maintain-history")
        p.add_argument("--data-dir", default=None)
        p.add_argument("--retain-days", type=float, default=cfgmod.HISTORY_RETENTION_DAYS)
        p.add_argument("--vacuum", action="store_true")
        p.add_argument("--apply", action="store_true")
        p.add_argument("--backup-dir", default=None)
        p.add_argument("--backup-keep", type=int, default=cfgmod.HISTORY_BACKUP_KEEP)
        p.add_argument("--no-backup", action="store_true")
        a = p.parse_args(argv[1:])
        d = cfgmod.default_data_dir() if not a.data_dir else __import__("pathlib").Path(a.data_dir)
        res = _ub.prune_history_db(
            d / "history.sqlite3",
            retain_days=a.retain_days,
            vacuum=a.vacuum,
            dry_run=not a.apply,
            backup=not a.no_backup,
            backup_dir=a.backup_dir,
            backup_keep=a.backup_keep,
        )
        print(res)
        return 0
    print(f"Perintah tidak dikenal: {argv[0]}. Pakai --help.", file=sys.stderr)
    return 2
