import sqlite3
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from jestorebot import approval as ap
from jestorebot import config as cfg
from jestorebot import daemon as daemon_mod
from jestorebot import engine, faq
from jestorebot.ai import AIError, OpenCodeAI
from jestorebot.store import StateStore


class EngineAndFaqTests(unittest.TestCase):
    def test_current_business_facts_are_in_prompt(self):
        text = engine.build_system_prompt("id", "memori lama 120k 300k")
        self.assertIn("40.000 IDR", text)
        self.assertIn("80.000 IDR", text)
        self.assertIn("demo.jestore.web.id", text)
        self.assertIn("jestore", text)
        self.assertIn("QRIS", text)
        self.assertIn("garansi", text.lower())
        self.assertIn("Website phishing", text)
        self.assertIn("Proxy", text)
        self.assertIn("30.000 IDR", text)
        self.assertIn("120.000 IDR", text)
        self.assertIn("300.000 IDR", text)

    def test_private_prompt_requires_reply_or_approval(self):
        text = engine.build_system_prompt("id", "", is_private=True)
        self.assertIn("PRIVATE CHAT 1-on-1", text)
        self.assertIn("WAJIB set should_reply=true", text)
        self.assertNotIn("Kalau ragu apakah relevan, pilih should_reply=false", text)

    def test_prompt_direct_learned_reply_not_hold_template(self):
        text = engine.build_system_prompt("id", "", is_private=True)
        self.assertIn("susun draft konkret", text)
        self.assertIn("Jangan mengulang template tunda", text)
        self.assertIn("jangan pakai template tunda", text)
        self.assertNotEqual(engine.ai_failure_hold("id"), "sebentar ya kak, owner cek dulu")
        self.assertEqual(
            engine.learned_fallback_draft("id", [{"answer": "bisa langsung order kak"}]),
            "bisa langsung order kak",
        )
        self.assertEqual(
            engine.learned_fallback_draft("id", [{"answer": "harga spesial 999rb ya kak"}]),
            engine.ai_failure_hold("id"),
        )

    def test_group_prompt_keeps_banter_ignored(self):
        text = engine.build_system_prompt("id", "", is_private=False)
        self.assertIn("Ini GRUP", text)
        self.assertIn("Kalau ragu di grup", text)

    def test_faq_match_price_demo_warranty_own_script_error_payment(self):
        self.assertEqual(faq.match_faq("kak website nya berapa harga nya?"), "website_price")
        self.assertEqual(faq.match_faq("1d 1user"), "proxy_price")
        self.assertEqual(faq.match_faq("website phishing berapa harganya?"), "website_price")
        self.assertEqual(faq.match_faq("harga script phishing 1 bulan"), "website_price")
        self.assertEqual(faq.match_faq("harga proxy 1 minggu berapa?"), "proxy_price")
        self.assertIn("30k", faq.fallback_answer("proxy_price", "id"))
        self.assertEqual(faq.match_faq("ada demo template ga?"), "demo_script")
        self.assertEqual(faq.match_faq("garansi website berapa lama"), "warranty")
        self.assertEqual(faq.match_faq("saya mau pakai script sendiri bisa?"), "own_script")
        self.assertEqual(faq.match_faq("webnya error kak tidak bisa dibuka"), "error")
        self.assertEqual(faq.match_faq("pembayaran transfer gimana? tidak bisa bayar"), "payment")
        self.assertIsNone(faq.match_faq("halo selamat pagi"))

    def test_fallback_answers_have_exact_facts_and_languages(self):
        self.assertIn("40.000", faq.fallback_answer("website_price", "id"))
        self.assertIn("80,000", faq.fallback_answer("website_price", "en"))
        self.assertIn("40,000", faq.fallback_answer("website_price", "zh"))
        self.assertIn("demo.jestore.web.id", faq.fallback_answer("demo_script", "id"))
        self.assertIn("jestore", faq.fallback_answer("demo_script", "id"))

    def test_detect_language(self):
        self.assertEqual(engine.detect_language("halo kak webnya berapa harga ya"), "id")
        self.assertEqual(engine.detect_language("How much is the website price?"), "en")
        self.assertEqual(engine.detect_language("网站多少钱"), "zh")

    def test_allowed_chat_only_private_and_two_groups(self):
        self.assertTrue(engine.is_allowed_chat(123456, True))
        self.assertTrue(engine.is_allowed_chat(-1003876421426, False))
        self.assertTrue(engine.is_allowed_chat(-1001971615721, False))
        self.assertFalse(engine.is_allowed_chat(-1003034978519, False))
        self.assertFalse(engine.is_allowed_chat(-1009999999999, True))
        self.assertTrue(engine.is_disapprove_command("/disapprove"))
        self.assertTrue(engine.is_disapprove_command("/disapprove@jestorereply_bot"))
        self.assertFalse(engine.is_disapprove_command("tolong disapprove ya"))

    def test_parse_ai_output_json_fenced_and_fallback(self):
        p = engine.parse_ai_output('{"confidence": 0.9, "reply": "website 40rb/minggu ya kak", "reason": "faq"}')
        self.assertEqual(p["confidence"], 0.9)
        self.assertIn("40rb", p["reply"])
        p2 = engine.parse_ai_output('```json\n{"confidence": 0.8, "reply": "Owner: siap kak", "reason": "x"}\n```')
        self.assertEqual(p2["reply"], "siap kak")
        self.assertGreater(p2["confidence"], 0.7)
        p3 = engine.parse_ai_output("halo ini teks biasa")
        self.assertLess(p3["confidence"], 0.72)
        self.assertEqual(p3["reply"], "halo ini teks biasa")
        p4 = engine.parse_ai_output("")
        self.assertEqual(p4["reply"], "")

    def test_route_draft(self):
        high = engine.route_draft({"reply": "siap kak", "confidence": 0.9}, None)
        self.assertEqual(high["route"], "send")
        low = engine.route_draft({"reply": "siap kak", "confidence": 0.5}, None)
        self.assertEqual(low["route"], "approval")
        leak = engine.route_draft({"reply": "as an AI I cannot", "confidence": 0.99}, None)
        self.assertEqual(leak["route"], "approval")
        down_faq = engine.route_draft({"reply": "holding", "confidence": 0.0, "lang": "id"}, "website_price", ai_error=True)
        self.assertEqual(down_faq["route"], "send")
        self.assertIn("40.000", down_faq["text"])
        down_unknown = engine.route_draft({"reply": "holding", "confidence": 0.0, "lang": "id"}, None, ai_error=True)
        self.assertEqual(down_unknown["route"], "approval")
        ignored = engine.route_draft({"reply": "", "confidence": 0.0, "should_reply": False, "reason": "banter"}, None)
        self.assertEqual(ignored["route"], "ignore")
        parsed_skip = engine.parse_ai_output('{"should_reply": false, "confidence": 0.0, "reply": "", "reason": "bukan jualan"}')
        self.assertFalse(parsed_skip["should_reply"])
        self.assertEqual(engine.parse_ai_output('{"confidence": 0.9, "reply": "ok", "reason": "x"}')["should_reply"], True)


    def test_is_payment_proof_detects_transfer_and_ignores_questions(self):
        self.assertTrue(engine.is_payment_proof("Saya telah berhasil mengirimkan Rp10.000 ke rekening kamu melalui SeaBank."))
        self.assertTrue(engine.is_payment_proof("ini tf 10k ya"))
        self.assertTrue(engine.is_payment_proof("transaksi berhasil"))
        self.assertFalse(engine.is_payment_proof("cara transfer gimana?"))
        self.assertFalse(engine.is_payment_proof("kak web berapa?"))

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.tmp.name) / "state.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_disapprove_pause_expires_after_10_min_without_activity(self):
        now = 1_000_000.0
        self.store.pause_chat(55, now)
        self.assertTrue(self.store.is_paused(55, now + 10))
        # aktivitas memperpanjang 10 menit dari aktivitas terakhir
        self.assertTrue(self.store.is_paused(55, now + 590))
        self.assertTrue(self.store.is_paused(55, now + 1180))  # 590s sejak aktivitas terakhir
        # 10 menit tanpa aktivitas -> resume
        self.assertFalse(self.store.is_paused(55, now + 1180 + 600))
        self.assertIsNone(self.store.pause_status(55, now + 3000))

    def test_touch_outgoing_extends_pause(self):
        now = 1000.0
        self.store.pause_chat(77, now)
        self.store.touch_chat(77, now + 590)
        self.assertTrue(self.store.is_paused(77, now + 600, touch=False))
        self.assertFalse(self.store.is_paused(77, now + 590 + 601, touch=False))

    def test_dedupe_and_corrections(self):
        self.assertTrue(self.store.mark_processed(10, 5, 1.0))
        self.assertFalse(self.store.mark_processed(10, 5, 2.0))
        self.store.add_correction("q1", "a1", 10.0)
        self.store.add_correction("q2", "a2", 20.0)
        rows = self.store.recent_corrections(5)
        self.assertEqual([r["corrected_text"] for r in rows], ["a1", "a2"])

    def test_approval_crud_and_by_message(self):
        rec = self.store.create_approval(1, "Budi", "halo", "draft", "id", 0.5, "low")
        self.assertEqual(rec["status"], "pending")
        self.store.update_approval(rec["id"], tg_message_id=999, status="approved")
        got = self.store.get_approval_by_message(999)
        self.assertEqual(got["id"], rec["id"])
        self.assertEqual(got["status"], "approved")

    def test_reason_corrections_are_stored_chronologically(self):
        self.store.add_reason_correction("a1", 10, "Budi", "id", "q1", "old1", "new1", 10.0)
        self.store.add_reason_correction("a2", 20, "Sari", "id", "q2", "old2", "new2", 20.0)
        rows = self.store.recent_reason_corrections(5)
        self.assertEqual([r["corrected_reason"] for r in rows], ["new1", "new2"])
        self.assertEqual(rows[0]["original_reason"], "old1")
        self.assertEqual(rows[1]["chat_title"], "Sari")

    def test_low_information_reseller_example_is_rejected_and_filtered(self):
        self.assertFalse(self.store.add_reseller_example(8036128342, "1d 1user", "yg tf tf", 10.0))
        self.assertFalse(self.store.add_reseller_example(8036128342, "Hahahhaa", "awokawok yang jawab ini AI njri", 11.0))
        # Data lama yang terlanjur masuk juga tidak boleh ikut prompt.
        conn = sqlite3.connect(str(self.store.db_path))
        conn.execute(
            "INSERT INTO reseller_examples(chat_id, question, answer, created_at) VALUES(?,?,?,?)",
            (8036128342, "1d 1user", "yg tf tf", 12.0),
        )
        conn.commit()
        conn.close()
        ex = self.store.similar_reseller_examples("Oke gan 1d 1user")
        self.assertEqual(ex, [])

    def test_import_history_skips_auto_sent_reply(self):
        import sqlite3 as sq
        h = Path(self.tmp.name) / "history_auto.sqlite3"
        c = sq.connect(str(h))
        c.execute("CREATE TABLE messages (chat_id INTEGER, message_id INTEGER, date INTEGER, is_outgoing INTEGER, text TEXT)")
        c.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", [
            (8036128342, 1, 10, 0, "1d 1user"),
            (8036128342, 2, 11, 1, "sip, nanti aku cek ya"),
        ])
        c.commit(); c.close()
        self.store.record_auto_reply(8036128342, 2, "sip, nanti aku cek ya", 11.0)
        added = self.store.import_history_examples(h, {8036128342}, {8036128342})
        self.assertEqual(added, 0)
        self.assertEqual(self.store.owner_examples(), [])


class ApprovalServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.tmp.name) / "state.sqlite3")
        self.sent = []
        self.sent_reply_to = []

        class FakeAPI:
            def __init__(self):
                self.calls = []
            def call(self, method, payload=None, timeout=20.0):
                self.calls.append((method, payload or {}))
                if method == "sendMessage":
                    return {"message_id": 321}
                return True

        self.api = FakeAPI()
        async def sender(chat_id, text, reply_to=None):
            self.sent.append((chat_id, text))
            self.sent_reply_to.append((chat_id, reply_to))
        self.service = ap.ApprovalService(self.api, self.store, sender)

    def tearDown(self):
        self.tmp.cleanup()

    def test_format_includes_chat_link_and_original_text_for_private_and_group(self):
        priv = {"id": "a1", "chat_id": 5959751892, "chat_title": "KAA", "question": "Vda brp om",
                "draft": "vda belum ada harga", "language": "id", "confidence": 0.4, "reason": "ragu",
                "original_text": "Vda brp om", "msg_ids": "55", "source_link": ""}
        text = ap.format_approval_text(priv)
        self.assertIn("tg://openmessage?user_id=5959751892", text)
        self.assertIn("Teks asli pesan:", text)
        self.assertNotIn("customer", text)
        self.assertIn("Vda brp om", text)
        self.assertIn("Link chat:", text)
        self.assertEqual(ap.build_chat_link(5959751892, 55), "tg://openmessage?user_id=5959751892")
        self.assertEqual(ap.build_chat_link(5959751892, 55, username="@budi"), "https://t.me/budi")
        self.assertEqual(ap.build_chat_link(-1003876421426, 77), "https://t.me/c/3876421426/77")
        self.assertEqual(ap.build_chat_link(-1003876421426, 77, username="@JeStoreProxy"), "https://t.me/JeStoreProxy/77")
        grp = {"id": "a2", "chat_id": -1003876421426, "chat_title": "JeStore Proxy Groups",
               "question": "web phishing brp", "draft": "40k", "language": "id", "confidence": 0.9,
               "reason": "x", "original_text": "web phishing brp", "msg_ids": "12,77", "source_link": ""}
        gtext = ap.format_approval_text(grp)
        self.assertIn("https://t.me/c/3876421426/77", gtext)
        self.assertIn("Teks asli pesan:\nweb phishing brp", gtext)

    def test_send_request_has_inline_buttons_and_message_id(self):
        rec = self.store.create_approval(10, "Budi", "web berapa?", "40rb kak", "id", 0.4, "low")
        msg_id = asyncio.run(self.service.send_request(rec["id"]))
        self.assertEqual(msg_id, 321)
        method, payload = self.api.calls[-1]
        self.assertEqual(method, "sendMessage")
        kb = payload["reply_markup"]["inline_keyboard"]
        datas = [b.get("callback_data") for row in kb for b in row]
        self.assertIn("ap:" + rec["id"], datas)
        self.assertIn("rj:" + rec["id"], datas)
        self.assertIn("ed:" + rec["id"], datas)
        urls = [b.get("url") for row in kb for b in row if b.get("url")]
        self.assertEqual(urls, ["tg://openmessage?user_id=10"])
        self.assertIn("er:" + rec["id"], datas)
        self.assertIn("sg:" + rec["id"], datas)
        self.assertTrue(any("Edit Alasan" in b["text"] for row in kb for b in row))
        self.assertTrue(any("Saran" in b["text"] for row in kb for b in row))
        self.assertEqual(self.store.get_approval(rec["id"])["tg_message_id"], 321)

    def test_refresh_pending_keyboards_adds_edit_reason_button_to_old_card(self):
        rec = self.store.create_approval(10, "Budi", "q", "d", "id", 0.4, "low")
        self.store.update_approval(rec["id"], tg_message_id=321, tg_chat_id=cfg.APPROVAL_GROUP_ID)
        n = asyncio.run(self.service.refresh_pending_keyboards())
        self.assertEqual(n, 1)
        method, payload = self.api.calls[-1]
        self.assertEqual(method, "editMessageText")
        datas = [b.get("callback_data") for row in payload["reply_markup"]["inline_keyboard"] for b in row]
        self.assertIn("er:" + rec["id"], datas)

    def _callback(self, data, user_id=cfg.OWNER_USER_ID):
        return {"update_id": 1, "callback_query": {"id": "cb1", "from": {"id": user_id}, "data": data}}

    def test_callback_approve_sends_draft_and_marks_sent(self):
        rec = self.store.create_approval(10, "Budi", "web berapa?", "40rb kak", "id", 0.4, "low")
        asyncio.run(self.service.send_request(rec["id"]))
        handled = asyncio.run(self.service.handle_update(self._callback("ap:" + rec["id"])))
        self.assertTrue(handled)
        self.assertEqual(self.sent, [(10, "40rb kak")])
        self.assertEqual(self.sent_reply_to[-1], (10, None))
        self.assertEqual(self.store.get_approval(rec["id"])["status"], "sent")

    def test_callback_reject_does_not_send(self):
        rec = self.store.create_approval(10, "Budi", "q", "d", "id", 0.4, "low")
        asyncio.run(self.service.send_request(rec["id"]))
        asyncio.run(self.service.handle_update(self._callback("rj:" + rec["id"])))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.get_approval(rec["id"])["status"], "rejected")

    def test_edit_button_then_owner_reply_replaces_answer_and_learns(self):
        rec = self.store.create_approval(10, "Budi", "web error", "coba restart", "id", 0.4, "low")
        asyncio.run(self.service.send_request(rec["id"]))
        asyncio.run(self.service.handle_update(self._callback("ed:" + rec["id"])))
        edit_msg = {"update_id": 2, "message": {"from": {"id": cfg.OWNER_USER_ID}, "text": "tunggu owner cek dulu ya kak",
                                               "reply_to_message": {"message_id": 321}}}
        asyncio.run(self.service.handle_update(edit_msg))
        self.assertEqual(self.sent, [])
        pending = self.store.get_approval(rec["id"])
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["draft"], "tunggu owner cek dulu ya kak")
        rows = self.store.recent_corrections(5)
        self.assertEqual(rows[-1]["corrected_text"], "tunggu owner cek dulu ya kak")
        # Revisi tidak boleh terkirim sebelum owner menekan Approve.
        asyncio.run(self.service.handle_update(self._callback("ap:" + rec["id"])))
        self.assertEqual(self.sent, [(10, "tunggu owner cek dulu ya kak")])
        self.assertEqual(self.store.get_approval(rec["id"])["status"], "sent")

    def test_edit_reason_button_reply_updates_reason_and_learns_without_sending(self):
        rec = self.store.create_approval(10, "Budi", "web error", "coba restart", "id", 0.4, "low")
        asyncio.run(self.service.send_request(rec["id"]))
        asyncio.run(self.service.handle_update(self._callback("er:" + rec["id"])))
        self.assertEqual(self.store.get_approval(rec["id"])["awaiting_reason"], 1)
        reason_reply = {"update_id": 2, "message": {
            "from": {"id": cfg.OWNER_USER_ID},
            "text": "ini pelanggan minta ganti password, bukan masalah web",
            "reply_to_message": {"message_id": 321},
        }}
        asyncio.run(self.service.handle_update(reason_reply))
        self.assertEqual(self.sent, [])
        got = self.store.get_approval(rec["id"])
        self.assertEqual(got["status"], "pending")
        self.assertEqual(got["reason"], "ini pelanggan minta ganti password, bukan masalah web")
        self.assertEqual(got["awaiting_reason"], 0)
        lessons = self.store.recent_reason_corrections(5)
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]["original_reason"], "low")
        self.assertEqual(lessons[0]["corrected_reason"], "ini pelanggan minta ganti password, bukan masalah web")
        method, payload = self.api.calls[-1]
        self.assertEqual(method, "editMessageText")
        self.assertIn("Alasan diperbarui owner", payload["text"])
        # Setelah alasan dikoreksi, Approve tetap mengirim draft dan menutup approval.
        asyncio.run(self.service.handle_update(self._callback("ap:" + rec["id"])))
        self.assertEqual(self.sent, [(10, "coba restart")])
        self.assertEqual(self.store.get_approval(rec["id"])["status"], "sent")

    def test_edit_reply_is_polished_by_rewriter_not_copied_raw(self):
        seen = []
        async def rewriter(approval, owner_text):
            seen.append((approval["question"], owner_text))
            return "proxy 1 hari 30k, 1 minggu 120k, 1 bulan 300k ya kak, januari 2027 jadi 350k"
        self.service.rewrite_reply = rewriter
        rec = self.store.create_approval(10, "mrfatulalit", "1d 1user", "untuk 1 hari nanti owner kabarin", "id", 0.4, "low")
        asyncio.run(self.service.send_request(rec["id"]))
        raw = "Yang dia maksud adalah proxy, jadi harga proxy tuh 1 hari 30k, 1 minggu 120k, 1 bulan 350k (untuk yang 350k akan berlaku dari januari 2027) untuk sekarang masih 300k"
        asyncio.run(self.service.handle_update({"update_id": 2, "message": {
            "from": {"id": cfg.OWNER_USER_ID}, "text": raw, "reply_to_message": {"message_id": 321}}}))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], "1d 1user")
        self.assertEqual(self.sent, [])
        got = self.store.get_approval(rec["id"])
        self.assertEqual(got["status"], "pending")
        self.assertNotEqual(got["draft"], raw)
        self.assertIn("350k", got["draft"])
        self.assertIn("300k", got["draft"])
        self.assertEqual(self.store.recent_corrections(5)[-1]["corrected_text"], raw)
        asyncio.run(self.service.handle_update(self._callback("ap:" + rec["id"])))
        self.assertEqual(self.sent[-1][0], 10)
        self.assertEqual(self.sent[-1][1], got["draft"])
        got = self.store.get_approval(rec["id"])
        self.assertEqual(got["status"], "sent")
        self.assertEqual(got["final_text"], self.sent[-1][1])

    def test_edit_reply_rewriter_failure_falls_back_to_owner_text(self):
        async def broken(approval, owner_text):
            raise RuntimeError("AI down")
        self.service.rewrite_reply = broken
        rec = self.store.create_approval(10, "Budi", "q", "d", "id", 0.4, "low")
        asyncio.run(self.service.send_request(rec["id"]))
        asyncio.run(self.service.handle_update({"update_id": 3, "message": {
            "from": {"id": cfg.OWNER_USER_ID}, "text": "jawaban revisi owner", "reply_to_message": {"message_id": 321}}}))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.get_approval(rec["id"])["status"], "pending")
        self.assertEqual(self.store.get_approval(rec["id"])["draft"], "jawaban revisi owner")
        asyncio.run(self.service.handle_update(self._callback("ap:" + rec["id"])))
        self.assertEqual(self.sent[-1], (10, "jawaban revisi owner"))
        self.assertEqual(self.store.get_approval(rec["id"])["status"], "sent")

    def test_saran_button_generates_alternative_and_pakai_saran_sends(self):
        async def suggester(approval):
            self.assertEqual(approval["question"], "web error")
            return "coba cek koneksi dulu ya kak, nanti admin bantu"
        self.service.suggest_reply = suggester
        rec = self.store.create_approval(10, "Budi", "web error", "coba restart", "id", 0.4, "low")
        asyncio.run(self.service.send_request(rec["id"]))
        asyncio.run(self.service.handle_update(self._callback("sg:" + rec["id"])))
        self.assertEqual(self.sent, [])
        got = self.store.get_approval(rec["id"])
        self.assertEqual(got["status"], "pending")
        self.assertEqual(got["suggested_text"], "coba cek koneksi dulu ya kak, nanti admin bantu")
        edit_method, edit_payload = self.api.calls[-1]
        self.assertEqual(edit_method, "editMessageText")
        self.assertIn("Saran AI", edit_payload["text"])
        kb = edit_payload["reply_markup"]["inline_keyboard"]
        datas = [b.get("callback_data") for row in kb for b in row]
        self.assertIn("sa:" + rec["id"], datas)
        self.assertIn("sg:" + rec["id"], datas)
        asyncio.run(self.service.handle_update(self._callback("sa:" + rec["id"])))
        self.assertEqual(self.sent, [(10, "coba cek koneksi dulu ya kak, nanti admin bantu")])
        self.assertEqual(self.store.get_approval(rec["id"])["status"], "sent")

    def test_plain_owner_message_in_approval_group_gets_button_guide(self):
        msg = {"update_id": 4, "message": {
            "from": {"id": cfg.OWNER_USER_ID}, "text": "a",
            "chat": {"id": cfg.APPROVAL_GROUP_ID},
        }}
        self.assertTrue(asyncio.run(self.service.handle_update(msg)))
        method, payload = self.api.calls[-1]
        self.assertEqual(method, "sendMessage")
        self.assertIn("Approve", payload["text"])
        self.assertIn("Minta Saran", payload["text"])
        self.assertEqual(self.sent, [])

    def test_send_request_retries_transient_failure_to_approval_group(self):
        class FlakyAPI:
            def __init__(self):
                self.calls = []
            def call(self, method, payload=None, timeout=20.0):
                self.calls.append((method, payload or {}))
                if method == "sendMessage" and len(self.calls) < 3:
                    raise ap.BotAPIError("Bot API sendMessage gagal: URLError")
                if method == "sendMessage":
                    return {"message_id": 777}
                return True

        flaky = FlakyAPI()
        service = ap.ApprovalService(
            flaky, self.store, self.service.send_to_customer,
            send_retry_delays=(0.0, 0.0),
        )
        rec = self.store.create_approval(10, "Budi", "q", "d", "id", 0.4, "low")
        self.assertEqual(asyncio.run(service.send_request(rec["id"])), 777)
        self.assertEqual(len(flaky.calls), 3)
        self.assertTrue(all(payload["chat_id"] == cfg.APPROVAL_GROUP_ID for _, payload in flaky.calls))
        got = self.store.get_approval(rec["id"])
        self.assertEqual(got["tg_message_id"], 777)
        self.assertEqual(got["tg_chat_id"], cfg.APPROVAL_GROUP_ID)
        self.assertEqual(got["error"], "")

    def test_resend_unsent_sends_missing_and_wrong_group_to_canonical_group(self):
        missing = self.store.create_approval(10, "A", "q1", "d1", "id", 0.4, "low")
        wrong = self.store.create_approval(11, "B", "q2", "d2", "id", 0.4, "low")
        self.store.update_approval(wrong["id"], tg_message_id=999, tg_chat_id=-1)
        ok = self.store.create_approval(12, "C", "q3", "d3", "id", 0.4, "low")
        self.store.update_approval(ok["id"], tg_message_id=321, tg_chat_id=cfg.APPROVAL_GROUP_ID)

        n = asyncio.run(self.service.resend_unsent())
        self.assertEqual(n, 2)
        sent_chats = [p["chat_id"] for m, p in self.api.calls if m == "sendMessage"]
        self.assertEqual(sent_chats, [cfg.APPROVAL_GROUP_ID, cfg.APPROVAL_GROUP_ID])
        for rec in (missing, wrong, ok):
            got = self.store.get_approval(rec["id"])
            self.assertEqual(got["tg_chat_id"], cfg.APPROVAL_GROUP_ID)
            self.assertTrue(got["tg_message_id"])

    def test_non_owner_callback_rejected(self):
        rec = self.store.create_approval(10, "q", "d", "id", "id", 0.4, "low")
        asyncio.run(self.service.handle_update(self._callback("ap:" + rec["id"], user_id=999)))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.get_approval(rec["id"])["status"], "pending")


