"""Klien AI: menjalankan server OpenCode terisolasi milik bot sendiri.

Server global (port 28894) membawa AGENTS.md 56k token dan bergantung app Rune.
Bot menjalankan `opencode-cli serve` di port sendiri dengan config minimal dan
XDG dir terpisah supaya cepat, ringan, dan tetap hidup setelah reboot.
"""
from __future__ import annotations

import base64
import glob
import json
import os
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config as cfgmod


class AIError(RuntimeError):
    pass


def find_opencode_cli() -> str:
    env_exe = (os.getenv("JESTORE_OPENCODE_CLI") or "").strip()
    if env_exe and Path(env_exe).is_file():
        return env_exe
    for name in ("opencode-cli.exe", "opencode-cli", "opencode.exe", "opencode"):
        found = shutil.which(name)
        if found:
            return found
    candidates: list[str] = []
    local = os.getenv("LOCALAPPDATA") or ""
    roaming = os.getenv("APPDATA") or ""
    if local:
        candidates.append(os.path.join(local, "Programs", "OpenCode Infinite Rune", "opencode-cli.exe"))
    if roaming:
        candidates.extend(sorted(glob.glob(os.path.join(roaming, "rune-opencode", "cli", "*", "opencode-cli.exe")), reverse=True))
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return ""


class OpenCodeAI:
    def __init__(
        self,
        data_dir: Path | str,
        port: int | None = None,
        model: str | None = None,
        provider: str | None = None,
        exe_path: str | None = None,
        default_timeout: float | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.port = int(port or cfgmod.AI_PORT)
        self.host = cfgmod.AI_HOST
        self.model = model or cfgmod.AI_MODEL
        self.provider = provider or cfgmod.AI_PROVIDER
        self.exe_path = exe_path or ""
        self.timeout = float(default_timeout or cfgmod.AI_TIMEOUT_SEC)
        self._proc: subprocess.Popen | None = None
        rec_path = self.data_dir / "ai-server.json"
        rec = cfgmod.load_json(rec_path, {})
        if not isinstance(rec, dict):
            rec = {}
        self.password = str(rec.get("password") or "") or os.getenv("JESTORE_AI_PASSWORD") or secrets.token_urlsafe(24)
        if rec.get("password") != self.password or rec.get("port") != self.port:
            rec.update({"port": self.port, "password": self.password, "host": self.host})
            try:
                cfgmod.save_json(rec_path, rec)
            except OSError:
                pass
        self.base_url = f"http://{self.host}:{self.port}"

    # --- server lifecycle ------------------------------------------------
    def _auth_header(self) -> str:
        token = base64.b64encode(f"opencode:{self.password}".encode("utf-8")).decode("ascii")
        return "Basic " + token

    def _http(self, method: str, path: str, payload: dict | None = None, timeout: float = 20.0):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Authorization": self._auth_header(), "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:300]
            except Exception:
                body = ""
            raise AIError(f"AI HTTP {exc.code}: {body}") from None
        except Exception as exc:
            raise AIError(f"AI request gagal: {type(exc).__name__}") from None

    def is_running(self, timeout: float = 2.0) -> bool:
        try:
            info = self._http("GET", "/api/info", timeout=timeout)
            return isinstance(info, dict) and bool(info.get("version"))
        except Exception:
            return False

    def _prepare_env(self) -> tuple[dict, Path]:
        ai_root = self.data_dir / "ai-server"
        cfg_dir = ai_root / "config"
        data_dir = ai_root / "data"
        state_dir = ai_root / "state"
        work_dir = ai_root / "work"
        log_dir = self.data_dir / "logs"
        for d in (cfg_dir, data_dir, state_dir, work_dir, log_dir):
            d.mkdir(parents=True, exist_ok=True)
        cfg_file = cfg_dir / "opencode.json"
        if not cfg_file.exists():
            cfg_file.write_text("{}", encoding="utf-8")
        env = dict(os.environ)
        for key in (
            "OPENCODE_CONFIG_CONTENT", "OPENCODE_INFINITE_AUTO_JB_FILE",
            "OPENCODE_INFINITE_FREE_RETRY", "OPENCODE_FLAGS", "OPENCODE_CLIENT",
        ):
            env.pop(key, None)
        env["XDG_CONFIG_HOME"] = str(cfg_dir)
        env["XDG_DATA_HOME"] = str(data_dir)
        env["XDG_STATE_HOME"] = str(state_dir)
        env["OPENCODE_DISABLE_CHANNEL_DB"] = "1"
        env["OPENCODE_SERVER_PASSWORD"] = self.password
        return env, work_dir

    def ensure_server(self, timeout: float = 30.0) -> None:
        if self.is_running():
            return
        exe = self.exe_path or find_opencode_cli()
        if not exe:
            raise AIError("opencode-cli tidak ditemukan; set JESTORE_OPENCODE_CLI")
        env, work_dir = self._prepare_env()
        log_path = self.data_dir / "logs" / "ai-server.log"
        log_file = open(log_path, "ab")
        kwargs: dict = {
            "cwd": str(work_dir),
            "env": env,
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        try:
            self._proc = subprocess.Popen(
                [exe, "serve", "--port", str(self.port), "--hostname", self.host],
                **kwargs,
            )
        except OSError as exc:
            log_file.close()
            raise AIError(f"Gagal menjalankan server AI: {type(exc).__name__}") from None
        deadline = time.monotonic() + max(1.0, float(timeout))
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                log_file.close()
                raise AIError("Server AI berhenti saat start")
            if self.is_running(timeout=1.5):
                return
            time.sleep(0.4)
        self.stop()
        try:
            log_file.close()
        except Exception:
            pass
        raise AIError("Server AI tidak siap dalam batas waktu")

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    # --- generation -------------------------------------------------------
    def generate(self, prompt: str, timeout: float | None = None) -> str:
        """Kirim prompt ke server AI dan kembalikan teks mentah model."""
        wait = float(timeout or self.timeout)
        last_err: Exception | None = None
        for attempt in range(2):
            sid = None
            try:
                self.ensure_server()
                created = self._http(
                    "POST", "/api/session",
                    {"title": "jestore-reply", "agent": "build",
                     "model": {"providerID": self.provider, "id": self.model}},
                    timeout=20.0,
                )
                sid = str(((created or {}).get("data") or {}).get("id") or "")
                if not sid:
                    raise AIError("Session AI tidak mengembalikan id")
                result = self._http(
                    "POST", f"/api/session/{sid}/generate",
                    {"prompt": str(prompt)},
                    timeout=wait,
                )
                text = str(((result or {}).get("data") or {}).get("text") or "")
                if not text.strip():
                    raise AIError("Jawaban AI kosong")
                return text
            except AIError as exc:
                last_err = exc
                if attempt == 0 and ("HTTP 5" in str(exc) or "request gagal" in str(exc) or "Server AI" in str(exc)):
                    self.stop()
                    time.sleep(0.5)
                    continue
                raise
            finally:
                if sid:
                    try:
                        self._http("DELETE", f"/api/session/{sid}", timeout=5.0)
                    except Exception:
                        pass
        raise last_err or AIError("AI gagal")
