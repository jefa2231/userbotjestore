"""Approval lewat bot Telegram terpisah (@jestore_approvals_bot).

Bot ini punya token sendiri sehingga getUpdates tidak bentrok dengan bridge
@jestorereply_bot. Pesan approval dikirim ke grup "Reply Bot" dengan tombol
inline: Approve / Reject / Edit Balasan / Edit Alasan. Edit dilakukan dengan
reply ke pesan approval.
"""
from __future__ import annotations

import asyncio
import inspect
import time
import urllib.error
import urllib.request

from . import config as cfgmod


class BotAPIError(RuntimeError):
    pass


class BotAPI:
    def __init__(self, token: str, base_url: str = "https://api.telegram.org"):
        self._token = str(token or "").strip()
        self.base_url = base_url.rstrip("/")
        if not self._token:
            raise BotAPIError("Token bot approval kosong")
        # Panggilan Bot API harus langsung ke Telegram. Proxy environment
        # (mis. proxy lokal OpenCode Infinite) bikin getUpdates/sendMessage
        # putus-putus dengan URLError/RemoteDisconnected.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method: str, payload: dict | None = None, timeout: float = 20.0):
        """Panggil Bot API; pesan error tidak pernah memuat URL/token."""
        url = f"{self.base_url}/bot{self._token}/{method}"
        data = None if payload is None else __import__("json").dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                body = __import__("json").loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                err_body = exc.read().decode("utf-8", "replace")
                parsed = __import__("json").loads(err_body)
                detail = str(parsed.get("description") or "")[:160]
            except Exception:
                detail = ""
            raise BotAPIError(f"Bot API {method} gagal: HTTP {exc.code} {detail}".strip()) from None
        except Exception as exc:
            raise BotAPIError(f"Bot API {method} gagal: {type(exc).__name__}") from None
        if not isinstance(body, dict) or not body.get("ok"):
            desc = body.get("description", "error") if isinstance(body, dict) else "error"
            raise BotAPIError(f"Bot API {method} gagal: {desc}")
        return body.get("result")

    def get_updates(self, offset: int | None = None, timeout: int = 10, allowed_updates: list[str] | None = None):
        payload: dict = {"timeout": int(timeout)}
        if offset is not None:
            payload["offset"] = int(offset)
        if allowed_updates:
            payload["allowed_updates"] = allowed_updates
        return self.call("getUpdates", payload, timeout=float(timeout) + 15.0)


_APPROVE_WORDS = frozenset("ok oke okey okay ya iya yes y setuju kirim gas lanjut approve approved boleh sip siap".split())
_REJECT_WORDS = frozenset("no tidak ga gak nggak ngga batal jangan tolak reject stop jangan kirim".split())


REASON_LABELS = {
    "payment_proof_owner_check": "Bukti transfer — owner cek manual",
    "payment_proof_media_check": "Bukti transfer (foto/dokumen) — owner cek manual",
    "reseller_owner_check": "Chat reseller — owner cek manual",
    "reseller_no_example_check": "Chat reseller — belum ada contoh cocok",
    "reseller_owner_handles": "Chat reseller — owner cek manual",
    "media_owner_check": "Foto/dokumen masuk — owner cek manual",
    "price_guard": "Harga di draft tidak cocok katalog",
    "reply_payment_pii_guard": "Draft menyebut nomor/e-wallet",
    "reply_profanity_guard": "Draft mengandung kata kasar",
    "ai_disclosure_leak": "Draft bocor sebagai AI",
    "reply_too_long": "Draft terlalu panjang",
    "empty_reply": "Draft kosong",
    "ai_unavailable": "AI tidak tersedia",
    "low_confidence": "Keyakinan AI rendah",
    "not_relevant": "Tidak relevan",
    "confident": "Yakin",
    "faq_fallback_ai_down": "Fallback FAQ saat AI tidak tersedia",
}