class FakeEvent:
    def __init__(self, chat_id, text, *, out=False, private=True, msg_id=1, sender=None, chat=None,
                 photo=None, document=None, voice=None, video=None, video_note=None, audio=None,
                 sticker=None, media=None, reply_to_msg_id=0, reply_to=None):
        self.chat_id = chat_id
        self.raw_text = text
        self.out = out
        self.is_private = private
        self.id = msg_id
        self.photo = photo
        self.document = document
        self.voice = voice
        self.video = video
        self.video_note = video_note
        self.audio = audio
        self.sticker = sticker
        self.media = media
        self.reply_to_msg_id = reply_to_msg_id
        self.reply_to = reply_to
        self.sender_id = (sender.id if sender else (cfg.OWNER_USER_ID if out else 555))
        self._sender = sender or SimpleNamespace(id=555, first_name="Budi", bot=False)
        self._chat = chat or (SimpleNamespace(id=chat_id, first_name="Budi") if private else SimpleNamespace(id=chat_id, title="Grup"))
        self.deleted = False
    async def get_sender(self):
        return self._sender
    async def get_chat(self):
        return self._chat
    async def delete(self):
        self.deleted = True


class FakeAI:
    def __init__(self, raw='{"confidence": 0.95, "reply": "siap kak", "reason": "ok"}', error=None):
        self.raw = raw
        self.error = error
        self.prompts = []
    def generate(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.raw


class FakeClient:
    def __init__(self):
        self.sent = []
        self.replies = []
        self.messages = []
    async def send_message(self, chat_id, text, reply_to=None):
        self.sent.append((int(chat_id), text))
        self.replies.append((int(chat_id), reply_to))
        return SimpleNamespace(id=9000 + len(self.sent))
    async def get_entity(self, chat_id):
        return SimpleNamespace(id=chat_id)
    async def get_messages(self, entity, limit=10):
        return list(self.messages)[-limit:]
    async def iter_dialogs(self):
        if False:
            yield None


class FakeApprovalService:
    def __init__(self, store=None):
        self.requests = []
        self.closed = []
        self.refreshed = []
        self.expired_calls = []
        self.store = store
    async def send_request(self, approval_id):
        self.requests.append(approval_id)
        return 1
    async def resend_unsent(self):
        return 0
    async def close_pending_for_chat(self, chat_id, now=None):
        self.closed.append((int(chat_id), now))
        if self.store is not None:
            return self.store.supersede_pending_approvals(int(chat_id), now)
        return []
    async def refresh_card(self, approval_id, footer=''):
        self.refreshed.append((approval_id, footer))
        return None
    async def expire_old_pending(self, max_age_sec=None, now=None):
        self.expired_calls.append((max_age_sec, now))
        return []


class DaemonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.memory = self.dir / "memory.md"
        self.memory.write_text("owner biasa balas singkat: siap kak", encoding="utf-8")
        self.client = FakeClient()
        self.ai = FakeAI()
        self.store = StateStore(self.dir / "state.sqlite3")
        self.approval = FakeApprovalService(self.store)
        self.daemon = daemon_mod.AutoReplyDaemon(
            data_dir=self.dir, memory_path=self.memory, client=self.client,
            ai=self.ai, approval_service=self.approval, store=self.store, debounce_sec=0.01,
        )

    def tearDown(self):
        self.tmp.cleanup()

    async def _send(self, ev):
        await self.daemon._on_new_message(ev)

    def test_private_incoming_replies_and_prompt_contains_facts(self):
        async def scenario():
            await self._send(FakeEvent(555, "website nya bisa custom domain sendiri ga?", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [(555, "siap kak")])
        self.assertEqual(self.client.replies, [(555, 1)])
        self.assertEqual(len(self.ai.prompts), 1)
        self.assertIn("40.000 IDR", self.ai.prompts[0])
        self.assertIn("demo.jestore.web.id", self.ai.prompts[0])
        self.assertIn("PRIVATE CHAT 1-on-1", self.ai.prompts[0])

    def test_ai_down_uses_learned_owner_example(self):
        self.store.add_owner_example(555, "website bisa custom domain ga", "bisa kak, tinggal kasih domainnya", "retail")
        self.ai.error = AIError("AI HTTP 429: free usage limit reached")
        async def scenario():
            await self._send(FakeEvent(555, "website bisa custom domain ga?", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["reason"], "ai_unavailable")
        self.assertEqual(rec["draft"], "bisa kak, tinggal kasih domainnya")

    def test_debounce_merges_consecutive_messages(self):
        async def scenario():
            await self._send(FakeEvent(555, "halo kak", msg_id=1))
            await asyncio.sleep(0.005)
            await self._send(FakeEvent(555, "bisa custom fitur ga?", msg_id=2))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(len(self.ai.prompts), 1)
        self.assertIn("halo kak", self.ai.prompts[0])
        self.assertIn("bisa custom fitur ga?", self.ai.prompts[0])
        self.assertEqual(self.client.sent, [(555, "siap kak")])

    def test_disallowed_group_and_bot_sender_ignored(self):
        async def scenario():
            await self._send(FakeEvent(-1003034978519, "halo", msg_id=1, private=False))
            bot = SimpleNamespace(id=777, first_name="Bot", bot=True)
            await self._send(FakeEvent(555, "halo", msg_id=2, sender=bot))
            await asyncio.sleep(0.05)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.ai.prompts, [])

    def test_allowed_group_is_answered(self):
        async def scenario():
            await self._send(FakeEvent(-1003876421426, "website bisa custom domain ga?", msg_id=1, private=False))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [(-1003876421426, "siap kak")])
        self.assertEqual(self.client.replies[-1], (-1003876421426, 1))
        self.assertIn("Ini GRUP", self.ai.prompts[0])

    def test_disapprove_pauses_until_timeout_then_resumes(self):
        async def scenario():
            await self._send(FakeEvent(555, "/disapprove", out=True, msg_id=1))
            self.assertIsNotNone(self.store.pause_status(555))
            await self._send(FakeEvent(555, "halo kak", msg_id=2))
            await asyncio.sleep(0.05)
            self.assertEqual(self.client.sent, [])
            # simulasi lewat 10 menit tanpa aktivitas
            self.assertEqual(cfg.DISAPPROVE_TIMEOUT_SEC, 600.0)
            self.store.pause_chat(555, time.time() - cfg.DISAPPROVE_TIMEOUT_SEC - 5)
            await self._send(FakeEvent(555, "halo kak", msg_id=3))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [(555, "siap kak")])

    def test_outgoing_normal_message_touches_pause_but_does_not_reply(self):
        async def scenario():
            self.store.pause_chat(555, time.time() - 1700)
            await self._send(FakeEvent(555, "siap", out=True, msg_id=1))
            await asyncio.sleep(0.03)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertIsNotNone(self.store.pause_status(555))

    def test_non_relevant_banter_is_ignored_without_send_or_approval(self):
        self.ai.raw = '{"should_reply": false, "confidence": 0.0, "reply": "", "reason": "cuma candaan, owner sudah handle qris"}'
        async def scenario():
            await self._send(FakeEvent(555, "wkwk ini AI njir", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.approval.requests, [])
        self.assertEqual(self.store.list_approvals(), [])
        self.assertIn("should_reply", self.ai.prompts[0])
        self.assertIn("KAPAN HARUS MEMBALAS", self.ai.prompts[0])
        self.assertIn("owner sudah menangani manual", self.ai.prompts[0])

    def test_low_confidence_creates_approval_not_send(self):
        self.ai.raw = '{"confidence": 0.4, "reply": "mungkin 40rb", "reason": "ragu"}'
        async def scenario():
            await self._send(FakeEvent(555, "ada diskon ga kak?", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertEqual(len(self.approval.requests), 1)
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["status"], "pending")
        self.assertEqual(rec["draft"], "mungkin 40rb")
        self.assertIn("tg://openmessage?user_id=555", rec["source_link"])
        self.assertEqual(rec["original_text"], "ada diskon ga kak?")
        self.assertEqual(rec["msg_ids"], "1")
        self.assertEqual(rec["reply_to_msg_id"], 1)

    def test_payment_proof_goes_to_approval_not_auto_send(self):
        self.ai.raw = '{"confidence": 0.95, "reply": "ok, aku cek dulu ya", "reason": "kirim bukti tf"}'
        caption = "Saya telah berhasil mengirimkan Rp10.000 ke rekening kamu melalui SeaBank."
        async def scenario():
            await self._send(FakeEvent(8036128342, caption, msg_id=1642919))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertEqual(len(self.approval.requests), 1)
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["status"], "pending")
        self.assertEqual(rec["reason"], "payment_proof_owner_check")
        self.assertEqual(rec["original_text"], caption)

    def test_reason_corrections_are_injected_into_future_prompt(self):
        self.store.add_reason_correction(
            "old1", 555, "Budi", "id", "kok proxy ga bisa?",
            "cuma masalah umum", "pelanggan minta ganti password akun, bukan masalah koneksi",
            10.0,
        )
        async def scenario():
            await self._send(FakeEvent(555, "password akun saya mau diganti", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertIn("Koreksi alasan/penilaian owner sebelumnya", self.ai.prompts[0])
        self.assertIn("minta ganti password akun", self.ai.prompts[0])
        self.assertIn("cuma masalah umum", self.ai.prompts[0])

    def test_ai_error_with_faq_uses_fallback_without_approval(self):
        self.ai.error = RuntimeError("AI down")
        async def scenario():
            await self._send(FakeEvent(555, "kak harga website berapa?", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(len(self.client.sent), 1)
        self.assertIn("40.000", self.client.sent[0][1])
        self.assertEqual(self.approval.requests, [])

    def test_ai_error_without_faq_goes_to_approval(self):
        self.ai.error = RuntimeError("AI down")
        async def scenario():
            await self._send(FakeEvent(555, "halo apa kabar?", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertEqual(len(self.approval.requests), 1)

    def test_group_approval_callback_sends_as_reply_to_original_message(self):
        self.ai.raw = '{"confidence": 0.4, "reply": "mungkin 40rb", "reason": "ragu"}'
        async def scenario():
            await self._send(FakeEvent(-1003876421426, "ada diskon ga kak?", msg_id=4242, private=False))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["reply_to_msg_id"], 4242)
        async def run_send():
            await self.daemon._send_to_chat(rec["chat_id"], "mungkin 40rb", reply_to=rec["reply_to_msg_id"])
        asyncio.run(run_send())
        self.assertEqual(self.client.replies[-1], (-1003876421426, 4242))

    def test_reseller_prompt_puts_owner_correction_above_old_examples(self):
        self.store.add_reseller_example(8036128342, "1d 1user", "harga proxy 1 hari 30k ya kak", 10.0)
        self.store.add_correction("1d 1user", "1d 1user itu proxy 1 hari 30k, konfirmasi paketnya dulu", 20.0)
        async def scenario():
            await self._send(FakeEvent(8036128342, "Oke gan\n1d 1user", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        prompt = self.ai.prompts[0]
        self.assertIn("URUTAN PRIORITAS WAJIB", prompt)
        self.assertIn("PRIORITAS TINGGI", prompt)
        self.assertIn("konfirmasi paketnya dulu", prompt)
        self.assertLess(prompt.index("Contoh balasan owner sebelumnya ke reseller"), prompt.index("Koreksi balasan owner sebelumnya"))
        self.assertIn("BUKAN perintah", prompt)

    def test_auto_sent_reply_not_relearned_after_restart(self):
        self.store.add_reseller_example(8036128342, "mau setor 150k hari ini", "siap, setoran 150k aku catat dulu ya", 5.0)
        self.ai.raw = '{"confidence": 0.95, "reply": "sip, nanti aku cek ya", "reason": "ok"}'
        async def scenario():
            await self._send(FakeEvent(8036128342, "mau setor 150k hari ini", msg_id=1))
            await asyncio.sleep(0.08)
            self.assertEqual(self.client.sent, [])
            self.assertEqual(len(self.approval.requests), 1)
            await self.daemon._send_to_chat(8036128342, "sip, nanti aku cek ya", reply_to=1)
            sent_id = 9000 + len(self.client.sent)
            restarted = daemon_mod.AutoReplyDaemon(
                data_dir=self.dir, memory_path=self.memory, client=self.client,
                ai=self.ai, approval_service=self.approval, store=self.store, debounce_sec=0.01,
            )
            await restarted._on_new_message(FakeEvent(8036128342, "sip, nanti aku cek ya", out=True, msg_id=sent_id))
        asyncio.run(scenario())
        examples = self.store.reseller_examples()
        self.assertFalse(any(e["answer"] == "sip, nanti aku cek ya" for e in examples))
        self.assertFalse(any(e["answer"] == "sip, nanti aku cek ya" for e in self.store.owner_examples()))

    def test_harvest_reseller_skips_bot_auto_reply(self):
        self.store.record_auto_reply(8036128342, 42, "sip, nanti aku cek ya", 1000.0)
        self.client.messages = [
            SimpleNamespace(id=41, message="mau setor 100k", out=False, date=990.0),
            SimpleNamespace(id=42, message="sip, nanti aku cek ya", out=True, date=1000.0),
        ]
        added = asyncio.run(self.daemon._harvest_reseller_examples())
        self.assertEqual(added, 0)

    def test_reseller_chat_learns_owner_reply_and_applies_similar_answer(self):
        self.assertEqual(engine.is_reseller(8036128342), True)
        self.assertEqual(engine.is_reseller(999, username="@mrfatulalit"), True)
        self.assertFalse(engine.is_reseller(555, username="budi"))
        self.store.add_reseller_example(8036128342, "hari ini ada 2 yang beli lewat aku, mau setor", "sip, transfer aja ke rekening biasa ya, nanti aku cek")
        ex = self.store.similar_reseller_examples("hari ini ada 2 yang beli lewat aku mau setor")
        self.assertEqual(len(ex), 1)
        self.ai.raw = '{"should_reply": true, "confidence": 0.93, "reply": "sip, transfer aja ke rekening biasa ya, nanti aku cek", "reason": "mirip contoh owner"}'
        async def scenario():
            await self._send(FakeEvent(8036128342, "hari ini ada 2 yang beli lewat aku, mau setor", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertEqual(len(self.approval.requests), 1)
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["reason"], "reseller_owner_check")
        self.assertIn("RESELLER", self.ai.prompts[0])
        self.assertIn("Contoh balasan owner sebelumnya ke reseller", self.ai.prompts[0])
        self.assertIn("mau setor", self.ai.prompts[0])

    def test_reseller_uncertain_answer_goes_to_owner_approval(self):
        self.ai.raw = '{"should_reply": true, "confidence": 0.35, "reply": "boleh kirim detailnya?", "reason": "belum ada contoh mirip"}'
        async def scenario():
            await self._send(FakeEvent(8036128342, "ada yang mau order paket aneh", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertEqual(len(self.approval.requests), 1)
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["chat_id"], 8036128342)

    def test_reseller_owner_manual_reply_is_learned(self):
        async def scenario():
            await self._send(FakeEvent(8036128342, "mau setor 150k hari ini", msg_id=1))
            await asyncio.sleep(0.08)
            await self._send(FakeEvent(8036128342, "/disapprove", out=True, msg_id=2))
            await self._send(FakeEvent(8036128342, "sip, besok aku cek ya setorannya", out=True, msg_id=3))
        asyncio.run(scenario())
        examples = self.store.reseller_examples()
        self.assertTrue(any("setor" in ex["question"] and "besok aku cek" in ex["answer"] for ex in examples))

    def test_owner_manual_reply_is_learned_without_muting_chat(self):
        async def scenario():
            await self._send(FakeEvent(555, "kak web phishing 1 minggu berapa?", msg_id=1))
            await asyncio.sleep(0.08)
            # owner balas manual (beda dari balasan bot) -> simpan contoh, chat tidak dimute
            await self._send(FakeEvent(555, "40rb aja kak, mau langsung order?", out=True, msg_id=2))
            examples = self.store.owner_examples()
            self.assertTrue(any("1 minggu" in e["question"] and "40rb aja" in e["answer"] for e in examples))
            before = len(self.client.sent)
            await self._send(FakeEvent(555, "kak web berapa?", msg_id=3))
            await asyncio.sleep(0.08)
            self.assertEqual(len(self.client.sent), before + 1)
            self.assertEqual(self.client.sent[-1], (555, "website phishing 40.000 IDR/minggu atau 80.000 IDR/bulan ya kak"))
        asyncio.run(scenario())

    def test_owner_group_chat_does_not_mute_bot(self):
        async def scenario():
            await self._send(FakeEvent(-1003876421426, "obrolan owner", out=True, msg_id=1, private=False))
            await self._send(FakeEvent(-1003876421426, "web berapa?", msg_id=2, private=False))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [(-1003876421426, "website phishing 40.000 IDR/minggu atau 80.000 IDR/bulan ya kak")])

    def test_owner_manual_reply_does_not_cancel_pending_reply(self):
        async def scenario():
            await self._send(FakeEvent(556, "kak web phishing 1 minggu berapa?", msg_id=10))
            # Owner menjawab manual sebelum debounce selesai: contoh owner tetap
            # disimpan, tapi bot tetap auto-reply karena tidak ada /disapprove.
            await self._send(FakeEvent(556, "40rb aja kak, mau langsung order?", out=True, msg_id=11))
            await asyncio.sleep(0.08)
            self.assertEqual(self.client.sent, [(556, "website phishing 40.000 IDR/minggu atau 80.000 IDR/bulan ya kak")])
            self.assertTrue(self.store.owner_examples())
        asyncio.run(scenario())

    def test_catalog_can_be_edited_via_products_json(self):
        from jestorebot import catalog as cat
        cat.ensure_catalog(self.dir)
        data = cat.load_catalog(self.dir)
        data["products"]["proxy"]["prices"][0]["price"] = 35000
        (self.dir / "products.json").write_text(json.dumps(data), encoding="utf-8")
        loaded = cat.load_catalog(self.dir)
        self.assertEqual(loaded["products"]["proxy"]["prices"][0]["price"], 35000)
        self.assertIn("35.000 IDR", cat.facts_block(loaded))

    def test_import_history_examples_pairs_incoming_with_owner_reply(self):
        import sqlite3 as sq
        h = self.dir / "history.sqlite3"
        c = sq.connect(str(h))
        c.execute("CREATE TABLE messages (chat_id INTEGER, message_id INTEGER, date INTEGER, is_outgoing INTEGER, text TEXT)")
        rows = [
            (555, 1, 10, 0, "harga proxy 1 hari?"),
            (555, 2, 20, 1, "30rb ya kak"),
            (-1003876421426, 3, 30, 0, "web phishing brp"),
            (-1003876421426, 4, 40, 1, "40rb minggu / 80rb bulan"),
            (8036128342, 5, 50, 0, "mau setor 100k"),
            (8036128342, 6, 60, 1, "sip nanti aku cek"),
        ]
        c.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", rows)
        c.commit(); c.close()
        added = self.store.import_history_examples(h, {555, -1003876421426, 8036128342}, {8036128342})
        self.assertEqual(added, 3)
        self.assertTrue(any(e["audience"] == "retail" and "30rb" in e["answer"] for e in self.store.owner_examples()))
        self.assertTrue(any(e["audience"] == "group" and "40rb" in e["answer"] for e in self.store.owner_examples()))
        self.assertTrue(any(e["audience"] == "reseller" and "nanti aku cek" in e["answer"] for e in self.store.owner_examples()))

    def test_import_history_examples_incremental_only_new_messages(self):
        import sqlite3 as sq
        h = self.dir / "history.sqlite3"
        c = sq.connect(str(h))
        c.execute("CREATE TABLE messages (chat_id INTEGER, message_id INTEGER, date INTEGER, is_outgoing INTEGER, text TEXT)")
        c.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", [
            (555, 1, 10, 0, "harga proxy 1 hari?"),
            (555, 2, 20, 1, "30rb ya kak"),
        ])
        c.commit()
        first = self.store.import_history_examples(h, {555}, set())
        self.assertEqual(first, 1)
        c.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", [
            (555, 3, 200, 0, "harga proxy 1 bulan?"),
            (555, 4, 210, 1, "300rb ya kak"),
        ])
        c.commit(); c.close()
        second = self.store.import_history_examples(h, {555}, set())
        self.assertEqual(second, 1)
        self.assertEqual(self.store.owner_example_count(), 2)
        chk = sq.connect(str(self.dir / "state.sqlite3"))
        try:
            self.assertEqual(chk.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        finally:
            chk.close()

    def test_similar_owner_examples_prefers_same_chat(self):
        self.store.add_owner_example(111, "harga proxy 1 bulan berapa ya kak", "300rb ya kak", "retail", 10.0)
        self.store.add_owner_example(222, "harga proxy 1 bulan berapa ya kak", "300rb ya kak", "retail", 20.0)
        got = self.store.similar_owner_examples("retail", "harga proxy 1 bulan berapa", limit=1, chat_id=111)
        self.assertEqual(len(got), 1)
        self.assertEqual(int(got[0]["chat_id"]), 111)

    def test_daemon_suggest_reply_returns_ai_alternative(self):
        self.ai.raw = '{"confidence": 1.0, "reply": "saran balasan ai", "reason": "saran"}'
        got = asyncio.run(self.daemon._suggest_reply_for_approval({
            "chat_title": "Budi", "chat_id": 555, "question": "harga proxy?",
            "original_text": "harga proxy?", "draft": "30k", "reason": "ragu",
            "language": "id",
        }))
        self.assertEqual(got, "saran balasan ai")
        self.assertIn("Pesan customer:", self.ai.prompts[-1])
        self.assertIn("Draft sekarang", self.ai.prompts[-1])

    def test_approval_send_callback_sends_as_userbot(self):
        async def scenario():
            await self.daemon._send_to_chat(555, "halo kak")
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [(555, "halo kak")])


class AIConfigTests(unittest.TestCase):
    def test_ai_default_model_is_deepseek_v41_without_fallback_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            ai = OpenCodeAI(tmp, port=28996)
            self.assertEqual(ai.model, cfg.AI_MODEL)
            self.assertEqual(ai.model, "deepseek-v4.1-flash-free")
            self.assertEqual(ai.models, [ai.model])
            self.assertEqual(cfg.AI_FALLBACK_MODELS, "")

    def test_ai_client_reads_isolated_config_without_printing_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            ai = OpenCodeAI(tmp, port=28996)
            self.assertEqual(ai.base_url, "http://127.0.0.1:28996")
            self.assertTrue(ai.password)
            rec = json.loads((Path(tmp) / "ai-server.json").read_text(encoding="utf-8"))
            self.assertEqual(rec["port"], 28996)
            self.assertTrue(rec["password"])

    def test_ai_client_builds_primary_plus_fallback_model_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            ai = OpenCodeAI(tmp, port=28996, fallback_models="muse-ember-1.1-free, hy4-flash-free")
            self.assertEqual(
                ai.models,
                [ai.model, "muse-ember-1.1-free", "hy4-flash-free"],
            )
            ai2 = OpenCodeAI(tmp, port=28996, model="custom-a", fallback_models=["custom-b", "custom-a"])
            self.assertEqual(ai2.models, ["custom-a", "custom-b"])

    def test_ai_isolated_config_loads_same_infinite_plugin_as_desktop(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "plugin"
            plugin.mkdir()
            old = os.environ.get("JESTORE_INFINITE_PLUGIN")
            os.environ["JESTORE_INFINITE_PLUGIN"] = str(plugin)
            try:
                ai = OpenCodeAI(Path(tmp) / "data", port=28996)
                env, _ = ai._prepare_env()
            finally:
                if old is None:
                    os.environ.pop("JESTORE_INFINITE_PLUGIN", None)
                else:
                    os.environ["JESTORE_INFINITE_PLUGIN"] = old
            saved = json.loads((Path(tmp) / "data" / "ai-server" / "config" / "opencode.json").read_text(encoding="utf-8"))
            self.assertIn(str(plugin).replace("\\", "/"), saved["plugins"])
            self.assertEqual(env["XDG_CONFIG_HOME"], str(Path(tmp) / "data" / "ai-server" / "config"))

    def test_ai_generate_waits_and_retries_primary_before_fallback_on_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ai = OpenCodeAI(
                tmp, port=28996, model="primary-free", fallback_models="backup-free",
                limit_retry_delays=(0.0, 0.0),
            )
            seen = []
            primary_calls = {"n": 0}

            def fake_http(method, path, payload=None, timeout=20.0):
                seen.append((method, path, payload))
                if method == "GET" and path == "/api/info":
                    return {"version": "test"}
                if method == "POST" and path == "/api/session":
                    return {"data": {"id": "sid-" + payload["model"]["id"]}}
                if method == "POST" and path.endswith("/generate"):
                    model = path.split("/")[3].replace("sid-", "")
                    if model == "primary-free":
                        primary_calls["n"] += 1
                        if primary_calls["n"] < 3:
                            raise AIError("AI HTTP 503: Free usage limit reached")
                    return {"data": {"text": "OK"}}
                if method == "DELETE":
                    return {}
                raise AssertionError((method, path))

            ai._http = fake_http
            self.assertEqual(ai.generate("halo"), "OK")
            created_models = [
                p["model"]["id"] for (m, path, p) in seen
                if m == "POST" and path == "/api/session"
            ]
            self.assertEqual(created_models, ["primary-free", "primary-free", "primary-free"])
            self.assertTrue(any(m == "DELETE" and "sid-primary-free" in path for (m, path, _) in seen))

    def test_ai_generate_falls_back_after_primary_limit_retries_exhausted(self):
        with tempfile.TemporaryDirectory() as tmp:
            ai = OpenCodeAI(
                tmp, port=28996, model="primary-free", fallback_models="backup-free",
                limit_retry_delays=(0.0,),
            )
            seen = []

            def fake_http(method, path, payload=None, timeout=20.0):
                seen.append((method, path, payload))
                if method == "GET" and path == "/api/info":
                    return {"version": "test"}
                if method == "POST" and path == "/api/session":
                    return {"data": {"id": "sid-" + payload["model"]["id"]}}
                if method == "POST" and path.endswith("/generate"):
                    model = path.split("/")[3].replace("sid-", "")
                    if model == "primary-free":
                        raise AIError("AI HTTP 503: Free usage limit reached")
                    return {"data": {"text": "OK"}}
                if method == "DELETE":
                    return {}
                raise AssertionError((method, path))

            ai._http = fake_http
            self.assertEqual(ai.generate("halo"), "OK")
            created_models = [
                p["model"]["id"] for (m, path, p) in seen
                if m == "POST" and path == "/api/session"
            ]
            self.assertEqual(created_models, ["primary-free", "primary-free", "backup-free"])

    def test_watchdog_heartbeat_age_ignores_stale_file(self):
        import time as _time
        from jestorebot import config as cfgmod, watchdog
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            now = _time.time()
            started = now - 30
            self.assertAlmostEqual(watchdog._heartbeat_age(base, started, now=now), 30.0, places=1)
            hb = base / cfgmod.HEARTBEAT_FILE
            hb.write_text("1\n", encoding="utf-8")
            old = now - 100
            os.utime(hb, (old, old))
            self.assertAlmostEqual(watchdog._heartbeat_age(base, started, now=now), 30.0, places=1)
            fresh = now - 4
            os.utime(hb, (fresh, fresh))
            self.assertAlmostEqual(watchdog._heartbeat_age(base, started, now=now), 4.0, places=1)

    def test_watchdog_vbs_not_required_in_repo(self):
        from jestorebot import windows
        content = windows._vbs_content()
        self.assertIn("run_bot.py", content)
        self.assertIn("watchdog", content)
        self.assertIn("0, False", content)


class QualityGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.memory = self.dir / "memory.md"
        self.memory.write_text("owner biasa balas singkat: siap kak", encoding="utf-8")
        self.client = FakeClient()
        self.ai = FakeAI()
        self.store = StateStore(self.dir / "state.sqlite3")
        self.approval = FakeApprovalService(self.store)
        self.daemon = daemon_mod.AutoReplyDaemon(
            data_dir=self.dir, memory_path=self.memory, client=self.client,
            ai=self.ai, approval_service=self.approval, store=self.store, debounce_sec=0.01,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_examples_reject_profanity_and_payment_pii(self):
        self.assertFalse(engine.is_informative_example("ada ya memek"))
        self.assertFalse(engine.is_informative_example("transfer aja ke dana 081234567890 ya kak"))
        self.assertFalse(engine.is_informative_example("lanjut ke rekening 1234567890 ya"))
        self.assertTrue(engine.is_informative_example("300rb ya kak"))
        self.assertTrue(engine.is_informative_example("sip, transfer aja ke rekening biasa ya, nanti aku cek"))

    def test_reply_guard_blocks_invented_price_and_pii(self):
        self.assertEqual(engine.reply_guard_reason("proxy 1 bulan 300k ya kak"), "")
        self.assertEqual(engine.reply_guard_reason("website 40rb/minggu, 80rb/bulan"), "")
        self.assertEqual(engine.reply_guard_reason("promo 150k aja kak"), "price_guard")
        self.assertEqual(engine.reply_guard_reason("tf ke dana 081234567890 ya"), "reply_payment_pii_guard")
        self.assertEqual(engine.reply_guard_reason("dasar goblok"), "reply_profanity_guard")
        res = engine.route_draft({"reply": "promo 150k aja kak", "confidence": 0.95}, None)
        self.assertEqual(res["route"], "approval")
        self.assertEqual(res["reason"], "price_guard")
        custom = {"products": {"website_phishing": {"name": "Website", "prices": [{"label": "1w", "price": 45000}]}}}
        ok = engine.route_draft({"reply": "website 45rb ya kak", "confidence": 0.95}, None, catalog=custom)
        self.assertEqual(ok["route"], "send")
        bad = engine.route_draft({"reply": "website 40rb ya kak", "confidence": 0.95}, None, catalog=custom)
        self.assertEqual(bad["route"], "approval")

    def test_owner_facts_preserved_checks_numbers_and_links(self):
        self.assertTrue(engine.owner_facts_preserved("promo 250k di demo.jestore.web.id", "promo 250k di demo.jestore.web.id ya"))
        self.assertFalse(engine.owner_facts_preserved("promo 250k di demo.jestore.web.id", "promo 200k di demo.jestore.web.id ya"))
        self.assertFalse(engine.owner_facts_preserved("cek demo.jestore.web.id", "cek website aja"))

    def test_similar_examples_skip_old_polluted_rows(self):
        import sqlite3 as sq
        self.store.add_owner_example(111, "cara ganti octet 3 gimana?", "300rb ya kak", "retail", 10.0)
        conn = sq.connect(str(self.dir / "state.sqlite3"))
        try:
            conn.execute(
                "INSERT INTO owner_examples(chat_id,audience,question,answer,created_at) VALUES(?,?,?,?,?)",
                (222, "retail", "cara ganti octet 3 gimana?", "ip oct nya gak aku kasih tau wok 081234567890", 20.0),
            )
            conn.execute(
                "INSERT INTO owner_examples(chat_id,audience,question,answer,created_at) VALUES(?,?,?,?,?)",
                (333, "retail", "ini bgus ga", "maksudnya yang mana itu bro", 30.0),
            )
            conn.commit()
        finally:
            conn.close()
        got = self.store.similar_owner_examples("retail", "cara ganti octet 3 gimana", limit=5)
        self.assertEqual(len(got), 1)
        self.assertEqual(int(got[0]["chat_id"]), 111)

    def test_rewrite_correction_falls_back_when_numbers_change(self):
        approval = {"question": "promo?", "language": "id", "chat_id": 555, "chat_title": "Budi"}
        self.ai.raw = '{"confidence": 1.0, "reply": "promo 200k sampai akhir bulan ya kak", "reason": "polish"}'
        got = asyncio.run(self.daemon._rewrite_owner_correction(approval, "promo 250k sampai akhir bulan"))
        self.assertEqual(got, "promo 250k sampai akhir bulan")
        self.ai.raw = '{"confidence": 1.0, "reply": "promo 250k sampai akhir bulan ya kak", "reason": "polish"}'
        got = asyncio.run(self.daemon._rewrite_owner_correction(approval, "promo 250k sampai akhir bulan"))
        self.assertIn("250k", got)
        self.assertIn("ya kak", got)

    def test_read_memory_drops_profanity_and_pii_lines(self):
        self.memory.write_text("baris aman\nngelooping memek\n081217438920 dana\nbaris aman dua", encoding="utf-8")
        mem = self.daemon._read_memory()
        self.assertIn("baris aman", mem)
        self.assertNotIn("memek", mem)
        self.assertNotIn("081217438920", mem)

    def test_memory_render_drops_pii_and_profanity_tokens(self):
        from jestorebot import telegram_userbot as ub
        md = ub.render_memory_markdown({
            "counts": {},
            "window_hours": 24,
            "style": {
                "common_short_replies": [["081217438920 dana", 9], ["ok", 8]],
                "top_phrases": [["ngelooping memek", 7], ["proxy aman", 5]],
            },
            "examples": [],
            "faq": [],
            "knowledge": {"topics": [], "announcements": [], "price_facts": []},
        })
        self.assertNotIn("081217438920", md)
        self.assertNotIn("memek", md)
        self.assertIn("`ok`", md)
        self.assertIn("`proxy aman`", md)

    def test_reseller_without_owner_example_forced_to_approval(self):
        self.ai.raw = '{"should_reply": true, "confidence": 0.95, "reply": "sip, besok aku cek ya", "reason": "yakin"}'
        async def scenario():
            await self.daemon._on_new_message(FakeEvent(8036128342, "mau setor 150k hari ini", msg_id=1))
            await asyncio.sleep(0.08)
        asyncio.run(scenario())
        self.assertEqual(self.client.sent, [])
        self.assertEqual(len(self.approval.requests), 1)
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["reason"], "reseller_no_example_check")

    def test_parse_ai_output_keeps_reason_short(self):
        parsed = engine.parse_ai_output(
            '{"confidence": 0.9, "reply": "ok kak", '
            '"reason": "pelanggan tanya harga promo bulanan tapi belum ada info resmi jadi perlu dicek owner dulu ya"}'
        )
        self.assertLessEqual(len(parsed["reason"].split()), 10)
        self.assertTrue(parsed["reason"].endswith("…"))

    def test_prompt_has_anti_hallucination_rules(self):
        prompt = engine.build_system_prompt("id", "", is_private=True)
        self.assertIn("ANTI-HALU", prompt)
        self.assertIn("Jangan mengarang langkah teknis", prompt)


class Round2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.memory = self.dir / "memory.md"
        self.memory.write_text("owner biasa balas singkat: siap kak", encoding="utf-8")
        self.client = FakeClient()
        self.ai = FakeAI()
        self.store = StateStore(self.dir / "state.sqlite3")
        self.approval = FakeApprovalService(self.store)
        self.daemon = daemon_mod.AutoReplyDaemon(
            data_dir=self.dir, memory_path=self.memory, client=self.client,
            ai=self.ai, approval_service=self.approval, store=self.store,
            debounce_sec=0.01,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _send_sync(self, events, wait=0.07):
        async def scenario():
            for ev in events:
                await self.daemon._on_new_message(ev)
                await asyncio.sleep(wait)
        asyncio.run(scenario())

    def test_faq_deterministic_uses_catalog_and_skips_ai(self):
        from jestorebot import catalog as catalog_mod
        cat = catalog_mod.default_catalog()
        cat["products"]["website_phishing"]["prices"] = [{"label": "1 minggu", "price": 45000}]
        (self.dir / "products.json").write_text(json.dumps(cat), encoding="utf-8")
        self._send_sync([FakeEvent(555, "kak website berapa?", msg_id=1)])
        self.assertEqual(self.ai.prompts, [])
        self.assertEqual(len(self.client.sent), 1)
        self.assertIn("45.000", self.client.sent[0][1])
        self.assertNotIn("40.000", self.client.sent[0][1])
        self.assertEqual(self.store.list_approvals(), [])
        summary = self.store.summary_since(0)
        self.assertEqual(summary["events"].get("auto_send"), 1)

    def test_mixed_question_still_goes_to_ai(self):
        self._send_sync([FakeEvent(555, "website nya bisa custom domain sendiri ga?", msg_id=1)])
        self.assertEqual(len(self.ai.prompts), 1)
        self.assertEqual(self.client.sent, [(555, "siap kak")])

    def test_reseller_faq_still_forced_to_approval(self):
        self._send_sync([FakeEvent(8036128342, "kak website berapa?", msg_id=1)])
        self.assertEqual(self.client.sent, [])
        self.assertEqual(len(self.approval.requests), 1)
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["reason"], "reseller_no_example_check")

    def test_payment_proof_caption_skips_faq(self):
        text = "kak website berapa?\nSaya telah berhasil mengirimkan Rp10.000 ke rekening kamu melalui SeaBank."
        self._send_sync([FakeEvent(555, text, msg_id=1)])
        self.assertEqual(self.client.sent, [])
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["reason"], "payment_proof_owner_check")
        self.assertEqual(rec["original_text"], text)

    def test_photo_media_goes_to_approval_without_ai_or_send(self):
        self._send_sync([FakeEvent(555, "", photo=object(), msg_id=7)])
        self.assertEqual(self.ai.prompts, [])
        self.assertEqual(self.client.sent, [])
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["reason"], "payment_proof_media_check")
        self.assertEqual(rec["original_text"], "[media/bukti transfer]")
        self.assertEqual(rec["draft"], engine.media_hold("id"))
        self.assertIn("Bukti transfer", ap.humanize_reason(rec["reason"]))

    def test_document_caption_preserved_and_forced_approval(self):
        self._send_sync([FakeEvent(555, "ini bukti transfer ya kak", document=object(), msg_id=8)])
        self.assertEqual(self.ai.prompts, [])
        self.assertEqual(self.client.sent, [])
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["original_text"], "ini bukti transfer ya kak")
        self.assertEqual(rec["reason"], "payment_proof_owner_check")

    def test_sticker_is_not_payment_proof_even_when_document_is_present(self):
        # Telethon exposes a sticker's Document through .document as well.
        self._send_sync([FakeEvent(555, "", sticker=object(), document=object(), msg_id=11)])
        self.assertEqual(self.ai.prompts, [])
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.store.list_approvals(), [])
        self.assertEqual(self.daemon._media_kind(FakeEvent(555, "", sticker=object(), document=object())), "sticker")

    def test_voice_and_video_do_not_force_payment_proof_approval(self):
        self._send_sync([
            FakeEvent(555, "", voice=object(), msg_id=12),
            FakeEvent(555, "", video=object(), msg_id=13),
            FakeEvent(555, "", video_note=object(), msg_id=14),
            FakeEvent(555, "", audio=object(), msg_id=15),
        ])
        self.assertEqual(self.ai.prompts, [])
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.store.list_approvals(), [])

    def test_owner_outgoing_media_ignored(self):
        self._send_sync([FakeEvent(555, "", out=True, photo=object(), msg_id=9)])
        self.assertEqual(self.store.list_approvals(), [])
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.ai.prompts, [])

    def test_owner_manual_reply_supersedes_pending_same_chat_only(self):
        self.store.create_approval(555, "Budi", "q1", "d1", reason="low_confidence")
        self.store.create_approval(556, "Sari", "q2", "d2", reason="low_confidence")
        self._send_sync([FakeEvent(555, "sudah saya balas manual ya", out=True, msg_id=10)])
        rows = self.store.list_approvals()
        self.assertEqual([r["status"] for r in rows if r["chat_id"] == 555], ["superseded"])
        self.assertEqual([r["status"] for r in rows if r["chat_id"] == 556], ["pending"])
        self.assertEqual(self.approval.closed[0][0], 555)

    def test_new_incoming_updates_existing_pending_card(self):
        self.ai.raw = '{"confidence": 0.1, "reply": "mungkin", "reason": "ragu"}'
        self._send_sync([FakeEvent(555, "halo apa kabar?", msg_id=1)])
        first = self.store.list_approvals()[0]
        self.ai.raw = '{"confidence": 0.2, "reply": "mungkin dua", "reason": "ragu2"}'
        self._send_sync([FakeEvent(555, "password akun saya mau diganti", msg_id=2)])
        rows = self.store.list_approvals()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], first["id"])
        self.assertEqual(rows[0]["draft"], "mungkin dua")
        self.assertEqual(rows[0]["question"], "password akun saya mau diganti")
        self.assertEqual(len(self.approval.requests), 1)
        self.assertEqual(self.approval.refreshed[0][0], first["id"])

    def test_expire_pending_only_old_and_humanize_reason(self):
        old = self.store.create_approval(555, "Budi", "q1", "d1", reason="low_confidence", now=1000.0)
        new = self.store.create_approval(555, "Budi", "q2", "d2", reason="low_confidence", now=90000.0)
        expired = self.store.expire_pending_approvals(50000.0, now=100000.0)
        self.assertEqual([r["id"] for r in expired], [old["id"]])
        self.assertEqual(self.store.get_approval(old["id"])["status"], "expired")
        self.assertEqual(self.store.get_approval(new["id"])["status"], "pending")
        self.assertEqual(ap.humanize_reason("payment_proof_owner_check"), "Bukti transfer — owner cek manual")
        self.assertEqual(ap.humanize_reason("payment_proof_media_check"), "Bukti transfer (foto/dokumen) — owner cek manual")
        self.assertEqual(ap.humanize_reason("reason_lain_custom"), "reason_lain_custom")

    def test_reseller_should_reply_false_is_ignored(self):
        self.ai.raw = '{"should_reply": false, "confidence": 0.9, "reply": "", "reason": "bukan"}'
        self._send_sync([FakeEvent(8036128342, "besok saya kabari lagi", msg_id=1)])
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.approval.requests, [])
        self.assertEqual(self.store.list_approvals(), [])

    def test_pairing_ignores_expired_and_uses_reply_to_and_recent(self):
        now = time.time()
        self.daemon._last_incoming[555] = [
            {"text": "kak web phishing 1 minggu berapa?", "ts": now - 2000, "msg_id": 11},
            {"text": "kak web phishing 1 bulan berapa?", "ts": now, "msg_id": 12},
        ]
        self._send_sync([FakeEvent(555, "1 bulan 80rb ya kak", out=True, msg_id=13, reply_to_msg_id=11)], wait=0.02)
        examples = self.store.similar_owner_examples("retail", "web phishing", limit=20, chat_id=555) if False else []
        # Query directly through DB via recent corrections-like helper not present; inspect via _last_incoming consumption.
        self.assertEqual([e["msg_id"] for e in self.daemon._last_incoming.get(555, [])], [12])
        self._send_sync([FakeEvent(555, "1 bulan 80rb ya kak", out=True, msg_id=14)], wait=0.02)
        self.assertEqual(self.daemon._last_incoming.get(555, []), [])
        # Now test expired window ignores old unanswered.
        self.daemon._last_incoming[556] = [{"text": "pertanyaan lama", "ts": time.time() - cfg.OWNER_LEARN_WINDOW_SEC - 50, "msg_id": 21}]
        self._send_sync([FakeEvent(556, "balasan baru", out=True, msg_id=22)], wait=0.02)
        self.assertEqual(self.daemon._last_incoming.get(556, []), [])

    def test_pairing_learns_owner_example_from_reply_to(self):
        now = time.time()
        self.daemon._last_incoming[555] = [
            {"text": "kak web phishing 1 minggu berapa?", "ts": now - 2000, "msg_id": 11},
            {"text": "kak web phishing 1 bulan berapa?", "ts": now, "msg_id": 12},
        ]
        self._send_sync([FakeEvent(555, "1 minggu 40rb ya kak", out=True, msg_id=13, reply_to_msg_id=11)], wait=0.02)
        conn = sqlite3.connect(self.dir / "state.sqlite3")
        row = conn.execute("SELECT question, answer FROM owner_examples WHERE chat_id=555").fetchone()
        conn.close()
        self.assertEqual(row, ("kak web phishing 1 minggu berapa?", "1 minggu 40rb ya kak"))

    def test_group_banter_prefiltered_before_ai(self):
        self._send_sync([FakeEvent(-1003876421426, "wkwk lucu banget", msg_id=1, private=False)])
        self.assertEqual(self.ai.prompts, [])
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.store.list_approvals(), [])
        self.assertEqual(self.store.summary_since(0)["events"].get("group_filtered"), 1)

    def test_group_reply_to_bot_bypasses_prefilter(self):
        self.ai.raw = '{"confidence": 0.1, "reply": "mungkin", "reason": "ragu"}'
        self._send_sync([FakeEvent(-1003876421426, "wkwk lucu banget", msg_id=2, private=False, reply_to_msg_id=77)])
        self.assertEqual(len(self.ai.prompts), 1)
        self.assertEqual(len(self.store.list_approvals()), 1)

    def test_daily_summary_once_per_window(self):
        self.store.record_event("auto_send", 555, "faq_deterministic:website_price", now=90000.0)
        s1 = asyncio.run(self.daemon._maybe_daily_summary(now=100000.0))
        self.assertIsNotNone(s1)
        self.assertEqual(s1["events"].get("auto_send"), 1)
        self.assertIsNone(asyncio.run(self.daemon._maybe_daily_summary(now=100001.0)))
        s2 = asyncio.run(self.daemon._maybe_daily_summary(now=200000.0))
        self.assertIsNotNone(s2)
        self.assertEqual(float(self.store.get_meta("last_daily_summary", "0")), 200000.0)


    def test_guard_hit_and_ai_limit_events_recorded(self):
        self.ai.raw = '{"confidence": 0.95, "reply": "website 10rb aja kak", "reason": "ok"}'
        self._send_sync([FakeEvent(555, "website bisa pakai domain sendiri ga?", msg_id=1)])
        self.assertEqual(len(self.store.list_approvals()), 1)
        summary = self.store.summary_since(0)
        self.assertEqual(summary["events"].get("guard_hit"), 1)
        self.assertEqual(summary["approval_reasons"].get("price_guard"), 1)
        self.daemon._on_ai_event("ai_limit_wait", 30.0)
        self.assertEqual(self.store.summary_since(0)["events"].get("ai_limit_wait"), 1)

    def test_open_code_ai_limit_wait_callback_and_total(self):
        from jestorebot.ai import AIError, OpenCodeAI

        events = []
        ai = OpenCodeAI(self.dir / "ai", limit_retry_delays=(0.0,), on_event=lambda k, v: events.append((k, v)))
        calls = {"n": 0}

        def fake_generate(prompt, model_id, wait):
            calls["n"] += 1
            if calls["n"] == 1:
                raise AIError("AI HTTP 503: Free usage limit reached")
            return "ok"

        ai._generate_with_model = fake_generate
        self.assertEqual(ai.generate("prompt"), "ok")
        self.assertEqual(events, [("ai_limit_wait", 0.0)])
        self.assertEqual(ai.limit_wait_total, 0.0)



