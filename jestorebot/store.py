"""State runtime bot: pause /disapprove, dedupe, approval, koreksi owner."""
from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import config

_APPROVAL_FIELDS = {
    "chat_id", "chat_title", "question", "draft", "final_text", "language",
    "confidence", "reason", "status", "tg_message_id", "tg_chat_id",
    "awaiting_edit", "created_at", "decided_at", "sent_at", "error",
    "source_link", "original_text", "msg_ids", "reply_to_msg_id",
    "awaiting_reason",
}


def _now(now: float | None) -> float:
    return float(now if now is not None else time.time())


class StateStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS chat_pauses (
                        chat_id INTEGER PRIMARY KEY,
                        paused_at REAL NOT NULL,
                        last_activity REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS processed (
                        chat_id INTEGER NOT NULL,
                        message_id INTEGER NOT NULL,
                        processed_at REAL NOT NULL,
                        PRIMARY KEY (chat_id, message_id)
                    );
                    CREATE TABLE IF NOT EXISTS approvals (
                        id TEXT PRIMARY KEY,
                        chat_id INTEGER NOT NULL,
                        chat_title TEXT NOT NULL DEFAULT '',
                        question TEXT NOT NULL DEFAULT '',
                        draft TEXT NOT NULL DEFAULT '',
                        final_text TEXT NOT NULL DEFAULT '',
                        language TEXT NOT NULL DEFAULT 'id',
                        confidence REAL NOT NULL DEFAULT 0,
                        reason TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'pending',
                        tg_message_id INTEGER,
                        tg_chat_id INTEGER,
                        awaiting_edit INTEGER NOT NULL DEFAULT 0,
                        awaiting_reason INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL,
                        decided_at REAL,
                        sent_at REAL,
                        error TEXT NOT NULL DEFAULT '',
                        source_link TEXT NOT NULL DEFAULT '',
                        original_text TEXT NOT NULL DEFAULT '',
                        msg_ids TEXT NOT NULL DEFAULT '',
                        reply_to_msg_id INTEGER
                    );
                    CREATE TABLE IF NOT EXISTS corrections (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        question TEXT NOT NULL DEFAULT '',
                        corrected_text TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS reason_corrections (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        approval_id TEXT NOT NULL DEFAULT '',
                        chat_id INTEGER NOT NULL DEFAULT 0,
                        chat_title TEXT NOT NULL DEFAULT '',
                        language TEXT NOT NULL DEFAULT 'id',
                        question TEXT NOT NULL DEFAULT '',
                        original_reason TEXT NOT NULL DEFAULT '',
                        corrected_reason TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS reseller_examples (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chat_id INTEGER NOT NULL,
                        question TEXT NOT NULL DEFAULT '',
                        answer TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        UNIQUE(chat_id, question, answer)
                    );
                    CREATE TABLE IF NOT EXISTS owner_examples (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chat_id INTEGER NOT NULL,
                        audience TEXT NOT NULL DEFAULT 'retail',
                        question TEXT NOT NULL DEFAULT '',
                        answer TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        UNIQUE(chat_id, question, answer)
                    );
                    CREATE INDEX IF NOT EXISTS idx_owner_examples_aud ON owner_examples(audience);
                    CREATE TABLE IF NOT EXISTS owner_activity (
                        chat_id INTEGER PRIMARY KEY,
                        last_owner_at REAL NOT NULL
                    );
                    """
                )
                cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(approvals)").fetchall()}
                for col, ddl in (
                    ("source_link", "TEXT NOT NULL DEFAULT ''"),
                    ("original_text", "TEXT NOT NULL DEFAULT ''"),
                    ("msg_ids", "TEXT NOT NULL DEFAULT ''"),
                    ("reply_to_msg_id", "INTEGER"),
                    ("awaiting_reason", "INTEGER NOT NULL DEFAULT 0"),
                ):
                    if col not in cols:
                        conn.execute(f"ALTER TABLE approvals ADD COLUMN {col} {ddl}")
                conn.commit()
            finally:
                conn.close()

    # --- dedupe ---------------------------------------------------------
    def mark_processed(self, chat_id: int, message_id: int, now: float | None = None) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO processed(chat_id, message_id, processed_at) VALUES(?,?,?)",
                    (int(chat_id), int(message_id), _now(now)),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    # --- /disapprove pause ---------------------------------------------
    def pause_chat(self, chat_id: int, now: float | None = None) -> None:
        ts = _now(now)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO chat_pauses(chat_id, paused_at, last_activity) VALUES(?,?,?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET paused_at=excluded.paused_at, last_activity=excluded.last_activity",
                    (int(chat_id), ts, ts),
                )
                conn.commit()
            finally:
                conn.close()

    def touch_chat(self, chat_id: int, now: float | None = None) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE chat_pauses SET last_activity=? WHERE chat_id=?",
                    (_now(now), int(chat_id)),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def pause_status(self, chat_id: int, now: float | None = None, timeout: float = config.DISAPPROVE_TIMEOUT_SEC) -> dict | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM chat_pauses WHERE chat_id=?", (int(chat_id),)).fetchone()
                if not row:
                    return None
                ts = _now(now)
                elapsed = ts - float(row["last_activity"])
                if elapsed >= float(timeout):
                    conn.execute("DELETE FROM chat_pauses WHERE chat_id=?", (int(chat_id),))
                    conn.commit()
                    return None
                return {
                    "paused_at": float(row["paused_at"]),
                    "last_activity": float(row["last_activity"]),
                    "remaining_sec": max(0.0, float(timeout) - elapsed),
                }
            finally:
                conn.close()

    def is_paused(self, chat_id: int, now: float | None = None, timeout: float = config.DISAPPROVE_TIMEOUT_SEC, touch: bool = True) -> bool:
        ts = _now(now)
        status = self.pause_status(chat_id, ts, timeout)
        if status is None:
            return False
        if touch:
            self.touch_chat(chat_id, ts)
        return True

    def clear_pause(self, chat_id: int) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM chat_pauses WHERE chat_id=?", (int(chat_id),))
                conn.commit()
            finally:
                conn.close()

    # --- approvals ------------------------------------------------------
    def create_approval(
        self,
        chat_id: int,
        chat_title: str,
        question: str,
        draft: str,
        language: str = "id",
        confidence: float = 0.0,
        reason: str = "",
        now: float | None = None,
        source_link: str = "",
        original_text: str = "",
        msg_ids: str = "",
        reply_to_msg_id: int | None = None,
    ) -> dict:
        approval_id = uuid.uuid4().hex[:10]
        ts = _now(now)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO approvals(id, chat_id, chat_title, question, draft, language, confidence, reason, status, created_at, source_link, original_text, msg_ids, reply_to_msg_id) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (approval_id, int(chat_id), str(chat_title or "")[:200], str(question or "")[:3500],
                     str(draft or "")[:3500], str(language or "id"), float(confidence or 0), str(reason or "")[:300],
                     "pending", ts, str(source_link or "")[:500], str(original_text or "")[:3500], str(msg_ids or "")[:500],
                     int(reply_to_msg_id) if reply_to_msg_id else None),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_approval(approval_id)

    def get_approval(self, approval_id: str) -> dict | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM approvals WHERE id=?", (str(approval_id),)).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def get_approval_by_message(self, tg_message_id: int) -> dict | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM approvals WHERE tg_message_id=? ORDER BY created_at DESC LIMIT 1",
                    (int(tg_message_id),),
                ).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def update_approval(self, approval_id: str, **fields) -> dict | None:
        clean = {k: v for k, v in fields.items() if k in _APPROVAL_FIELDS}
        if not clean:
            return self.get_approval(approval_id)
        cols = ", ".join(f"{k}=?" for k in clean)
        values = list(clean.values()) + [str(approval_id)]
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(f"UPDATE approvals SET {cols} WHERE id=?", values)
                conn.commit()
            finally:
                conn.close()
        return self.get_approval(approval_id)

    def list_approvals(self, status: str | None = None) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                if status:
                    rows = conn.execute("SELECT * FROM approvals WHERE status=? ORDER BY created_at", (status,)).fetchall()
                else:
                    rows = conn.execute("SELECT * FROM approvals ORDER BY created_at").fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    # --- owner examples (belajar semua balasan manual owner) -------------
    @staticmethod
    def audience_for(chat_id: int, reseller_ids: set[int] | frozenset[int] = frozenset()) -> str:
        if int(chat_id) in {int(x) for x in reseller_ids}:
            return "reseller"
        return "group" if int(chat_id) < 0 else "retail"

    def add_owner_example(self, chat_id: int, question: str, answer: str, audience: str = "retail", now: float | None = None) -> bool:
        q = str(question or "").strip()[:1200]
        a = str(answer or "").strip()[:1200]
        if not q or not a:
            return False
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO owner_examples(chat_id, audience, question, answer, created_at) VALUES(?,?,?,?,?)",
                    (int(chat_id), str(audience or "retail"), q, a, _now(now)),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def owner_examples(self, limit: int = 2000) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT chat_id, audience, question, answer, created_at FROM owner_examples ORDER BY created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]
            finally:
                conn.close()

    def owner_example_count(self) -> int:
        with self._lock:
            conn = self._connect()
            try:
                return int(conn.execute("SELECT COUNT(*) FROM owner_examples").fetchone()[0])
            finally:
                conn.close()

    def similar_owner_examples(self, audience: str, query: str, limit: int = 6, chat_id: int | None = None) -> list[dict]:
        import difflib
        q = " ".join(str(query or "").lower().split())
        if not q:
            return []
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT chat_id, audience, question, answer FROM owner_examples WHERE audience=? ORDER BY id DESC LIMIT 12000",
                    (str(audience or "retail"),),
                ).fetchall()
            finally:
                conn.close()
        scored = []
        q_words = set(q.split())
        target_chat = int(chat_id) if chat_id is not None else None
        for row in rows:
            candidate = " ".join(str(row["question"] or "").lower().split())
            if not candidate:
                continue
            ratio = difflib.SequenceMatcher(None, q, candidate).ratio()
            c_words = set(candidate.split())
            if q_words and c_words:
                ratio = max(ratio, len(q_words & c_words) / max(1, len(q_words | c_words)))
            if target_chat is not None and int(row["chat_id"] or 0) == target_chat:
                ratio += 0.08  # utamakan contoh dari chat yang sama
            if ratio >= 0.34:
                scored.append((ratio, dict(row)))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [r for _, r in scored[: max(1, int(limit))]]

    # --- owner cooldown after manual reply --------------------------------
    def mark_owner_reply(self, chat_id: int, now: float | None = None) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO owner_activity(chat_id, last_owner_at) VALUES(?,?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET last_owner_at=excluded.last_owner_at",
                    (int(chat_id), _now(now)),
                )
                conn.commit()
            finally:
                conn.close()

    def owner_cooldown_active(self, chat_id: int, now: float | None = None, timeout: float = 600.0) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT last_owner_at FROM owner_activity WHERE chat_id=?", (int(chat_id),)).fetchone()
                if not row:
                    return False
                elapsed = _now(now) - float(row["last_owner_at"])
                return 0 <= elapsed < float(timeout)
            finally:
                conn.close()

    def import_history_examples(self, history_db_path, allowed_chat_ids, reseller_ids=frozenset(), max_pairs_per_chat: int = 5000) -> int:
        """Impor pasangan pesan masuk -> balasan manual owner dari history.sqlite3 (streaming)."""
        import sqlite3 as _sqlite3
        from pathlib import Path as _Path
        if not _Path(history_db_path).exists():
            return 0
        allowed = {int(x) for x in allowed_chat_ids}
        reseller = {int(x) for x in reseller_ids}
        src = _sqlite3.connect(str(history_db_path), timeout=15)
        dst = self._connect()
        added = 0
        try:
            current_chat = None
            pending: list[str] = []
            chat_pairs: list[tuple[str, str, float]] = []

            def flush_chat():
                nonlocal added, chat_pairs
                if not chat_pairs:
                    return
                for q, a, ts in chat_pairs[-int(max_pairs_per_chat):]:
                    aud = "reseller" if int(current_chat) in reseller else ("group" if int(current_chat) < 0 else "retail")
                    cur = dst.execute(
                        "INSERT OR IGNORE INTO owner_examples(chat_id, audience, question, answer, created_at) VALUES(?,?,?,?,?)",
                        (int(current_chat), aud, q[:1200], a[:1200], ts or _now(None)),
                    )
                    added += cur.rowcount
                chat_pairs = []

            cur_rows = src.execute(
                "SELECT chat_id, message_id, date, is_outgoing, text FROM messages WHERE text != '' ORDER BY chat_id, date, message_id"
            )
            for chat_id, _mid, date, is_out, text in cur_rows:
                cid = int(chat_id)
                if cid not in allowed:
                    continue
                if cid != current_chat:
                    flush_chat()
                    current_chat = cid
                    pending = []
                txt = str(text or "").strip()
                if not txt:
                    continue
                if int(is_out or 0) == 1:
                    if pending:
                        question = "\n".join(pending[-3:]).strip()
                        if question and len(txt) >= 2:
                            chat_pairs.append((question, txt, float(date or 0)))
                        pending = []
                else:
                    pending.append(txt)
                    if len(pending) > 5:
                        del pending[:-5]
            flush_chat()
            dst.commit()
        finally:
            try:
                dst.close()
            except Exception:
                pass
            try:
                src.close()
            except Exception:
                pass
        return added

    def add_correction(self, question: str, corrected_text: str, now: float | None = None) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO corrections(question, corrected_text, created_at) VALUES(?,?,?)",
                    (str(question or "")[:500], str(corrected_text or "")[:1000], _now(now)),
                )
                conn.commit()
                return int(cur.lastrowid)
            finally:
                conn.close()

    def add_reason_correction(
        self,
        approval_id: str,
        chat_id: int,
        chat_title: str,
        language: str,
        question: str,
        original_reason: str,
        corrected_reason: str,
        now: float | None = None,
    ) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO reason_corrections(approval_id, chat_id, chat_title, language, question, "
                    "original_reason, corrected_reason, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        str(approval_id or "")[:80],
                        int(chat_id or 0),
                        str(chat_title or "")[:200],
                        str(language or "id")[:16],
                        str(question or "")[:1200],
                        str(original_reason or "")[:300],
                        str(corrected_reason or "")[:300],
                        _now(now),
                    ),
                )
                conn.commit()
                return int(cur.lastrowid)
            finally:
                conn.close()

    def recent_reason_corrections(self, limit: int = 20) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT approval_id, chat_id, chat_title, language, question, original_reason, "
                    "corrected_reason, created_at FROM reason_corrections "
                    "ORDER BY created_at DESC, id DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]
            finally:
                conn.close()

    # --- reseller examples (belajar balasan owner ke reseller) ------------
    def add_reseller_example(self, chat_id: int, question: str, answer: str, now: float | None = None) -> bool:
        q = str(question or "").strip()[:1000]
        a = str(answer or "").strip()[:1000]
        if not q or not a:
            return False
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO reseller_examples(chat_id, question, answer, created_at) VALUES(?,?,?,?)",
                    (int(chat_id), q, a, _now(now)),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def reseller_examples(self, limit: int = 200) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT chat_id, question, answer, created_at FROM reseller_examples ORDER BY created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]
            finally:
                conn.close()

    def similar_reseller_examples(self, query: str, limit: int = 8) -> list[dict]:
        """Contoh balasan owner yang pertanyaannya mirip dengan pesan reseller sekarang."""
        import difflib
        q = " ".join(str(query or "").lower().split())
        rows = self.reseller_examples(500)
        scored = []
        for row in rows:
            candidate = " ".join(str(row.get("question") or "").lower().split())
            if not candidate:
                continue
            ratio = difflib.SequenceMatcher(None, q, candidate).ratio()
            q_words = set(q.split())
            c_words = set(candidate.split())
            if q_words and c_words:
                ratio = max(ratio, len(q_words & c_words) / max(1, len(q_words | c_words)))
            if ratio >= 0.35:
                scored.append((ratio, float(row.get("created_at") or 0), row))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [row for _, _, row in scored[: max(1, int(limit))]]

    def recent_corrections(self, limit: int = 20) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT question, corrected_text, created_at FROM corrections ORDER BY created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]
            finally:
                conn.close()