def humanize_reason(reason: str) -> str:
    """Kode internal tetap disimpan di DB/log; kartu approval pakai kalimat pendek."""
    raw = str(reason or "").strip()
    if not raw:
        return "-"
    if raw in REASON_LABELS:
        return REASON_LABELS[raw]
    head = raw.split()[0].rstrip(".:…")
    if head in REASON_LABELS and raw.startswith(head):
        return REASON_LABELS[head]
    return raw


def _is_transient_api_error(exc: Exception) -> bool:
    text = str(exc or "").lower()
    if any(k in text for k in (
        "http 429", "http 500", "http 502", "http 503", "http 504",
        "timed out", "timeout", "temporarily", "try again",
        "connection reset", "connection aborted", "remote end closed",
        "urlerror", "bad gateway", "service unavailable",
    )):
        return True
    mod = type(exc).__module__.lower()
    name = type(exc).__name__.lower()
    return any(k in mod or k in name for k in ("urlerror", "timeout", "connection"))


def approval_reason_code(approval: dict) -> str:
    return str(approval.get("reason_code") or approval.get("reason") or "").strip()


def _shorten(text: str, max_len: int) -> str:
    raw = str(text or "").strip()
    if len(raw) <= max_len:
        return raw
    return raw[: max(0, max_len - 3)].rstrip() + "..."


def build_chat_link(chat_id: int, message_id: int | None = None, username: str = "") -> str:
    """Link resmi Telegram yang bisa diklik.

    - Private chat: tg://openmessage?user_id=<id> (format resmi Telethon
      Message.link; tanpa message_id karena parameter itu tidak dikenali
      semua client dan bikin link gagal dibuka).
    - Grup publik (punya username): https://t.me/<username>/<msg_id>.
    - Grup privat: https://t.me/c/<internal_id>/<msg_id>.
    """
    cid = int(chat_id or 0)
    mid = int(message_id or 0)
    uname = str(username or "").strip().lstrip("@")
    if cid < 0:
        if uname:
            link = f"https://t.me/{uname}"
        else:
            raw = str(abs(cid))
            internal = raw[3:] if raw.startswith("100") and len(raw) > 3 else raw
            link = f"https://t.me/c/{internal}"
        if mid > 0:
            link += f"/{mid}"
        return link
    if cid > 0:
        if uname:
            return f"https://t.me/{uname}"
        return f"tg://openmessage?user_id={cid}"
    return ""


def approval_chat_link(approval: dict) -> str:
    chat_id = int(approval.get("chat_id") or 0)
    ids_raw = str(approval.get("msg_ids") or "").strip()
    last_mid = 0
    if ids_raw:
        try:
            last_mid = int(ids_raw.split(",")[-1])
        except (TypeError, ValueError):
            last_mid = 0
    return str(approval.get("source_link") or "").strip() or build_chat_link(
        chat_id, last_mid or None, username=str(approval.get("username") or "")
    )


def _keyboard(approval_id: str, *, has_suggestion: bool = False, chat_url: str = "") -> dict:
    rows = [
        [
            {"text": "✅ Approve", "callback_data": f"ap:{approval_id}"},
            {"text": "❌ Reject", "callback_data": f"rj:{approval_id}"},
        ],
        [
            {"text": "✏️ Edit Balasan", "callback_data": f"ed:{approval_id}"},
            {"text": "📝 Edit Alasan", "callback_data": f"er:{approval_id}"},
        ],
        [
            {"text": "🔄 Saran Baru" if has_suggestion else "💡 Minta Saran",
             "callback_data": f"sg:{approval_id}"},
        ],
    ]
    if has_suggestion:
        rows[-1].append({"text": "✅ Pakai Saran", "callback_data": f"sa:{approval_id}"})
    if chat_url:
        rows.append([{"text": "💬 Buka Chat", "url": chat_url}])
    return {"inline_keyboard": rows}