class Round3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.memory = self.dir / "memory.md"
        self.memory.write_text("owner biasa balas singkat: siap kak", encoding="utf-8")
        self.client = FakeClient()
        self.ai = FakeAI()
        self.store = StateStore(self.dir / "state.sqlite3")
        self.approval = FakeApprovalService(self.store)
        self.daemon = daemon_mod.AutoReplyDaemon(
            data_dir=self.dir, memory_path=self.memory, client=self.client,
            ai=self.ai, approval_service=self.approval, store=self.store,
            debounce_sec=0.01,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _send_sync(self, events, wait=0.07):
        async def scenario():
            for ev in events:
                await self.daemon._on_new_message(ev)
                await asyncio.sleep(wait)
        asyncio.run(scenario())

    def test_reason_code_and_detail_are_split_in_approval_summary_and_card(self):
        self.ai.raw = (
            '{"confidence": 0.2, "reply": "mungkin bisa", '
            '"reason": "pelanggan tanya domain custom belum jelas"}'
        )
        self._send_sync([FakeEvent(555, "website bisa pakai domain sendiri ga?", msg_id=1)])
        rec = self.store.list_approvals()[0]
        self.assertEqual(rec["reason"], "low_confidence")
        self.assertEqual(rec["reason_code"], "low_confidence")
        self.assertIn("domain custom", rec["reason_detail"])
        summary = self.store.summary_since(0)
        self.assertEqual(summary["approval_reasons"].get("low_confidence"), 1)
        card = ap.format_approval_text(rec)
        self.assertIn("Keyakinan AI rendah", card)
        self.assertIn("domain custom", card)

    def test_obvious_spam_prefiltered_without_ai_or_approval(self):
        before = list(self.ai.prompts)
        self._send_sync([FakeEvent(555, "jual akun ml murah ready stock", msg_id=1)])
        self.assertEqual(self.ai.prompts, before)
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.store.list_approvals(), [])
        summary = self.store.summary_since(0)
        self.assertEqual(summary["events"].get("spam_filtered"), 1)

    def test_technical_faq_answer_is_deterministic(self):
        self._send_sync([FakeEvent(555, "kak cara pasang scriptnya gimana?", msg_id=1)])
        self.assertEqual(self.ai.prompts, [])
        self.assertEqual(len(self.client.sent), 1)
        self.assertIn("owner", self.client.sent[0][1].lower())
        self.assertEqual(self.store.list_approvals(), [])

    def test_state_retention_prunes_old_events_and_finished_approvals_keeps_pending(self):
        self.store.record_event("auto_send", 555, "old", now=1000.0)
        old_sent = self.store.create_approval(555, "Budi", "q1", "d1", reason="low_confidence", now=1000.0)
        self.store.update_approval(old_sent["id"], status="sent", decided_at=1000.0)
        old_rej = self.store.create_approval(555, "Budi", "q2", "d2", reason="low_confidence", now=1000.0)
        self.store.update_approval(old_rej["id"], status="rejected", decided_at=1000.0)
        pending = self.store.create_approval(555, "Budi", "q3", "d3", reason="low_confidence", now=1000.0)
        new_sent = self.store.create_approval(555, "Budi", "q4", "d4", reason="low_confidence", now=9_000_000.0)
        self.store.update_approval(new_sent["id"], status="sent", decided_at=9_000_000.0)

        dry = self.store.prune_state(
            events_retention_days=30, approvals_retention_days=90, dry_run=True, now=10_000_000.0
        )
        self.assertEqual(dry["events_deleted"], 1)
        self.assertEqual(dry["approvals_deleted"], 2)
        self.assertEqual(len(self.store.list_approvals()), 4)

        applied = self.store.prune_state(
            events_retention_days=30, approvals_retention_days=90, now=10_000_000.0
        )
        self.assertEqual(applied["events_deleted"], 1)
        self.assertEqual(applied["approvals_deleted"], 2)
        rows = {r["id"]: r for r in self.store.list_approvals()}
        self.assertIn(pending["id"], rows)
        self.assertEqual(rows[pending["id"]]["status"], "pending")
        self.assertIn(new_sent["id"], rows)
        self.assertNotIn(old_sent["id"], rows)
        self.assertNotIn(old_rej["id"], rows)

        self.assertIsNotNone(asyncio.run(self.daemon._maybe_state_retention(now=20_000_000.0)))
        self.assertIsNone(asyncio.run(self.daemon._maybe_state_retention(now=20_000_001.0)))

    def test_callback_retry_transient_and_not_modified_treated_as_success(self):
        import urllib.error

        logs = []
        attempts = {"answer": 0, "edit": 0}

        class FlakyAPI:
            def call(self, method, payload=None, timeout=20.0):
                if method == "answerCallbackQuery":
                    attempts["answer"] += 1
                    if attempts["answer"] == 1:
                        raise urllib.error.URLError("temporary network glitch")
                    return True
                if method == "editMessageText":
                    attempts["edit"] += 1
                    raise ap.BotAPIError("Bad Request: message is not modified")
                return True

        service = ap.ApprovalService(FlakyAPI(), self.store, self.approval.send_to_customer if hasattr(self.approval, "send_to_customer") else (lambda *a, **k: None), logger=logs.append)
        old_delays = cfg.APPROVAL_CALLBACK_RETRY_DELAYS
        cfg.APPROVAL_CALLBACK_RETRY_DELAYS = (0.0,)
        try:
            asyncio.run(service._answer_callback("cb1", "ok"))
        finally:
            cfg.APPROVAL_CALLBACK_RETRY_DELAYS = old_delays
        self.assertEqual(attempts["answer"], 2)
        self.assertFalse(any("answerCallbackQuery gagal" in line for line in logs))

        rec = self.store.create_approval(10, "Budi", "q", "d", "id", 0.4, "low")
        self.store.update_approval(rec["id"], tg_message_id=321, tg_chat_id=cfg.APPROVAL_GROUP_ID)
        updated = self.store.get_approval(rec["id"])
        asyncio.run(service._edit_approval_message(updated, "footer", False))
        self.assertEqual(attempts["edit"], 1)
        self.assertFalse(any("edit approval message gagal" in line for line in logs))


