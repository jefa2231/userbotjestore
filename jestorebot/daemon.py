"""Daemon auto-reply JeStore berbasis Telethon user session.

Fitur:
- membalas private chat (semua) + 2 grup JeStore yang diizinkan saja
- debounce pesan beruntun supaya dijawab sekali
- `/disapprove` (dari akun owner) menjeda auto-reply sampai 10 menit tanpa
  aktivitas keluar/masuk di chat tersebut; aktivitas berikutnya melanjutkan
- draft ragu dikirim ke grup approval dengan tombol Approve/Reject/Edit
- belajar (export + learn) tiap jam dari chat yang diizinkan
- AI memakai server OpenCode terisolasi milik bot
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import logging.handlers
import time
from pathlib import Path

from . import approval as approval_mod
from . import catalog as catalog_mod
from . import config as cfgmod
from . import engine, faq
from .ai import OpenCodeAI
from .store import StateStore

_GUARD_REASONS = {
    "price_guard", "reply_payment_pii_guard", "reply_profanity_guard",
    "ai_disclosure_leak", "reply_too_long", "empty_reply",
}


def setup_logging(data_dir: Path) -> None:
    log_dir = Path(data_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("jestorebot")
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.handlers.RotatingFileHandler(
        log_dir / "daemon.log", maxBytes=2_000_000, backupCount=4, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


def _display_name(entity) -> str:
    if entity is None:
        return ""
    title = getattr(entity, "title", None)
    if title:
        return str(title)
    first = str(getattr(entity, "first_name", "") or "")
    last = str(getattr(entity, "last_name", "") or "")
    name = (first + " " + last).strip()
    if name:
        return name
    username = getattr(entity, "username", None)
    if username:
        return "@" + str(username)
    return str(getattr(entity, "id", "") or "")


class AutoReplyDaemon:
    def __init__(
        self,
        data_dir: Path | None = None,
        memory_path: Path | None = None,
        client=None,
        ai=None,
        approval_service=None,
        store: StateStore | None = None,
        debounce_sec: float | None = None,
        learn_interval_sec: float | None = None,
        confidence_threshold: float | None = None,
    ):
        self.data_dir = Path(data_dir) if data_dir else cfgmod.default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.memory_path = Path(memory_path) if memory_path else cfgmod.default_memory_path()
        self.store = store or StateStore(self.data_dir / "state.sqlite3")
        self.client = client
        self._own_client = client is None
        self.ai = ai if ai is not None else OpenCodeAI(self.data_dir, on_event=self._on_ai_event)
        self.approval_service = approval_service
        self.debounce_sec = float(debounce_sec if debounce_sec is not None else cfgmod.DEBOUNCE_SEC)
        self.learn_interval_sec = float(learn_interval_sec if learn_interval_sec is not None else cfgmod.LEARN_INTERVAL_SEC)
        self.confidence_threshold = float(
            confidence_threshold if confidence_threshold is not None else cfgmod.CONFIDENCE_THRESHOLD
        )
        self.stop_event = asyncio.Event()
        self._buffers: dict[int, dict] = {}
        self._chat_locks: dict[int, asyncio.Lock] = {}
        self._last_incoming: dict[int, list[dict]] = {}
        self._auto_sent: dict[int, tuple[str, float]] = {}
        self._tasks: list[asyncio.Task] = []
        self.log = logging.getLogger("jestorebot.daemon").info

    # --- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        setup_logging(self.data_dir)
        if self._own_client:
            await self._connect_userbot()
        if self.approval_service is None:
            self.approval_service = self._build_approval_service()
        if self.approval_service is not None:
            self._tasks.append(asyncio.create_task(self.approval_service.poll_forever(self.stop_event)))
        self._tasks.append(asyncio.create_task(self._heartbeat_loop()))
        self._tasks.append(asyncio.create_task(self._maintenance_loop()))
        self._tasks.append(asyncio.create_task(self._hourly_learn_loop()))
        try:
            await self._harvest_reseller_examples()
        except Exception as exc:
            self.log(f"harvest reseller awal gagal: {type(exc).__name__}: {str(exc)[:120]}")
        try:
            await self._import_history_examples()
        except Exception as exc:
            self.log(f"import owner examples gagal: {type(exc).__name__}: {str(exc)[:120]}")
        self.log(
            f"daemon siap: data={self.data_dir} approval={'on' if self.approval_service else 'off'} "
            f"grup={sorted(cfgmod.ALLOWED_GROUP_IDS)}"
        )
        try:
            await self.stop_event.wait()
        finally:
            await self.shutdown()

    async def _connect_userbot(self):
        from telethon import TelegramClient, events
        from . import telegram_userbot as ub

        cfg = ub._require_config(self.data_dir)
        client = TelegramClient(
            str(self.data_dir / ub._SESSION_NAME),
            int(cfg["api_id"]),
            cfg["api_hash"],
        )
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            raise RuntimeError(
                "Sesi userbot belum login. Jalankan `python -m jestorebot login` dulu."
            )
        client.add_event_handler(self._on_new_message, events.NewMessage())
        self.client = client
        self.log("userbot connected")

    def _build_approval_service(self):
        info = cfgmod.load_approval_bot(self.data_dir)
        token = str(info.get("token") or "").strip()
        if not token:
            self.log("token bot approval tidak ada; draft ragu akan tersimpan pending tanpa tombol")
            return None
        try:
            api = approval_mod.BotAPI(token)
        except Exception as exc:
            self.log(f"bot approval tidak valid: {exc}")
            return None
        return approval_mod.ApprovalService(
            api,
            self.store,
            self._send_to_chat,
            chat_id=cfgmod.APPROVAL_GROUP_ID,
            logger=lambda msg: self.log(str(msg)),
            rewrite_reply=self._rewrite_owner_correction,
            suggest_reply=self._suggest_reply_for_approval,
        )

    async def _rewrite_owner_correction(self, approval: dict, owner_text: str) -> str:
        """Rapikan koreksi mentah owner jadi balasan customer yang natural.

        Dipakai saat owner memakai tombol Edit lalu reply pesan approval.
        Teks owner = sumber fakta yang wajib dipertahankan; AI hanya merapikan
        gaya/kalimatnya mengikuti gaya owner dan fakta bisnis terbaru.
        """
        question = str(approval.get("question") or "").strip()
        lang = str(approval.get("language") or "id")
        memory = self._read_memory()
        catalog = catalog_mod.load_catalog(self.data_dir)
        base = engine.build_system_prompt(
            lang, memory, catalog=catalog, is_private=bool(int(approval.get("chat_id") or 0) > 0)
        )
        user = (
            f"Chat: {approval.get('chat_title') or approval.get('chat_id')}\n"
            f"Pesan customer:\n{question}\n\n"
            f"Koreksi/fakta dari owner (WAJIB jadi sumber utama, jangan diubah angkanya):\n{owner_text}\n\n"
            "Tulis ULANG koreksi owner itu menjadi satu balasan customer yang siap kirim: "
            "singkat, natural, gaya owner (huruf kecil, santai, campur istilah secukupnya), "
            "JANGAN menyalin mentah kata-per-kata kalimat owner dan JANGAN menyebut 'owner' atau 'koreksi'. "
            "Semua angka, harga, tanggal, dan syarat harus tetap akurat sesuai teks owner. "
            "Jawab HANYA JSON {\"confidence\": 1.0, \"reply\": \"...\", \"reason\": \"polish\"}."
        )
        raw = self.ai.generate(base + "\n\n" + user)
        if inspect.isawaitable(raw):
            raw = await raw
        parsed = engine.parse_ai_output(str(raw))
        reply = engine.clean_reply(str(parsed.get("reply") or ""))
        if not reply:
            raise RuntimeError("AI mengembalikan balasan kosong")
        if not engine.owner_facts_preserved(owner_text, reply):
            self.log("rewrite koreksi owner mengubah angka/link; pakai teks owner asli")
            return engine.clean_reply(owner_text)
        return reply

    async def _suggest_reply_for_approval(self, approval: dict) -> str:
        """Buat alternatif balasan yang lebih baik untuk kartu approval.

        Saran hanya ditampilkan di kartu dan tidak dikirim ke customer sampai
        owner menekan tombol Pakai Saran.
        """
        question = str(approval.get("question") or "").strip()
        original = str(approval.get("original_text") or "").strip()
        draft = str(approval.get("draft") or "").strip()
        reason = str(approval.get("reason") or "").strip()
        lang = str(approval.get("language") or "id")
        memory = self._read_memory()
        catalog = catalog_mod.load_catalog(self.data_dir)
        base = engine.build_system_prompt(
            lang, memory, catalog=catalog, is_private=bool(int(approval.get("chat_id") or 0) > 0)
        )
        user = (
            f"Chat: {approval.get('chat_title') or approval.get('chat_id')}\n"
            f"Pesan customer:\n{question}\n"
            + (f"\nTeks asli:\n{original}\n" if original and original != question else "")
            + f"\nDraft sekarang (mungkin kurang tepat):\n{draft}\n"
            f"\nAlasan ragu: {reason or '-'}\n\n"
            "Buat 1 saran balasan customer yang lebih baik dan siap kirim. "
            "Ikuti fakta bisnis terbaru di system prompt; jangan mengarang harga, "
            "fitur, garansi, atau promo di luar fakta itu. Singkat, natural, "
            "gaya owner (huruf kecil, santai, campur istilah secukupnya), "
            "jangan menyebut 'owner', 'draft', atau 'saran'. "
            "Jawab HANYA JSON {\"confidence\": 1.0, \"reply\": \"...\", \"reason\": \"saran\"}."
        )
        raw = self.ai.generate(base + "\n\n" + user)
        if inspect.isawaitable(raw):
            raw = await raw
        parsed = engine.parse_ai_output(str(raw))
        reply = engine.clean_reply(str(parsed.get("reply") or ""))
        if not reply:
            raise RuntimeError("AI mengembalikan saran kosong")
        guard = engine.reply_guard_reason(reply, catalog_mod.price_values(catalog))
        if guard:
            raise RuntimeError(f"saran ditolak guard: {guard}")
        return reply

    async def shutdown(self) -> None:
        self.stop_event.set()
        for buf in list(self._buffers.values()):
            task = buf.get("task")
            if task and not task.done():
                task.cancel()
        self._buffers.clear()
        for task in self._tasks:
            if not task.done() and task is not asyncio.current_task():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._own_client and self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:
                pass
            self.client = None
        try:
            self.ai.stop()
        except Exception:
            pass

    # --- event handling ---------------------------------------------------
    def _is_target_chat(self, chat_id: int, is_private: bool) -> bool:
        return engine.is_allowed_chat(chat_id, is_private)

    async def _on_new_message(self, event) -> None:
        try:
            await self._handle_event(event)
        except Exception as exc:
            self.log(f"handler error: {type(exc).__name__}: {exc}")

    def _on_ai_event(self, kind: str, value: float) -> None:
        try:
            self.store.record_event(str(kind or "ai_event"), 0, f"wait={float(value):.0f}s")
        except Exception:
            pass

    @staticmethod
    def _media_kind(event, msg_obj=None) -> str:
        objs = [obj for obj in (event, msg_obj) if obj is not None]
        if not objs:
            return ""
        # Telethon mengekspos stiker sebagai document juga, jadi cek sticker
        # sebelum document supaya stiker tidak dianggap bukti transfer.
        for attr in ("sticker", "photo", "document"):
            if any(getattr(obj, attr, None) for obj in objs):
                return attr
        for attr in ("voice", "video_note", "video", "audio"):
            if any(getattr(obj, attr, None) for obj in objs):
                return attr
        if any(getattr(obj, "media", None) for obj in objs):
            return "media"
        return ""

    @staticmethod
    def _reply_target_id(event) -> int:
        rid = getattr(event, "reply_to_msg_id", 0) or 0
        if not rid:
            rt = getattr(event, "reply_to", None)
            if rt is not None:
                rid = getattr(rt, "reply_to_msg_id", 0) or 0
        try:
            return int(rid or 0)
        except (TypeError, ValueError):
            return 0

    async def _handle_event(self, event) -> None:
        chat_id = int(getattr(event, "chat_id", 0) or 0)
        is_private = bool(getattr(event, "is_private", False))
        is_outgoing = bool(getattr(event, "out", False))
        msg_obj = getattr(event, "message", None)
        raw = getattr(event, "raw_text", None)
        if raw is None:
            raw = getattr(msg_obj, "message", None) if msg_obj is not None else ""
        text = str(raw or "").strip()
        media_kind = self._media_kind(event, msg_obj)
        has_media = bool(media_kind)

        # Hanya private chat (user) dan 2 grup yang diizinkan.
        if not self._is_target_chat(chat_id, is_private):
            return
        if not text and not has_media:
            return

        sender = None
        try:
            sender = await event.get_sender()
        except Exception:
            sender = None
        sender_is_bot = bool(getattr(sender, "bot", False))
        sender_id = int(getattr(event, "sender_id", 0) or 0)
        if sender_id == cfgmod.OWNER_USER_ID and not is_outgoing:
            return

        if is_outgoing:
            if text:
                await self._handle_outgoing(event, chat_id, is_private, text)
            return

        if sender_is_bot:
            return
        if text and engine.is_disapprove_command(text):
            return

        now = time.time()
        # Aktivitas masuk saat pause memperpanjang timer 10 menit.
        if self.store.is_paused(chat_id, now):
            self.log(f"paused chat={chat_id} incoming ignored")
            return
        msg_id = int(getattr(event, "id", 0) or getattr(msg_obj, "id", 0) or 0)
        if msg_id and not self.store.mark_processed(chat_id, msg_id, now):
            return

        if not text and has_media and media_kind in ("photo", "document"):
            text = "[media/bukti transfer]"
            raw = text

        chat = None
        try:
            chat = await event.get_chat()
        except Exception:
            chat = None
        title = _display_name(chat) or _display_name(sender) or str(chat_id)
        buf = self._buffers.get(chat_id)
        if buf is None:
            buf = {
                "texts": [], "raw_texts": [], "ids": [], "title": title,
                "is_private": is_private, "username": "", "task": None,
                "media": False, "media_kind": "", "reply_to_msg_id": 0, "reply_to_bot": False,
            }
            self._buffers[chat_id] = buf
        buf["texts"].append(text)
        buf["raw_texts"].append(str(raw or ""))
        buf["title"] = title or buf["title"]
        buf["username"] = str(getattr(chat, "username", "") or "")
        if has_media:
            buf["media"] = True
            prev_kind = str(buf.get("media_kind") or "")
            if prev_kind not in ("photo", "document"):
                buf["media_kind"] = media_kind
        reply_to_id = self._reply_target_id(event)
        if reply_to_id:
            buf["reply_to_msg_id"] = reply_to_id
            buf["reply_to_bot"] = True
        pending = self._last_incoming.setdefault(chat_id, [])
        pending.append({"text": text, "ts": now, "msg_id": msg_id})
        if len(pending) > 20:
            del pending[:-20]
        if msg_id:
            buf["ids"].append(msg_id)
        # Satu-satunya pause auto-reply adalah command /disapprove.
        old_task = buf.get("task")
        if old_task and not old_task.done():
            old_task.cancel()
        buf["task"] = asyncio.create_task(self._debounced_flush(chat_id))

    async def _handle_outgoing(self, event, chat_id: int, is_private: bool, text: str) -> None:
        now = time.time()
        if is_private and engine.is_disapprove_command(text):
            self.store.pause_chat(chat_id, now)
            buf = self._buffers.pop(chat_id, None)
            if buf:
                task = buf.get("task")
                if task and not task.done():
                    task.cancel()
            try:
                await event.delete()
            except Exception:
                pass
            self.log(f"chat={chat_id} dijeda /disapprove selama {int(cfgmod.DISAPPROVE_TIMEOUT_SEC)}s aktivitas")
            return
        # Aktivitas keluar juga memperpanjang jeda.
        self.store.touch_chat(chat_id, now)
        auto = self._auto_sent.get(chat_id)
        msg_id = int(getattr(event, "id", 0) or getattr(getattr(event, "message", None), "id", 0) or 0)
        is_auto = bool(auto and auto[0] == text.strip() and now - auto[1] < 180)
        if not is_auto and self.store.is_auto_reply(chat_id, msg_id, text, now):
            is_auto = True
        if is_auto:
            return
        if not text.strip() or engine.is_disapprove_command(text) or not self._is_target_chat(chat_id, is_private):
            return

        # Owner membalas manual: kartu approval pending di chat ini ditutup.
        closed = None
        close_fn = getattr(self.approval_service, "close_pending_for_chat", None) if self.approval_service is not None else None
        if close_fn is not None:
            try:
                closed = await close_fn(chat_id, now)
            except Exception as exc:
                self.log(f"tutup approval pending gagal chat={chat_id}: {type(exc).__name__}")
                closed = None
        if close_fn is None and hasattr(self.store, "supersede_pending_approvals"):
            try:
                closed = self.store.supersede_pending_approvals(chat_id, now)
            except Exception:
                closed = None
        if closed:
            self.log(f"approval pending ditutup karena owner balas manual chat={chat_id} jumlah={len(closed)}")

        # Pairing owner reply: utamakan reply_to yang eksplisit; kalau tidak,
        # hanya pesan masuk yang belum dijawab dalam jendela singkat.
        window = float(cfgmod.OWNER_LEARN_WINDOW_SEC)
        raw_entries = self._last_incoming.get(chat_id, []) or []
        entries: list[dict] = []
        for item in raw_entries:
            if isinstance(item, dict):
                entries.append(item)
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                entries.append({"text": str(item[0]), "ts": float(item[1]), "msg_id": 0})
            else:
                entries.append({"text": str(item), "ts": now, "msg_id": 0})
        reply_to_id = self._reply_target_id(event)
        chosen: list[dict] = []
        remaining: list[dict] = []
        if reply_to_id:
            for entry in entries:
                if not chosen and int(entry.get("msg_id") or 0) == reply_to_id:
                    chosen.append(entry)
                else:
                    remaining.append(entry)
        else:
            for entry in entries:
                ts = float(entry.get("ts") or 0)
                if now - ts <= window:
                    chosen.append(entry)
        remaining = [e for e in remaining if now - float(e.get("ts") or 0) <= window]
        if remaining:
            self._last_incoming[chat_id] = remaining
        else:
            self._last_incoming.pop(chat_id, None)
        if not chosen:
            return
        question = "\n".join(
            str(e.get("text") or "").strip() for e in chosen if str(e.get("text") or "").strip()
        ).strip()
        if not question:
            return
        reseller_chat = engine.is_reseller(chat_id)
        audience = "reseller" if reseller_chat else ("group" if chat_id < 0 else "retail")
        if self.store.add_owner_example(chat_id, question, text.strip(), audience, now):
            self.log(f"contoh balasan owner disimpan chat={chat_id} audience={audience}")
        if reseller_chat:
            self.store.add_reseller_example(chat_id, question, text.strip(), now)

    async def _debounced_flush(self, chat_id: int) -> None:
        try:
            await asyncio.sleep(max(0.0, self.debounce_sec))
        except asyncio.CancelledError:
            return
        lock = self._chat_locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            try:
                await self._flush_chat(chat_id)
            except Exception as exc:
                self.log(f"flush chat={chat_id} error: {type(exc).__name__}: {exc}")

    async def _flush_chat(self, chat_id: int) -> None:
        buf = self._buffers.pop(chat_id, None)
        if not buf:
            return
        if self.store.pause_status(chat_id) is not None:
            self.log(f"chat={chat_id} masih dijeda; draft dibatalkan")
            return
        texts = [t for t in buf["texts"] if str(t).strip()]
        if not texts:
            return
        question = "\n".join(texts).strip()
        media_kind = str(buf.get("media_kind") or "")
        media = bool(buf.get("media")) and media_kind in ("photo", "document")
        proof_text = "" if (media and question.strip() == "[media/bukti transfer]") else question
        payment_proof = engine.is_payment_proof(proof_text)
        title = str(buf.get("title") or chat_id)
        username = str(buf.get("username") or "")
        reseller_chat = engine.is_reseller(chat_id, username=username, title=title)
        lang = engine.detect_language(question)

        reply_to_bot = bool(buf.get("reply_to_bot") or buf.get("reply_to_msg_id"))
        # Pre-filter grup sebelum AI: hemat kuota dan hindari approval banter.
        if chat_id < 0 and not engine.is_relevant_group_message(
            question, reply_to_bot=reply_to_bot
        ):
            self.log(f"grup chat={chat_id} pesan tidak relevan dilewati")
            try:
                self.store.record_event("group_filtered", chat_id, question[:80])
            except Exception:
                pass
            return

        # Spam/obrolan kosong yang jelas tidak perlu AI/approval. Bukti transfer,
        # media, dan chat reseller tetap melewati jalur approval seperti biasa.
        if not (reseller_chat or payment_proof or media or reply_to_bot):
            spam_code = engine.obvious_spam_reason(question)
            if spam_code:
                self.log(f"spam/off-topic dilewati chat={chat_id} reason={spam_code}")
                try:
                    self.store.record_event("spam_filtered", chat_id, spam_code, reason_code=spam_code)
                except Exception:
                    pass
                return

        catalog_mod.ensure_catalog(self.data_dir)
        catalog = catalog_mod.load_catalog(self.data_dir)
        msg_ids = [int(x) for x in (buf.get("ids") or []) if x]
        last_mid = msg_ids[-1] if msg_ids else None

        # FAQ deterministik dulu; AI hanya untuk pertanyaan campuran/ambigu.
        strict_key = None
        if not (reseller_chat or payment_proof or media):
            strict_key = faq.match_faq_strict(question)
        if strict_key:
            answer = faq.fallback_answer(strict_key, lang, catalog=catalog)
            if answer:
                await self._send_to_chat(chat_id, answer, reply_to=last_mid)
                try:
                    self.store.record_event("auto_send", chat_id, f"faq_deterministic:{strict_key}")
                except Exception:
                    pass
                self.log(f"faq deterministik terkirim chat={chat_id} key={strict_key} lang={lang} reply_to={last_mid}")
                return

        faq_key = None if reseller_chat else faq.match_faq(question)
        ai_error = False
        draft: dict
        if media:
            # Foto/dokumen (bukti transfer) selalu ke owner, tidak pernah auto-send.
            draft = {
                "reply": engine.media_hold(lang),
                "confidence": 0.0,
                "reason": "payment_proof_media_check",
                "should_reply": True,
                "lang": lang,
            }
            self.log(f"media masuk chat={chat_id} kind={media_kind}; draft ditahan untuk owner")
        else:
            context = await self._recent_context(chat_id)
            memory = self._read_memory()
            corrections = self.store.recent_corrections(20)
            reason_corrections = self.store.recent_reason_corrections(12)
            reseller_examples = self.store.similar_reseller_examples(question, limit=8) if reseller_chat else None
            reseller_no_example = bool(reseller_chat and not reseller_examples)
            audience = "reseller" if reseller_chat else ("group" if chat_id < 0 else "retail")
            owner_examples = self.store.similar_owner_examples(audience, question, limit=6, chat_id=chat_id) if not reseller_chat else None
            system = engine.build_system_prompt(lang, memory, catalog=catalog, is_private=(chat_id > 0))
            user = engine.build_user_prompt(
                question, lang=lang, context_lines=context, chat_title=title, corrections=corrections,
                reason_corrections=reason_corrections,
                reseller_examples=reseller_examples, owner_examples=owner_examples,
            )
            if reseller_chat:
                user = (
                    "CATATAN: Chat ini RESELLER JeStore (bukan customer retail). Dia biasa lapor ada pembeli lewat dia "
                    "atau mau setoran/transfer ke owner. Ikuti contoh balasan owner sebelumnya kalau pesannya mirip; "
                    "kalau belum ada contoh/masih ragu, confidence rendah. Jangan kasih harga retail/QRIS. "
                    "Kalau dia kirim bukti transfer/setoran, jangan auto-send; tulis draft singkat minta konfirmasi paket/detail, sistem arahkan ke approval owner.\n\n" + user
                )
            prompt = system + "\n\n" + user
            try:
                raw = self.ai.generate(prompt)
                if inspect.isawaitable(raw):
                    raw = await raw
                draft = engine.parse_ai_output(str(raw))
                draft["lang"] = lang
            except Exception as exc:
                ai_error = True
                self.log(f"AI error chat={chat_id}: {type(exc).__name__}: {str(exc)[:160]}")
                draft = {
                    "reply": engine.learned_fallback_draft(lang, owner_examples, catalog=catalog),
                    "confidence": 0.0, "reason": "ai_unavailable", "lang": lang,
                }

        reseller_examples = None
        reseller_no_example = bool(reseller_chat and not self.store.similar_reseller_examples(question, limit=8))
        force_reseller = bool(reseller_chat and draft.get("should_reply") is not False)
        if payment_proof:
            force_reason = "payment_proof_owner_check"
        elif media:
            force_reason = "payment_proof_media_check"
        elif force_reseller:
            force_reason = "reseller_no_example_check" if reseller_no_example else "reseller_owner_check"
        else:
            force_reason = None
        force_approval = bool(payment_proof or media or force_reseller)
        decision = engine.route_draft(
            draft,
            faq_key=faq_key,
            threshold=self.confidence_threshold,
            max_chars=cfgmod.MAX_REPLY_CHARS,
            ai_error=ai_error,
            force_approval=force_approval,
            force_reason=force_reason,
            catalog=catalog,
        )
        reason_code = str(decision.get("reason_code") or decision.get("reason") or "unknown")[:80]
        reason_detail = str(decision.get("reason_detail") or "")[:300]
        if decision["route"] == "ignore":
            try:
                self.store.record_event(
                    "reply_ignored", chat_id, reason_code,
                    reason_code=reason_code, reason_detail=reason_detail,
                )
            except Exception:
                pass
            self.log(f"diabaikan (tidak relevan) chat={chat_id} reason={reason_code}")
            return
        if decision["route"] == "send":
            await self._send_to_chat(chat_id, decision["text"], reply_to=last_mid)
            try:
                self.store.record_event(
                    "auto_send", chat_id, reason_code,
                    reason_code=reason_code, reason_detail=reason_detail,
                )
            except Exception:
                pass
            self.log(f"auto-reply terkirim chat={chat_id} lang={lang} conf={decision.get('confidence', 0):.2f} reply_to={last_mid}")
            return

        original_text = "\n".join(str(x) for x in (buf.get("raw_texts") or [])) or question
        source_link = approval_mod.build_chat_link(chat_id, last_mid, username=str(buf.get("username") or ""))
        reason_str = reason_code
        draft_text = str(decision.get("text") or "")
        conf = float(decision.get("confidence") or 0.0)
        pending = []
        try:
            pending = self.store.pending_approvals_for_chat(chat_id)
        except Exception:
            pending = []
        if pending:
            existing = pending[-1]
            now = time.time()
            for old in pending[:-1]:
                try:
                    self.store.update_approval(
                        old["id"], status="superseded", decided_at=now, awaiting_edit=0, awaiting_reason=0
                    )
                except Exception:
                    pass
            self.store.update_approval(
                existing["id"],
                chat_title=title,
                question=question,
                draft=draft_text,
                language=lang,
                confidence=conf,
                reason=reason_str,
                reason_code=reason_code,
                reason_detail=reason_detail,
                source_link=source_link,
                original_text=original_text,
                msg_ids=",".join(str(x) for x in msg_ids),
                reply_to_msg_id=last_mid,
                suggested_text="",
                awaiting_edit=0,
                awaiting_reason=0,
            )
            if reason_code in _GUARD_REASONS:
                try:
                    self.store.record_event(
                        "guard_hit", chat_id, reason_code,
                        reason_code=reason_code, reason_detail=reason_detail,
                    )
                except Exception:
                    pass
            try:
                self.store.record_event(
                    "approval_update", chat_id, reason_code,
                    reason_code=reason_code, reason_detail=reason_detail,
                )
            except Exception:
                pass
            self.log(f"approval diperbarui id={existing['id']} chat={chat_id} reason={reason_code}")
            if self.approval_service is not None:
                refresh = getattr(self.approval_service, "refresh_card", None)
                try:
                    if refresh is not None:
                        await refresh(existing["id"], footer="🔄 Pesan baru — draft diperbarui.")
                    elif not existing.get("tg_message_id"):
                        await self.approval_service.send_request(existing["id"])
                except Exception as exc:
                    self.log(f"approval refresh id={existing['id']} gagal: {type(exc).__name__}: {str(exc)[:160]}")
            return

        record = self.store.create_approval(
            chat_id=chat_id,
            chat_title=title,
            question=question,
            draft=draft_text,
            language=lang,
            confidence=conf,
            reason=reason_str,
            reason_code=reason_code,
            reason_detail=reason_detail,
            source_link=source_link,
            original_text=original_text,
            msg_ids=",".join(str(x) for x in msg_ids),
            reply_to_msg_id=last_mid,
        )
        if reason_code in _GUARD_REASONS:
            try:
                self.store.record_event(
                    "guard_hit", chat_id, reason_code,
                    reason_code=reason_code, reason_detail=reason_detail,
                )
            except Exception:
                pass
        try:
            self.store.record_event(
                "approval_create", chat_id, reason_code,
                reason_code=reason_code, reason_detail=reason_detail,
            )
        except Exception:
            pass
        self.log(f"approval dibuat id={record['id']} chat={chat_id} reason={record['reason']}")
        if self.approval_service is not None:
            try:
                await self.approval_service.send_request(record["id"])
            except Exception as exc:
                self.log(f"approval request id={record['id']} gagal dikirim: {type(exc).__name__}: {str(exc)[:160]}")

    async def _send_to_chat(self, chat_id: int, text: str, reply_to: int | None = None) -> None:
        if self.client is None:
            raise RuntimeError("Client userbot belum terhubung")
        kwargs = {}
        if reply_to:
            kwargs["reply_to"] = int(reply_to)
        sent = await self.client.send_message(int(chat_id), str(text), **kwargs)
        sent_id = getattr(sent, "id", 0) or 0
        now = time.time()
        self._auto_sent[int(chat_id)] = (str(text).strip(), now)
        try:
            self.store.record_auto_reply(int(chat_id), sent_id, str(text), now)
        except Exception:
            pass

    async def _recent_context(self, chat_id: int, limit: int = 10) -> list[str]:
        if self.client is None:
            return []
        try:
            entity = await self.client.get_entity(int(chat_id))
            messages = await self.client.get_messages(entity, limit=int(limit))
            lines: list[str] = []
            for m in reversed(list(messages or [])):
                line = engine.format_context_line(bool(getattr(m, "out", False)), getattr(m, "message", "") or "")
                if line:
                    lines.append(line)
            return lines[-limit:]
        except Exception:
            return []

    def _read_memory(self) -> str:
        try:
            raw = self.memory_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""
        return engine.sanitize_memory(raw)

    # --- periodic tasks ---------------------------------------------------
    async def _heartbeat_loop(self) -> None:
        hb = self.data_dir / cfgmod.HEARTBEAT_FILE
        interval = max(1.0, float(cfgmod.HEARTBEAT_INTERVAL_SEC))
        while not self.stop_event.is_set():
            try:
                hb.write_text(f"{time.time():.3f}\n", encoding="utf-8")
            except OSError:
                pass
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass

    async def _maybe_daily_summary(self, now: float | None = None) -> dict | None:
        ts = float(now if now is not None else time.time())
        try:
            last = float(self.store.get_meta("last_daily_summary", "0") or 0)
        except Exception:
            last = 0.0
        interval = max(1.0, float(cfgmod.DAILY_SUMMARY_SEC))
        if last > 0 and ts - last < interval:
            return None
        try:
            summary = self.store.summary_since(ts - interval)
        except Exception:
            return None
        try:
            self.store.set_meta("last_daily_summary", f"{ts:.3f}")
        except Exception:
            pass
        self.log(
            f"ringkasan harian: events={summary.get('events', {})} "
            f"approvals={summary.get('approvals_by_status', {})} "
            f"reasons={summary.get('approval_reasons', {})}"
        )
        return summary

    async def _maybe_state_retention(self, now: float | None = None) -> dict | None:
        ts = float(now if now is not None else time.time())
        try:
            last = float(self.store.get_meta("last_state_retention", "0") or 0)
        except Exception:
            last = 0.0
        interval = max(1.0, float(cfgmod.DAILY_SUMMARY_SEC))
        if last > 0 and ts - last < interval:
            return None
        try:
            result = self.store.prune_state(
                events_retention_days=cfgmod.STATE_EVENTS_RETENTION_DAYS,
                approvals_retention_days=cfgmod.STATE_APPROVALS_RETENTION_DAYS,
                now=ts,
            )
        except Exception as exc:
            self.log(f"state retention error: {type(exc).__name__}")
            return None
        try:
            self.store.set_meta("last_state_retention", f"{ts:.3f}")
        except Exception:
            pass
        if result.get("events_deleted") or result.get("approvals_deleted"):
            self.log(
                f"retention state: events={result.get('events_deleted', 0)} "
                f"approvals={result.get('approvals_deleted', 0)}"
            )
        return result

    async def _maybe_history_retention(self, now: float | None = None) -> dict | None:
        from . import telegram_userbot as ub

        ts = float(now if now is not None else time.time())
        try:
            last = float(self.store.get_meta("last_history_retention", "0") or 0)
        except Exception:
            last = 0.0
        interval = max(1.0, float(cfgmod.DAILY_SUMMARY_SEC))
        if last > 0 and ts - last < interval:
            return None
        db_path = self.data_dir / ub._DB_NAME
        if not db_path.exists():
            return None
        try:
            result = await asyncio.to_thread(
                ub.prune_history_db,
                db_path,
                cfgmod.HISTORY_RETENTION_DAYS,
                vacuum=False,
                dry_run=False,
                now=ts,
                backup=True,
                backup_dir=self.data_dir / "backups",
                backup_keep=cfgmod.HISTORY_BACKUP_KEEP,
            )
        except Exception as exc:
            self.log(f"history retention error: {type(exc).__name__}: {str(exc)[:120]}")
            return None
        try:
            self.store.set_meta("last_history_retention", f"{ts:.3f}")
        except Exception:
            pass
        if result.get("messages_to_delete") or result.get("qa_pairs_to_delete"):
            self.log(
                f"retention history: messages={result.get('messages_to_delete', 0)} "
                f"qa_pairs={result.get('qa_pairs_to_delete', 0)} "
                f"size_mb={result.get('size_after', 0) / (1024 * 1024):.1f}"
            )
        return result

    async def _maintenance_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=60.0)
                break
            except asyncio.TimeoutError:
                pass
            if self.approval_service is not None:
                expire = getattr(self.approval_service, "expire_old_pending", None)
                if expire is not None:
                    try:
                        await expire()
                    except Exception as exc:
                        self.log(f"expire pending error: {type(exc).__name__}")
                try:
                    await self.approval_service.resend_unsent()
                except Exception as exc:
                    self.log(f"resend pending error: {type(exc).__name__}")
            try:
                await self._maybe_daily_summary()
            except Exception as exc:
                self.log(f"daily summary error: {type(exc).__name__}")
            try:
                await self._maybe_state_retention()
            except Exception as exc:
                self.log(f"state retention loop error: {type(exc).__name__}")
            try:
                await self._maybe_history_retention()
            except Exception as exc:
                self.log(f"history retention loop error: {type(exc).__name__}")

    async def _hourly_learn_loop(self) -> None:
        interval = max(5.0, float(self.learn_interval_sec))
        while not self.stop_event.is_set():
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            try:
                await self.learn_now()
            except Exception as exc:
                self.log(f"hourly learn error: {type(exc).__name__}: {str(exc)[:160]}")

    async def learn_now(self) -> dict:
        """Export chat yang diizinkan lalu rebuild memori gaya & profile."""
        from . import telegram_userbot as ub

        if self.client is None:
            raise RuntimeError("Client userbot belum terhubung")
        allowed: set[int] = set(cfgmod.ALLOWED_GROUP_IDS)
        try:
            async for dialog in self.client.iter_dialogs():
                entity = getattr(dialog, "entity", None)
                if getattr(dialog, "is_user", False) and not bool(getattr(entity, "bot", False)):
                    cid = int(getattr(dialog, "id", 0) or 0)
                    if cid > 0:
                        allowed.add(cid)
        except Exception as exc:
            self.log(f"learn list dialogs gagal: {type(exc).__name__}")
        stats = await ub.sync_client(
            self.client,
            self.data_dir / ub._DB_NAME,
            include_bots=False,
            chat_ids=allowed,
        )
        harvested = await self._harvest_reseller_examples()
        imported = await self._import_history_examples()
        profile = ub.learn_from_db(
            self.data_dir / ub._DB_NAME,
            self.memory_path,
            self.data_dir / ub._PROFILE_NAME,
        )
        counts = profile.get("counts") or {}
        self.log(
            f"learn selesai: new_messages={stats.get('new_messages', 0)} "
            f"pairs={counts.get('qa_pairs', 0)} chats={counts.get('chats', 0)}"
        )
        return {"stats": stats, "profile": profile, "reseller_examples": harvested, "owner_examples_imported": imported}

    async def _import_history_examples(self) -> int:
        """Impor contoh balasan manual owner dari history.sqlite3 (semua chat yang diizinkan)."""
        history_db = self.data_dir / "history.sqlite3"
        if not history_db.exists():
            return 0
        # Hanya chat pribadi (cid > 0) + reseller; grup berisi obrolan bebas dan
        # kartu approval bot yang tidak layak jadi contoh balasan produk.
        allowed: set[int] = set(cfgmod.RESELLER_CHAT_IDS)
        try:
            import sqlite3 as _sq
            src = _sq.connect(str(history_db), timeout=10)
            try:
                for (cid,) in src.execute("SELECT DISTINCT chat_id FROM chats").fetchall():
                    cid_int = int(cid or 0)
                    if cid_int > 0:
                        allowed.add(cid_int)
            finally:
                src.close()
        except Exception:
            pass
        added = await asyncio.to_thread(
            self.store.import_history_examples, history_db, allowed, cfgmod.RESELLER_CHAT_IDS
        )
        if added:
            self.log(f"contoh balasan owner diimpor dari history: {added} (total {self.store.owner_example_count()})")
        return added

    async def _harvest_reseller_examples(self, limit_per_chat: int = 300) -> int:
        """Tarik riwayat chat reseller dan simpan pasangan pesan reseller -> balasan owner."""
        if self.client is None:
            return 0
        added = 0
        ids = set(getattr(cfgmod, "RESELLER_CHAT_IDS", set()) or set())
        try:
            async for dialog in self.client.iter_dialogs():
                entity = getattr(dialog, "entity", None)
                cid = int(getattr(dialog, "id", 0) or 0)
                uname = str(getattr(entity, "username", "") or "")
                if cid > 0 and engine.is_reseller(cid, username=uname, title=_display_name(entity)):
                    ids.add(cid)
        except Exception:
            pass
        for cid in ids:
            try:
                entity = await self.client.get_entity(int(cid))
                msgs = await self.client.get_messages(entity, limit=int(limit_per_chat))
                pending: list[str] = []
                for m in reversed(list(msgs or [])):
                    txt = str(getattr(m, "message", "") or "").strip()
                    if not txt:
                        continue
                    if bool(getattr(m, "out", False)):
                        raw_date = getattr(m, "date", None)
                        if raw_date is not None and hasattr(raw_date, "timestamp"):
                            msg_ts = float(raw_date.timestamp())
                        else:
                            try:
                                msg_ts = float(raw_date) if raw_date is not None else time.time()
                            except (TypeError, ValueError):
                                msg_ts = time.time()
                        if self.store.is_auto_reply(cid, int(getattr(m, "id", 0) or 0), txt, msg_ts):
                            continue
                        if pending:
                            if self.store.add_reseller_example(cid, "\n".join(pending), txt, msg_ts):
                                added += 1
                            pending = []
                    else:
                        pending.append(txt)
                        if len(pending) > 5:
                            del pending[:-5]
            except Exception as exc:
                self.log(f"harvest reseller {cid} gagal: {type(exc).__name__}")
        if added:
            self.log(f"contoh balasan reseller ditambah: {added}")
        return added