def format_approval_text(approval: dict) -> str:
    title = str(approval.get("chat_title") or "").strip() or f"chat {approval.get('chat_id')}"
    chat_id = int(approval.get("chat_id") or 0)
    link = approval_chat_link(approval)
    original = str(approval.get("original_text") or approval.get("question") or "").strip()
    question = _shorten(original or "(kosong)", 1400)
    draft = _shorten(approval.get("draft") or "(kosong)", 1400)
    try:
        conf = float(approval.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    reason_code = str(approval.get("reason_code") or "").strip()
    raw_reason = str(approval.get("reason") or "-").strip()
    detail = str(approval.get("reason_detail") or "").strip()
    owner_corrected = bool(
        reason_code and raw_reason and raw_reason != reason_code
        and not raw_reason.startswith(reason_code)
    )
    if owner_corrected:
        reason = _shorten(humanize_reason(raw_reason), 160)
    else:
        label = humanize_reason(reason_code or raw_reason)
        if detail and detail not in (reason_code, raw_reason) and detail != label:
            reason = _shorten(f"{label} — {detail}", 240)
        else:
            reason = _shorten(label, 160)
    suggested = str(approval.get("suggested_text") or "").strip()
    suggestion_block = f"\n\n💡 Saran AI:\n{_shorten(suggested, 1400)}" if suggested else ""
    return (
        "🔔 KONFIRMASI BALASAN\n\n"
        f"Chat: {title} ({chat_id})\n"
        f"Link chat: {link or '-'}\n"
        f"Bahasa: {approval.get('language', 'id')} | confidence: {conf:.2f}\n"
        f"Alasan: {reason}\n\n"
        f"Teks asli pesan:\n{question}\n\n"
        f"Draft balasan:\n{draft}{suggestion_block}\n\n"
        "✅ Approve = kirim draft  |  ❌ Reject = abaikan\n"
        "✏️ Edit Balasan = reply pesan ini dengan balasan yang benar.\n"
        "📝 Edit Alasan = reply pesan ini dengan alasan yang benar.\n"
        "💡 Minta Saran = minta alternatif balasan dari AI.\n"
        "✅ Pakai Saran = kirim saran yang dipilih."
    )


def parse_decision_text(text: str, draft: str) -> dict:
    raw = str(text or "").strip()
    norm = __import__("re").sub(r"[^a-z0-9]+", " ", raw.lower()).strip()
    if raw in ("👍", "✅", "👌") or norm in _APPROVE_WORDS:
        return {"status": "approved", "final_text": str(draft or "").strip()}
    if norm in _REJECT_WORDS:
        return {"status": "rejected", "final_text": ""}
    return {"status": "revised", "final_text": raw}


class ApprovalService:
    def __init__(
        self,
        api: BotAPI,
        store,
        send_to_customer,
        chat_id: int = cfgmod.APPROVAL_GROUP_ID,
        poll_timeout: int = cfgmod.APPROVAL_POLL_TIMEOUT,
        logger=None,
        rewrite_reply=None,
        suggest_reply=None,
        send_retry_delays: tuple[float, ...] | list[float] | None = None,
    ):
        self.api = api
        self.store = store
        self.send_to_customer = send_to_customer
        self.chat_id = int(chat_id)
        self.poll_timeout = int(poll_timeout)
        raw_delays = cfgmod.APPROVAL_SEND_RETRY_DELAYS if send_retry_delays is None else send_retry_delays
        self.send_retry_delays = [max(0.0, float(x)) for x in (raw_delays or [])]
        self.log = logger or (lambda *a, **k: None)
        # rewrite_reply(approval, owner_correction) -> teks final yang dirapikan AI.
        self.rewrite_reply = rewrite_reply
        # suggest_reply(approval) -> alternatif balasan yang diusulkan AI.
        # Saran tidak pernah dikirim otomatis; owner harus tekan Pakai Saran.
        self.suggest_reply = suggest_reply

    async def send_request(self, approval_id: str) -> int:
        approval = self.store.get_approval(approval_id)
        if not approval:
            raise BotAPIError("Approval tidak ditemukan")
        text = format_approval_text(approval)
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "disable_web_page_preview": True,
            "reply_markup": _keyboard(
                str(approval["id"]),
                has_suggestion=bool(str(approval.get("suggested_text") or "").strip()),
                chat_url=approval_chat_link(approval),
            ),
        }
        last_exc: Exception | None = None
        attempts = len(self.send_retry_delays) + 1
        for attempt in range(1, attempts + 1):
            try:
                result = await asyncio.to_thread(self.api.call, "sendMessage", payload, 20.0)
                msg_id = int((result or {}).get("message_id") or 0)
                if msg_id <= 0:
                    raise BotAPIError("Telegram tidak mengembalikan message_id")
                self.store.update_approval(
                    str(approval["id"]), tg_message_id=msg_id,
                    tg_chat_id=self.chat_id, error="",
                )
                return msg_id
            except Exception as exc:
                last_exc = exc
                if attempt < attempts:
                    delay = self.send_retry_delays[attempt - 1]
                    self.log(
                        f"approval kirim {approval['id']} gagal ({type(exc).__name__}), "
                        f"ulang {attempt}/{attempts - 1} dalam {delay:.1f}s"
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
        try:
            self.store.update_approval(str(approval["id"]), error=_shorten(str(last_exc), 200))
        except Exception:
            pass
        raise last_exc if last_exc is not None else BotAPIError("approval gagal dikirim")

    async def resend_unsent(self) -> int:
        """Pastikan semua approval pending punya kartu di grup target saat ini."""
        sent = 0
        for row in self.store.list_approvals(status="pending"):
            if row.get("tg_message_id") and int(row.get("tg_chat_id") or 0) == self.chat_id:
                continue
            try:
                await self.send_request(row["id"])
                sent += 1
            except Exception as exc:
                self.log(f"approval resend {row['id']} gagal: {exc}")
        return sent

    async def refresh_pending_keyboards(self) -> int:
        """Sinkronkan kartu pending lama dengan tombol terbaru (termasuk Edit Alasan)."""
        refreshed = 0
        for approval in self.store.list_approvals(status="pending"):
            msg_id = approval.get("tg_message_id")
            if not msg_id or int(approval.get("tg_chat_id") or 0) != self.chat_id:
                continue
            payload = {
                "chat_id": self.chat_id,
                "message_id": int(msg_id),
                "text": _shorten(format_approval_text(approval), 3900),
                "reply_markup": _keyboard(
                    str(approval["id"]),
                    has_suggestion=bool(str(approval.get("suggested_text") or "").strip()),
                    chat_url=approval_chat_link(approval),
                ),
            }
            try:
                await asyncio.to_thread(self.api.call, "editMessageText", payload, 15.0)
                refreshed += 1
            except Exception as exc:
                if "not modified" not in str(exc).lower():
                    self.log(f"refresh approval card {approval.get('id')} gagal: {exc}")
        return refreshed

    async def close_pending_for_chat(self, chat_id: int, now: float | None = None) -> list[dict]:
        """Tutup kartu pending saat owner sudah membalas manual di chat customer."""
        closed = self.store.supersede_pending_approvals(int(chat_id), now)
        for row in closed:
            await self._edit_approval_message(
                row, "↪️ Ditutup — owner sudah membalas manual di chat customer.", remove_buttons=True
            )
        if closed:
            self.log(f"approval pending ditutup (owner balas manual) chat={chat_id} jumlah={len(closed)}")
        return closed

    async def expire_old_pending(self, max_age_sec: float | None = None, now: float | None = None) -> list[dict]:
        age = float(cfgmod.APPROVAL_EXPIRE_SEC if max_age_sec is None else max_age_sec)
        ts = float(now if now is not None else time.time())
        expired = self.store.expire_pending_approvals(ts - age, now=ts)
        for row in expired:
            await self._edit_approval_message(
                row, "⌛ Kadaluarsa — lewat batas waktu, tidak dikirim.", remove_buttons=True
            )
        if expired:
            self.log(f"approval pending kadaluarsa: {len(expired)}")
        return expired

    async def refresh_card(self, approval_id: str, footer: str = "") -> None:
        approval = self.store.get_approval(str(approval_id))
        if not approval:
            return
        if str(approval.get("status") or "") != "pending":
            return
        if not approval.get("tg_message_id"):
            try:
                await self.send_request(str(approval_id))
            except Exception as exc:
                self.log(f"refresh card kirim ulang {approval_id} gagal: {exc}")
            return
        await self._edit_approval_message(approval, footer, remove_buttons=False)

    def _event(self, kind: str, chat_id: int, reason: str = "") -> None:
        try:
            self.store.record_event(kind, chat_id, reason)
        except Exception:
            pass

    async def _answer_callback(self, callback_id: str, text: str, show_alert: bool = False) -> None:
        if not callback_id:
            return
        payload = {
            "callback_query_id": callback_id,
            "text": _shorten(text, 180),
            "show_alert": bool(show_alert),
        }
        raw_delays = getattr(cfgmod, "APPROVAL_CALLBACK_RETRY_DELAYS", (0.0,)) or (0.0,)
        delays = [max(0.0, float(x)) for x in raw_delays]
        attempts = len(delays) + 1
        for attempt in range(1, attempts + 1):
            try:
                await asyncio.to_thread(self.api.call, "answerCallbackQuery", payload, 10.0)
                return
            except Exception as exc:
                if attempt < attempts and _is_transient_api_error(exc):
                    delay = delays[attempt - 1]
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                self.log(f"answerCallbackQuery gagal: {type(exc).__name__}: {_shorten(str(exc), 160)}")
                return

    async def _edit_approval_message(self, approval: dict, footer: str, remove_buttons: bool) -> None:
        msg_id = approval.get("tg_message_id")
        if not msg_id:
            return
        base = format_approval_text(approval)
        text = _shorten(base + "\n\n" + footer, 3900)
        payload = {"chat_id": int(approval.get("tg_chat_id") or self.chat_id), "message_id": int(msg_id), "text": text}
        if remove_buttons:
            payload["reply_markup"] = {"inline_keyboard": []}
        elif str(approval.get("status") or "") == "pending":
            payload["reply_markup"] = _keyboard(
                str(approval.get("id") or ""),
                has_suggestion=bool(str(approval.get("suggested_text") or "").strip()),
                chat_url=approval_chat_link(approval),
            )
        try:
            await asyncio.to_thread(self.api.call, "editMessageText", payload, 15.0)
        except Exception as exc:
            if "message is not modified" in str(exc or "").lower():
                return
            self.log(f"edit approval message gagal: {type(exc).__name__}: {_shorten(str(exc), 160)}")

    async def _finalize(self, approval_id: str, approved: bool, final_text: str, source: str) -> None:
        approval = self.store.get_approval(approval_id)
        if not approval or approval.get("status") != "pending":
            return
        now = time.time()
        final_text = str(final_text or "").strip()
        if not approved:
            self.store.update_approval(
                approval_id, status="rejected", decided_at=now, awaiting_edit=0, awaiting_reason=0
            )
            updated = self.store.get_approval(approval_id)
            await self._edit_approval_message(updated, "❌ Ditolak — tidak dikirim.", remove_buttons=True)
            self.log(f"approval {approval_id} rejected")
            self._event("approval_reject", int(updated.get("chat_id") or 0), approval_reason_code(updated))
            return
        if not final_text:
            return
        outgoing = final_text
        if source == "edit" and callable(self.rewrite_reply):
            try:
                res = self.rewrite_reply(dict(approval), final_text)
                if inspect.isawaitable(res):
                    res = await res
                polished = str(res or "").strip()
                if polished:
                    outgoing = polished
                    self.log(f"approval {approval_id} koreksi dirapikan AI ({len(final_text)} -> {len(outgoing)} chars)")
            except Exception as exc:
                self.log(f"approval {approval_id} rewrite gagal, pakai teks owner: {type(exc).__name__}: {str(exc)[:120]}")
        self.store.update_approval(
            approval_id, status="approved", final_text=outgoing, decided_at=now,
            awaiting_edit=0, awaiting_reason=0,
        )
        updated = self.store.get_approval(approval_id)
        final_text = outgoing
        try:
            reply_to = int(updated.get("reply_to_msg_id") or 0) or None
            try:
                res = self.send_to_customer(int(updated["chat_id"]), final_text, reply_to=reply_to)
            except TypeError:
                res = self.send_to_customer(int(updated["chat_id"]), final_text)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            err = _shorten(str(exc), 200)
            self.store.update_approval(
                approval_id, status="failed", error=err, awaiting_edit=0, awaiting_reason=0
            )
            updated = self.store.get_approval(approval_id)
            await self._edit_approval_message(updated, f"⚠️ Gagal kirim ke customer: {err}", remove_buttons=True)
            self.log(f"approval {approval_id} failed send: {err}")
            return
        self.store.update_approval(approval_id, status="sent", sent_at=time.time(), error="")
        updated = self.store.get_approval(approval_id)
        self._event("approval_send", int(updated.get("chat_id") or 0), source)
        if source == "edit":
            footer = f"✏️ Diedit owner — terkirim:\n{_shorten(final_text, 800)}"
        elif source == "suggestion":
            footer = "✅ Saran disetujui — terkirim ke customer."
        else:
            footer = "✅ Disetujui — terkirim ke customer."
        await self._edit_approval_message(updated, footer, remove_buttons=True)
        self.log(f"approval {approval_id} sent ({source})")

    async def handle_update(self, update: dict) -> bool:
        if not isinstance(update, dict):
            return False
        if update.get("callback_query"):
            cq = update["callback_query"] or {}
            cb_id = str(cq.get("id") or "")
            user_id = int(((cq.get("from") or {}).get("id")) or 0)
            data = str(cq.get("data") or "")
            if user_id != cfgmod.OWNER_USER_ID:
                await self._answer_callback(cb_id, "Tombol ini hanya untuk owner.", True)
                return True
            if ":" not in data:
                await self._answer_callback(cb_id, "Data tombol tidak dikenal.")
                return True
            action, approval_id = data.split(":", 1)
            approval = self.store.get_approval(approval_id)
            if not approval:
                await self._answer_callback(cb_id, "Approval sudah tidak ada.")
                return True
            if approval.get("status") != "pending":
                await self._answer_callback(cb_id, f"Sudah diproses ({approval.get('status')}).")
                return True
            if action == "ap":
                if not str(approval.get("draft") or "").strip():
                    await self._answer_callback(cb_id, "Draft kosong. Pakai Edit lalu reply teksnya.", True)
                    return True
                await self._answer_callback(cb_id, "Disetujui, mengirim...")
                await self._finalize(approval_id, True, str(approval.get("draft") or ""), "approve")
                return True
            if action == "rj":
                await self._answer_callback(cb_id, "Ditolak.")
                await self._finalize(approval_id, False, "", "reject")
                return True
            if action == "ed":
                await self._answer_callback(cb_id, "Reply pesan ini dengan balasan yang benar.")
                self.store.update_approval(approval_id, awaiting_edit=1, awaiting_reason=0)
                updated = self.store.get_approval(approval_id)
                await self._edit_approval_message(updated, "✏️ Mode edit: reply pesan ini dengan balasan yang benar.", remove_buttons=True)
                return True
            if action == "er":
                await self._answer_callback(cb_id, "Reply pesan ini dengan alasan yang benar.")
                self.store.update_approval(approval_id, awaiting_reason=1, awaiting_edit=0)
                updated = self.store.get_approval(approval_id)
                await self._edit_approval_message(
                    updated, "📝 Mode edit alasan: reply pesan ini dengan alasan yang benar.",
                    remove_buttons=False,
                )
                return True
            if action == "sg":
                if not callable(self.suggest_reply):
                    await self._answer_callback(cb_id, "Fitur saran AI belum tersedia.", True)
                    return True
                await self._answer_callback(cb_id, "Membuat saran balasan...")
                current = self.store.update_approval(
                    approval_id, awaiting_edit=0, awaiting_reason=0
                ) or approval
                try:
                    res = self.suggest_reply(dict(approval))
                    if inspect.isawaitable(res):
                        res = await res
                    suggestion = str(res or "").strip()
                    if not suggestion:
                        raise ValueError("saran kosong")
                except Exception as exc:
                    self.log(
                        f"approval {approval_id} saran gagal: "
                        f"{type(exc).__name__}: {str(exc)[:120]}"
                    )
                    await self._edit_approval_message(
                        current,
                        "⚠️ Gagal membuat saran. Coba lagi atau pakai Edit Balasan.",
                        remove_buttons=False,
                    )
                    return True
                updated = self.store.update_approval(
                    approval_id, suggested_text=suggestion[:3500],
                    awaiting_edit=0, awaiting_reason=0,
                )
                await self._edit_approval_message(
                    updated,
                    "💡 Saran siap — tekan Pakai Saran untuk kirim, atau Edit Balasan.",
                    remove_buttons=False,
                )
                self.log(f"approval {approval_id} saran dibuat ({len(suggestion)} chars)")
                self._event("approval_suggest", int(updated.get("chat_id") or 0), approval_reason_code(updated))
                return True
            if action == "sa":
                suggestion = str(approval.get("suggested_text") or "").strip()
                if not suggestion:
                    await self._answer_callback(
                        cb_id, "Belum ada saran. Tekan Minta Saran dulu.", True
                    )
                    return True
                await self._answer_callback(cb_id, "Saran disetujui, mengirim...")
                await self._finalize(approval_id, True, suggestion, "suggestion")
                return True
            await self._answer_callback(cb_id, "Aksi tidak dikenal.")
            return True

        msg = update.get("message")
        if isinstance(msg, dict):
            from_id = int(((msg.get("from") or {}).get("id")) or 0)
            if from_id != cfgmod.OWNER_USER_ID:
                return False
            reply = msg.get("reply_to_message") or {}
            reply_mid = int(reply.get("message_id") or 0)
            text = str(msg.get("text") or "").strip()
            if not reply_mid or not text:
                chat_id = int(((msg.get("chat") or {}).get("id")) or 0)
                if text and chat_id == int(self.chat_id):
                    try:
                        await asyncio.to_thread(
                            self.api.call, "sendMessage",
                            {
                                "chat_id": int(self.chat_id),
                                "text": (
                                    "Balas (reply) kartu approval untuk revisi, atau pakai tombol: "
                                    "✅ Approve / ❌ Reject / ✏️ Edit Balasan / "
                                    "📝 Edit Alasan / 💡 Minta Saran."
                                ),
                                "disable_web_page_preview": True,
                            },
                            10.0,
                        )
                    except Exception as exc:
                        self.log(f"approval help message gagal: {exc}")
                    return True
                return False
            approval = self.store.get_approval_by_message(reply_mid)
            if not approval or approval.get("status") != "pending":
                return False
            if int(approval.get("awaiting_reason") or 0) == 1:
                corrected = _shorten(text, 300)
                original_reason = str(approval.get("reason") or "")
                try:
                    self.store.add_reason_correction(
                        approval_id=str(approval["id"]),
                        chat_id=int(approval.get("chat_id") or 0),
                        chat_title=str(approval.get("chat_title") or ""),
                        language=str(approval.get("language") or "id"),
                        question=str(approval.get("question") or ""),
                        original_reason=original_reason,
                        corrected_reason=corrected,
                    )
                except Exception as exc:
                    self.log(f"simpan koreksi alasan gagal: {type(exc).__name__}: {str(exc)[:120]}")
                updated = self.store.update_approval(
                    approval["id"], reason=corrected, reason_detail=corrected,
                    awaiting_reason=0, awaiting_edit=0,
                )
                await self._edit_approval_message(
                    updated, "📝 Alasan diperbarui owner — belum dikirim.", remove_buttons=False
                )
                self.log(f"approval {approval['id']} reason corrected via reply")
                return True
            decision = parse_decision_text(text, str(approval.get("draft") or ""))
            if decision["status"] == "rejected":
                self.log(f"approval {approval['id']} rejected via reply")
                await self._finalize(approval["id"], False, "", "reply-reject")
                return True
            final_text = decision["final_text"]
            if decision["status"] == "revised":
                # Revisi dari owner disimpan sebagai draft baru dan harus
                # dikonfirmasi lewat tombol Approve; jangan pernah kirim
                # otomatis hanya karena owner reply teks ke kartu.
                self.store.add_correction(str(approval.get("question") or ""), final_text)
                outgoing = final_text
                if callable(self.rewrite_reply):
                    try:
                        res = self.rewrite_reply(dict(approval), final_text)
                        if inspect.isawaitable(res):
                            res = await res
                        polished = str(res or "").strip()
                        if polished:
                            outgoing = polished
                    except Exception as exc:
                        self.log(
                            f"approval {approval['id']} rewrite gagal, pakai teks owner: "
                            f"{type(exc).__name__}: {str(exc)[:120]}"
                        )
                updated = self.store.update_approval(
                    approval["id"], draft=outgoing[:3500],
                    awaiting_edit=0, awaiting_reason=0,
                )
                await self._edit_approval_message(
                    updated,
                    "✏️ Revisi owner siap — tekan Approve untuk kirim atau Reject untuk abaikan.",
                    remove_buttons=False,
                )
                self.log(f"approval {approval['id']} revised via reply (awaiting approval)")
                self._event("approval_edit", int(approval.get("chat_id") or 0), approval_reason_code(approval))
                return True
            self.log(f"approval {approval['id']} {decision['status']} via reply")
            await self._finalize(approval["id"], True, final_text, "reply-approve")
            return True
        return False

    async def poll_forever(self, stop_event: asyncio.Event, offset: int | None = None) -> None:
        try:
            await self.expire_old_pending()
            await self.refresh_pending_keyboards()
            await self.resend_unsent()
        except Exception as exc:
            self.log(f"refresh pending keyboards error: {type(exc).__name__}")
        failures = 0
        last_error_log = 0.0
        while not stop_event.is_set():
            try:
                updates = await asyncio.to_thread(
                    self.api.get_updates, offset, self.poll_timeout, ["callback_query", "message"]
                )
                if failures:
                    self.log(f"approval poll pulih setelah {failures}x error")
                    failures = 0
            except Exception as exc:
                failures += 1
                now = time.monotonic()
                if failures == 1 or now - last_error_log >= 60.0:
                    self.log(f"approval poll error ({failures}x berturut): {exc}")
                    last_error_log = now
                delay = min(30.0, 3.0 * (2 ** min(failures - 1, 3)))
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                continue
            for update in updates or []:
                try:
                    uid = int(update.get("update_id") or 0)
                    if uid:
                        offset = max(int(offset or 0), uid + 1)
                    await self.handle_update(update)
                except Exception as exc:
                    self.log(f"approval handle update error: {type(exc).__name__}: {exc}")
