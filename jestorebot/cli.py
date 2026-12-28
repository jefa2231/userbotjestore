"""CLI bot JeStore."""
from __future__ import annotations

import argparse
import asyncio
import sys

from . import __version__, config as cfgmod

LEGACY_COMMANDS = {"login", "export", "sync", "learn", "suggest", "stats", "ask"}


def _run_daemon(argv: list[str]) -> int:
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
    print(f"Perintah tidak dikenal: {argv[0]}. Pakai --help.", file=sys.stderr)
    return 2
