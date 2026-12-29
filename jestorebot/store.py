"""State runtime bot: pause /disapprove, dedupe, approval, koreksi owner."""
from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import config
from . import engine

_APPROVAL_FIELDS = {
    "chat_id", "chat_title", "question", "draft", "final_text", "language",
    "confidence", "reason", "reason_code", "reason_detail", "status",
    "tg_message_id", "tg_chat_id", "awaiting_edit", "created_at", "decided_at",
    "sent_at", "error", "source_link", "original_text", "msg_ids",
    "reply_to_msg_id", "awaiting_reason", "suggested_text",
}


def _now(now: float | None) -> float:
    return float(now if now is not None else time.time())


_EXAMPLE_STOPWORDS = frozenset(
    "yang dan di ke dari untuk ini itu sudah belum bisa tidak iya ya kak min dong sih aja saja "
    "kalau kalo sama tapi terus lagi udah udh banget biar apa gimana gimana kenapa kapan dimana "
    "berapa the and is are to of for with you this that have not can will do does how much "
    "aku saya mau ada nya nih dong deh ok oke sip makasih thanks halo hi p bg bang bro kk "
    "kakak ga gak gk wok wkwk njir mas test tes".split()
)


def _example_match_score(query: str, candidate: str) -> float:
    """Skor kecocokan contoh: wajib ada kata isi yang sama, bukan cuma mirip awalan."""
    import difflib
    q = " ".join(str(query or "").lower().split())
    c = " ".join(str(candidate or "").lower().split())
    if not q or not c:
        return 0.0
    def content_tokens(text: str) -> set[str]:
        toks = set(__import__("re").findall(r"[0-9a-z]+", text))
        return {
            t for t in toks
            if t not in _EXAMPLE_STOPWORDS and not t.isdigit() and len(t) >= 3
            or (t.isdigit() and len(t) >= 3 and t not in _EXAMPLE_STOPWORDS)
        }

    content_q = content_tokens(q)
    content_c = content_tokens(c)
    seq = difflib.SequenceMatcher(None, q, c).ratio()
    if not content_q or not content_c:
        return seq if seq >= 0.9 else 0.0
    shared = content_q & content_c
    if not shared:
        return seq if seq >= 0.92 else 0.0
    overlap = len(shared) / max(1, len(content_q | content_c))
    if overlap < 0.5:
        return 0.0
    return max(overlap, seq if seq >= 0.6 else 0.0)


class StateStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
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
                        reply_to_msg_id INTEGER,
                        suggested_text TEXT NOT NULL DEFAULT ''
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
                    CREATE TABLE IF NOT EXISTS auto_replies (
                        chat_id INTEGER NOT NULL,
                        message_id INTEGER NOT NULL DEFAULT 0,
                        text TEXT NOT NULL DEFAULT '',
                        sent_at REAL NOT NULL,
                        UNIQUE(chat_id, message_id, text)
                    );
                    CREATE INDEX IF NOT EXISTS idx_auto_replies_chat_time ON auto_replies(chat_id, sent_at);
                    CREATE TABLE IF NOT EXISTS import_marks (
                        chat_id INTEGER PRIMARY KEY,
                        last_date INTEGER NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS bot_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        kind TEXT NOT NULL DEFAULT '',
                        chat_id INTEGER NOT NULL DEFAULT 0,
                        reason TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_bot_events_kind_time ON bot_events(kind, created_at);
                    CREATE TABLE IF NOT EXISTS bot_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL DEFAULT ''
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
                    ("suggested_text", "TEXT NOT NULL DEFAULT ''"),
                    ("reason_code", "TEXT NOT NULL DEFAULT ''"),
                    ("reason_detail", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if col not in cols:
                        conn.execute(f"ALTER TABLE approvals ADD COLUMN {col} {ddl}")
                event_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(bot_events)").fetchall()}
                for col, ddl in (
                    ("reason_code", "TEXT NOT NULL DEFAULT ''"),
                    ("reason_detail", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if col not in event_cols:
                        conn.execute(f"ALTER TABLE bot_events ADD COLUMN {col} {ddl}")
                # Balasan yang sudah pernah dikirim bot (approval) tidak boleh dianggap
                # contoh manual owner saat harvest/import berikutnya.
                conn.execute(
                    "INSERT OR IGNORE INTO auto_replies(chat_id, message_id, text, sent_at) "
                    "SELECT chat_id, 0, final_text, COALESCE(sent_at, created_at) FROM approvals "
                    "WHERE status='sent' AND TRIM(COALESCE(final_text, '')) <> '' "
                    "AND COALESCE(sent_at, created_at) > 0"
                )
                conn.commit()
            finally:
                conn.close()

    # --- balasan otomatis bot (anti self-learning) -----------------------
    def record_auto_reply(self, chat_id: int, message_id: int | None, text: str, now: float | None = None) -> None:
        cid = int(chat_id or 0)
        mid = int(message_id or 0)
        body = str(text or "").strip()
        if not body:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO auto_replies(chat_id, message_id, text, sent_at) VALUES(?,?,?,?)",
                    (cid, mid, body, _now(now)),
                )
                conn.commit()
            finally:
                conn.close()

    def is_auto_reply(self, chat_id: int, message_id: int | None = None, text: str = "", sent_at: float | None = None) -> bool:
        cid = int(chat_id or 0)
        mid = int(message_id or 0)
        norm = " ".join(str(text or "").split()).lower()
        with self._lock:
            conn = self._connect()
            try:
                if mid > 0:
                    row = conn.execute(
                        "SELECT 1 FROM auto_replies WHERE chat_id=? AND message_id=? LIMIT 1",
                        (cid, mid),
                    ).fetchone()
                    if row:
                        return True
                if not norm:
                    return False
                if sent_at is None:
                    rows = conn.execute(
                        "SELECT text FROM auto_replies WHERE chat_id=? ORDER BY sent_at DESC LIMIT 200",
                        (cid,),
                    ).fetchall()
                else:
                    ts = float(sent_at)
                    rows = conn.execute(
                        "SELECT text FROM auto_replies WHERE chat_id=? AND sent_at BETWEEN ? AND ?",
                        (cid, ts - 20.0, ts + 20.0),
                    ).fetchall()
                return any(" ".join(str(r["text"] or "").split()).lower() == norm for r in rows)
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
        reason_code: str = "",
        reason_detail: str = "",
    ) -> dict:
        approval_id = uuid.uuid4().hex[:10]
        ts = _now(now)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO approvals(id, chat_id, chat_title, question, draft, language, confidence, reason, status, created_at, source_link, original_text, msg_ids, reply_to_msg_id, reason_code, reason_detail) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (approval_id, int(chat_id), str(chat_title or "")[:200], str(question or "")[:3500],
                     str(draft or "")[:3500], str(language or "id"), float(confidence or 0), str(reason or "")[:300],
                     "pending", ts, str(source_link or "")[:500], str(original_text or "")[:3500], str(msg_ids or "")[:500],
                     int(reply_to_msg_id) if reply_to_msg_id else None, str(reason_code or "")[:80],
                     str(reason_detail or "")[:500]),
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

    def pending_approvals_for_chat(self, chat_id: int) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM approvals WHERE chat_id=? AND status='pending' ORDER BY created_at",
                    (int(chat_id),),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def _close_pending(self, where: str, params: tuple, status: str, now: float | None) -> list[dict]:
        ts = _now(now)
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    f"SELECT * FROM approvals WHERE status='pending' AND {where} ORDER BY created_at",
                    params,
                ).fetchall()
                closed: list[dict] = []
                for row in rows:
                    conn.execute(
                        "UPDATE approvals SET status=?, decided_at=?, awaiting_edit=0, awaiting_reason=0 WHERE id=?",
                        (status, ts, row["id"]),
                    )
                    item = dict(row)
                    item.update({"status": status, "decided_at": ts, "awaiting_edit": 0, "awaiting_reason": 0})
                    closed.append(item)
                conn.commit()
                return closed
            finally:
                conn.close()

    def supersede_pending_approvals(self, chat_id: int, now: float | None = None) -> list[dict]:
        """Owner sudah membalas manual: kartu pending chat itu tidak boleh dikirim lagi."""
        return self._close_pending("chat_id=?", (int(chat_id),), "superseded", now)

    def expire_pending_approvals(self, before_ts: float, now: float | None = None) -> list[dict]:
        return self._close_pending("created_at < ?", (float(before_ts),), "expired", now)

    # --- telemetry ringan -------------------------------------------------
    def record_event(
        self,
        kind: str,
        chat_id: int = 0,
        reason: str = "",
        now: float | None = None,
        reason_code: str = "",
        reason_detail: str = "",
    ) -> None:
        k = str(kind or "").strip()[:60]
        if not k:
            return
        raw_reason = str(reason or "")[:160]
        code = str(reason_code or reason or "")[:80]
        detail = str(reason_detail or "")[:160]
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO bot_events(kind, chat_id, reason, created_at, reason_code, reason_detail) "
                    "VALUES(?,?,?,?,?,?)",
                    (k, int(chat_id or 0), raw_reason, _now(now), code, detail),
                )
                conn.commit()
            finally:
                conn.close()

    def summary_since(self, since: float) -> dict:
        events: dict[str, int] = {}
        statuses: dict[str, int] = {}
        reasons: dict[str, int] = {}
        with self._lock:
            conn = self._connect()
            try:
                for row in conn.execute(
                    "SELECT kind, COUNT(*) AS c FROM bot_events WHERE created_at >= ? GROUP BY kind",
                    (float(since),),
                ).fetchall():
                    events[str(row["kind"])] = int(row["c"] or 0)
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS c FROM approvals WHERE created_at >= ? GROUP BY status",
                    (float(since),),
                ).fetchall():
                    statuses[str(row["status"])] = int(row["c"] or 0)
                for row in conn.execute(
                    "SELECT COALESCE(NULLIF(reason_code,''), NULLIF(reason,''), 'unknown') AS reason_key, "
                    "COUNT(*) AS c FROM approvals WHERE created_at >= ? GROUP BY reason_key",
                    (float(since),),
                ).fetchall():
                    reasons[str(row["reason_key"] or "unknown")] = int(row["c"] or 0)
            finally:
                conn.close()
        return {"events": events, "approvals_by_status": statuses, "approval_reasons": reasons}

    def prune_state(
        self,
        *,
        events_retention_days: float = 30.0,
        approvals_retention_days: float = 90.0,
        dry_run: bool = False,
        now: float | None = None,
    ) -> dict:
        """Buang telemetry lama dan approval non-pending lama; pending tidak disentuh."""
        ts = _now(now)
        events_cutoff = ts - max(1.0, float(events_retention_days)) * 86400
        approvals_cutoff = ts - max(1.0, float(approvals_retention_days)) * 86400
        with self._lock:
            conn = self._connect()
            try:
                events_count = int(conn.execute(
                    "SELECT COUNT(*) FROM bot_events WHERE created_at < ?", (events_cutoff,)
                ).fetchone()[0] or 0)
                approvals_count = int(conn.execute(
                    "SELECT COUNT(*) FROM approvals WHERE status <> 'pending' "
                    "AND COALESCE(decided_at, sent_at, created_at) < ?", (approvals_cutoff,)
                ).fetchone()[0] or 0)
                if not dry_run and (events_count or approvals_count):
                    with conn:
                        conn.execute("DELETE FROM bot_events WHERE created_at < ?", (events_cutoff,))
                        conn.execute(
                            "DELETE FROM approvals WHERE status <> 'pending' "
                            "AND COALESCE(decided_at, sent_at, created_at) < ?",
                            (approvals_cutoff,),
                        )
            finally:
                conn.close()
        return {
            "events_deleted": events_count,
            "approvals_deleted": approvals_count,
            "events_cutoff": events_cutoff,
            "approvals_cutoff": approvals_cutoff,
            "dry_run": bool(dry_run),
        }

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT value FROM bot_meta WHERE key=?", (str(key),)).fetchone()
                return str(row["value"]) if row else default
            finally:
                conn.close()

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO bot_meta(key, value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(key), str(value)),
                )
                conn.commit()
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
        if not q or not a or not engine.is_informative_example(a):
            return False
        if engine.has_prompt_injection(q) or engine.has_prompt_injection(a):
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
        target_chat = int(chat_id) if chat_id is not None else None
        for row in rows:
            candidate = " ".join(str(row["question"] or "").lower().split())
            if not candidate or not engine.is_informative_example(str(row["answer"] or "")):
                continue
            if engine.has_prompt_injection(str(row["question"] or "")) or engine.has_prompt_injection(str(row["answer"] or "")):
                continue
            ratio = _example_match_score(q, candidate)
            if target_chat is not None and int(row["chat_id"] or 0) == target_chat:
                ratio += 0.08  # utamakan contoh dari chat yang sama
            if ratio >= 0.42:
                scored.append((ratio, dict(row)))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [r for _, r in scored[: max(1, int(limit))]]

    def import_history_examples(self, history_db_path, allowed_chat_ids, reseller_ids=frozenset(), max_pairs_per_chat: int = 5000) -> int:
        """Impor pasangan masuk -> balasan manual owner dari history.sqlite3.

        Inkremental per chat lewat import_marks supaya arsip 1.5M baris tidak
        dipindai ulang tiap startup/hourly learn dan tidak mengunci state DB.
        """
        import sqlite3 as _sqlite3
        from pathlib import Path as _Path
        if not _Path(history_db_path).exists():
            return 0
        allowed = {int(x) for x in allowed_chat_ids}
        reseller = {int(x) for x in reseller_ids}
        src = _sqlite3.connect(str(history_db_path), timeout=30)
        dst = self._connect()
        added = 0
        try:
            marks = {
                int(r["chat_id"]): int(r["last_date"] or 0)
                for r in dst.execute("SELECT chat_id, last_date FROM import_marks").fetchall()
            }
            total_examples = int(dst.execute("SELECT COUNT(*) FROM owner_examples").fetchone()[0])
            fresh = not marks and total_examples == 0
            if not marks and not fresh:
                # DB lama sudah pernah impor penuh: mulai dari posisi terakhir
                # history tanpa memindai ulang seluruh arsip.
                try:
                    rows = src.execute(
                        "SELECT chat_id, MAX(date) FROM messages GROUP BY chat_id"
                    ).fetchall()
                except Exception:
                    rows = []
                for cid, max_date in rows:
                    cid = int(cid or 0)
                    if cid not in allowed:
                        continue
                    md = int(max_date or 0)
                    marks[cid] = md
                    dst.execute(
                        "INSERT OR REPLACE INTO import_marks(chat_id, last_date, updated_at) VALUES(?,?,?)",
                        (cid, md, _now(None)),
                    )
                dst.commit()

            auto_by_id: set[tuple[int, int]] = set()
            auto_by_text: list[tuple[int, str, float]] = []
            for ar in dst.execute("SELECT chat_id, message_id, text, sent_at FROM auto_replies").fetchall():
                acid = int(ar["chat_id"] or 0)
                amid = int(ar["message_id"] or 0)
                if amid > 0:
                    auto_by_id.add((acid, amid))
                auto_by_text.append((acid, " ".join(str(ar["text"] or "").split()).lower(), float(ar["sent_at"] or 0)))

            if fresh:
                try:
                    chat_rows = [int(r[0]) for r in src.execute("SELECT DISTINCT chat_id FROM messages").fetchall()]
                except Exception:
                    chat_rows = sorted(allowed)
                target_ids = [cid for cid in chat_rows if cid in allowed]
            else:
                target_ids = sorted(allowed)

            for cid in target_ids:
                old_mark = int(marks.get(int(cid), 0) or 0)
                if fresh:
                    cur_rows = src.execute(
                        "SELECT message_id, date, is_outgoing, text FROM messages "
                        "WHERE chat_id=? AND text != '' ORDER BY date, message_id",
                        (int(cid),),
                    )
                else:
                    since = max(0, old_mark - 3600)
                    cur_rows = src.execute(
                        "SELECT message_id, date, is_outgoing, text FROM messages "
                        "WHERE chat_id=? AND date >= ? AND text != '' ORDER BY date, message_id",
                        (int(cid), since),
                    )
                pending: list[str] = []
                pairs: list[tuple[str, str, float]] = []
                max_date = old_mark
                for _mid, date, is_out, text in cur_rows:
                    try:
                        ts = float(date or 0)
                    except (TypeError, ValueError):
                        ts = 0.0
                    if int(ts) > max_date:
                        max_date = int(ts)
                    txt = str(text or "").strip()
                    if not txt:
                        continue
                    if int(is_out or 0) == 1:
                        mid = int(_mid or 0)
                        norm_txt = " ".join(txt.split()).lower()
                        is_auto = (cid, mid) in auto_by_id if mid > 0 else False
                        if not is_auto:
                            is_auto = any(
                                acid == cid and atext == norm_txt and abs(ts - ats) <= 20.0
                                for acid, atext, ats in auto_by_text
                            )
                        if is_auto:
                            pending = []
                            continue
                        if pending:
                            question = "\n".join(pending[-3:]).strip()
                            if question and len(txt) >= 2 and engine.is_informative_example(txt):
                                pairs.append((question, txt, ts))
                            pending = []
                    else:
                        pending.append(txt)
                        if len(pending) > 5:
                            del pending[:-5]
                if pairs or max_date != old_mark:
                    aud = "reseller" if int(cid) in reseller else ("group" if int(cid) < 0 else "retail")
                    with self._lock:
                        for q, a, ts in pairs[-int(max_pairs_per_chat):]:
                            cur = dst.execute(
                                "INSERT OR IGNORE INTO owner_examples(chat_id, audience, question, answer, created_at) VALUES(?,?,?,?,?)",
                                (int(cid), aud, q[:1200], a[:1200], ts or _now(None)),
                            )
                            added += cur.rowcount
                        dst.execute(
                            "INSERT OR REPLACE INTO import_marks(chat_id, last_date, updated_at) VALUES(?,?,?)",
                            (int(cid), max_date, _now(None)),
                        )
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
        if not q or not a or not engine.is_informative_example(a):
            return False
        if engine.has_prompt_injection(q) or engine.has_prompt_injection(a):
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
        q = " ".join(str(query or "").lower().split())
        rows = self.reseller_examples(500)
        scored = []
        for row in rows:
            candidate = " ".join(str(row.get("question") or "").lower().split())
            if not candidate or not engine.is_informative_example(str(row.get("answer") or "")):
                continue
            if engine.has_prompt_injection(str(row.get("question") or "")) or engine.has_prompt_injection(str(row.get("answer") or "")):
                continue
            ratio = _example_match_score(q, candidate)
            if ratio >= 0.42:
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