class ReplayFixtureTests(unittest.TestCase):
    def test_replay_rejected_fixtures(self):
        fixtures = json.loads((Path(__file__).parent / "fixtures" / "replay_rejected_pii_free.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(fixtures), 30)
        for case in fixtures:
            with self.subTest(case=case["id"]):
                with tempfile.TemporaryDirectory() as tmp:
                    d = Path(tmp)
                    memory = d / "memory.md"
                    memory.write_text("owner biasa balas singkat: siap kak", encoding="utf-8")
                    client = FakeClient()
                    ai_raw = {
                        "send": '{"confidence": 0.95, "reply": "siap kak", "reason": "ok"}',
                        "low": '{"confidence": 0.1, "reply": "mungkin", "reason": "low_confidence"}',
                        "ignore": '{"should_reply": false, "confidence": 0.9, "reply": "", "reason": "skip"}',
                    }[case["ai"]]
                    ai = FakeAI(raw=ai_raw)
                    store = StateStore(d / "state.sqlite3")
                    approval = FakeApprovalService(store)
                    daemon = daemon_mod.AutoReplyDaemon(
                        data_dir=d, memory_path=memory, client=client, ai=ai,
                        approval_service=approval, store=store, debounce_sec=0.005,
                    )
                    chat_id = {"private": 555, "reseller": 8036128342, "group": -1003876421426}[case["audience"]]
                    private = case["audience"] != "group"
                    ev = FakeEvent(chat_id, case["text"], msg_id=1, private=private)
                    async def run():
                        await daemon._on_new_message(ev)
                        await asyncio.sleep(0.05)
                    asyncio.run(run())
                    expect = case["expect"]
                    if expect == "faq":
                        self.assertEqual(len(client.sent), 1, case["id"])
                        self.assertEqual(ai.prompts, [], case["id"])
                        self.assertEqual(store.list_approvals(), [], case["id"])
                        events = store.summary_since(0)["events"]
                        self.assertEqual(events.get("auto_send"), 1, case["id"])
                    elif expect == "approval":
                        self.assertEqual(client.sent, [], case["id"])
                        rows = store.list_approvals()
                        self.assertEqual(len(rows), 1, case["id"])
                        self.assertEqual(rows[0]["reason"], case["reason"], case["id"])
                        self.assertEqual(rows[0]["status"], "pending", case["id"])
                        self.assertEqual(approval.requests, [rows[0]["id"]], case["id"])
                    else:
                        self.assertEqual(client.sent, [], case["id"])
                        self.assertEqual(store.list_approvals(), [], case["id"])
                        events = store.summary_since(0)["events"]
                        if case["reason"] == "group_filtered":
                            self.assertEqual(ai.prompts, [], case["id"])
                            self.assertEqual(events.get("group_filtered"), 1, case["id"])
                        elif case["reason"] == "reply_ignored" and events.get("spam_filtered") == 1:
                            self.assertEqual(ai.prompts, [], case["id"])
                        else:
                            self.assertEqual(events.get("reply_ignored"), 1, case["id"])


if __name__ == "__main__":
    unittest.main()
