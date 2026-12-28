"""Pemasangan autostart Windows: Task Scheduler at-logon + Startup fallback."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import config as cfgmod

TASK_NAME = "JeStoreAutoReplyBot"
VBS_NAME = "start-hidden.vbs"
STARTUP_VBS = "JeStoreAutoReplyBot.vbs"


def _pythonw() -> str:
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    if cand.exists():
        return str(cand)
    return str(exe)


def _repo_root() -> Path:
    return cfgmod.REPO_ROOT


def _vbs_content() -> str:
    python = _pythonw()
    repo = str(_repo_root())
    run_py = str(_repo_root() / "run_bot.py")
    return (
        'Set WshShell = CreateObject("WScript.Shell")\r\n'
        f'WshShell.CurrentDirectory = "{repo}"\r\n'
        f'WshShell.Run """{python}"" ""{run_py}"" watchdog", 0, False\r\n'
    )


def _startup_dir() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def install_windows(data_dir: Path | None = None, start_now: bool = True) -> int:
    data_dir = Path(data_dir or cfgmod.default_data_dir())
    data_dir.mkdir(parents=True, exist_ok=True)
    vbs = data_dir / VBS_NAME
    vbs.write_text(_vbs_content(), encoding="utf-8")
    print(f"[install] launcher: {vbs}")
    # 1) Startup folder fallback
    try:
        startup_vbs = _startup_dir() / STARTUP_VBS
        startup_vbs.parent.mkdir(parents=True, exist_ok=True)
        startup_vbs.write_text(_vbs_content(), encoding="utf-8")
        print(f"[install] startup folder: {startup_vbs}")
    except Exception as exc:
        print(f"[install] startup folder gagal: {type(exc).__name__}: {exc}")
    # 2) Scheduled task at logon
    ps = (
        "$ErrorActionPreference='Stop'; "
        f"$action = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument '\"{vbs}\"'; "
        "$trigger = New-ScheduledTaskTrigger -AtLogOn -User \"$env:USERDOMAIN\\$env:USERNAME\"; "
        # Keepalive: tiap 5 menit coba nyalakan watchdog; mutex mencegah duplikat.
        "$rep = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) "
        "-RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650); "
        "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero); "
        "$principal = New-ScheduledTaskPrincipal -UserId \"$env:USERDOMAIN\\$env:USERNAME\" -LogonType Interactive -RunLevel Limited; "
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $action -Trigger @($trigger,$rep) "
        "-Settings $settings -Principal $principal -Force | Out-Null"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode == 0:
            print(f"[install] scheduled task: {TASK_NAME} (at logon)")
        else:
            print(f"[install] scheduled task gagal: {(r.stderr or r.stdout).strip()[:300]}")
    except Exception as exc:
        print(f"[install] scheduled task error: {type(exc).__name__}: {exc}")
    # 3) Start now lewat wscript hidden
    if start_now:
        try:
            subprocess.Popen(["wscript.exe", str(vbs)], close_fds=True)
            print("[install] watchdog dijalankan di background")
        except Exception as exc:
            print(f"[install] gagal start sekarang: {type(exc).__name__}: {exc}")
    print("[install] selesai. Cek log di", data_dir / "logs")
    return 0


def uninstall_windows(data_dir: Path | None = None) -> int:
    try:
        subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], capture_output=True, text=True, timeout=30)
        print(f"[uninstall] scheduled task dihapus: {TASK_NAME}")
    except Exception as exc:
        print(f"[uninstall] task: {type(exc).__name__}")
    for p in (
        _startup_dir() / STARTUP_VBS,
        Path(data_dir or cfgmod.default_data_dir()) / VBS_NAME,
    ):
        try:
            if p.exists():
                p.unlink()
                print("[uninstall] dihapus:", p)
        except Exception as exc:
            print(f"[uninstall] gagal hapus {p}: {type(exc).__name__}")
    print("[uninstall] proses watchdog/daemon yang sedang jalan tidak dimatikan otomatis")
    return 0


def status_windows(data_dir: Path | None = None) -> int:
    r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST"], capture_output=True, text=True)
    print("[status] task:", "terdaftar" if r.returncode == 0 else "belum terdaftar")
    if r.returncode == 0:
        for line in r.stdout.splitlines():
            low = line.lower()
            if any(k in low for k in ("status:", "next run", "last run", "task to run")):
                print("  " + line.strip()[:220])
    startup_vbs = _startup_dir() / STARTUP_VBS
    print("[status] startup folder:", "ada" if startup_vbs.exists() else "tidak ada")
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'jestorebot|run_bot.py' } | Select-Object ProcessId,Name,CommandLine | Format-List"],
            capture_output=True, text=True, timeout=30,
        ).stdout
        print(out.strip() or "[status] tidak ada proses bot yang terdeteksi")
    except Exception as exc:
        print("[status] cek proses gagal:", type(exc).__name__)
    return 0
