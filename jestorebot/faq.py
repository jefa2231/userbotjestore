"""Pengetahuan bisnis JeStore yang dikurasi.

Data grup lama masih menyimpan harga lama (120k/300k). Nilai di modul ini
selalu menang; prompt AI dan fallback deterministik memakai angka ini.
"""
from __future__ import annotations

import re

FAQ_ENTRIES: list[dict] = [
    {
        "key": "proxy_price",
        "facts": [
            "Harga Proxy (produk terpisah dari website phishing): 1 hari 30.000 IDR, 1 minggu 120.000 IDR, 1 bulan 300.000 IDR untuk sekarang.",
            "Harga proxy 1 bulan 350.000 IDR baru berlaku mulai Januari 2027.",
            "Kalau pelanggan hanya menyebut '1d 1user', '1 hari', atau 'proxy' tanpa kata website/phishing, itu maksudnya PROXY, bukan website phishing.",
        ],
        "keywords": [
            "harga proxy", "proxy berapa", "proxy nya berapa", "proxy brp", "proxy price",
            "price proxy", "1d 1user", "1d 1 user", "1 hari 1user", "1h 1user",
            "1 minggu 1user", "1 bulan 1user", "paket proxy", "proxy 1 hari", "proxy 1 minggu",
            "proxy 1 bulan", "代理价格", "代理多少钱",
        ],
        "fallback": {
            "id": "proxy 1 hari 30k, 1 minggu 120k, 1 bulan 300k ya kak (1 bulan jadi 350k mulai januari 2027)",
            "en": "proxy is 30k IDR for 1 day, 120k IDR for 1 week, 300k IDR for 1 month (1 month becomes 350k from January 2027)",
            "zh": "代理 1 天 30k，1 周 120k，1 个月 300k（2027 年 1 月起 1 个月 350k）",
        },
    },
    {
        "key": "website_price",
        "facts": [
            "Produk JeStore ada DUA: (1) Website phishing (script/template website phishing) dan (2) Proxy. Harganya beda, jangan dicampur.",
            "Harga Website phishing: 40.000 IDR untuk 1 minggu, 80.000 IDR untuk 1 bulan.",
        ],
        "keywords": [
            "website phishing", "web phishing", "script phishing", "phishing berapa",
            "harga phishing", "harga website", "website berapa", "web berapa", "harga web", "biaya website",
            "website nya berapa", "web nya berapa", "website ny berapa", "web ny berapa",
            "harga web id", "web id berapa", "berapa harganya", "brp harga", "harga script",
            "harga template", "price website", "website price", "how much website",
            "cost website", "how much is web", "website price", "网站多少钱", "价格", "多少钱",
        ],
        "fallback": {
            "id": "website phishing 40.000 IDR/minggu atau 80.000 IDR/bulan ya kak",
            "en": "phishing website is 40,000 IDR for 1 week or 80,000 IDR for 1 month",
            "zh": "钓鱼网站是 40,000 IDR 一周，80,000 IDR 一个月",
        },
    },
    {
        "key": "demo_script",
        "facts": [
            "Script/template bisa dilihat di demo.jestore.web.id dengan password jestore.",
        ],
        "keywords": [
            "demo", "preview", "lihat web", "cek web", "tampilan", "template", "contoh script",
            "password web", "password demo", "login demo", "sample", "example", "演示", "模板",
            "密码", "看看", "网站密码",
        ],
        "fallback": {
            "id": "bisa cek dulu di demo.jestore.web.id ya kak, password: jestore",
            "en": "you can check the demo at demo.jestore.web.id, password: jestore",
            "zh": "可以先看 demo.jestore.web.id，密码 jestore",
        },
    },
    {
        "key": "warranty",
        "facts": [
            "Garansi website penuh selama masa langganan masih aktif.",
        ],
        "keywords": [
            "garansi", "warranty", "jaminan", "garansi berapa lama", "garansi website",
            "warranty website", "保修", "保证",
        ],
        "fallback": {
            "id": "garansi penuh selama langganan aktif ya kak",
            "en": "full warranty for as long as the subscription is active",
            "zh": "订阅期间全程保修",
        },
    },
    {
        "key": "own_script",
        "facts": [
            "Customer boleh pakai script sendiri. Minta customer kirim script-nya; tidak wajib pakai script demo.",
        ],
        "keywords": [
            "script sendiri", "bawa script", "pakai script sendiri", "script saya", "script ku",
            "script aku", "custom script", "own script", "my script", "kirim script",
            "send script", "自己的脚本", "自备脚本",
        ],
        "fallback": {
            "id": "boleh pakai script sendiri kak, kirim aja scriptnya",
            "en": "you can use your own script, just send it over",
            "zh": "可以用自己的脚本，把脚本发过来就行",
        },
    },
    {
        "key": "payment",
        "facts": [
            "Untuk pembayaran/transfer: arahkan customer menunggu owner mengirim QRIS.",
            "Jangan pernah menyebut nomor rekening, e-wallet, atau tautan pembayaran lain.",
        ],
        "keywords": [
            "bayar", "pembayaran", "transfer", "qris", "payment", "pay", "invoice", "rekening",
            "付款", "支付", "转账", "怎么付",
        ],
        "fallback": {
            "id": "tunggu owner kirim QRIS dulu ya kak",
            "en": "wait for the owner to send the QRIS first",
            "zh": "等 owner 发 QRIS 先",
        },
    },
    {
        "key": "error",
        "facts": [
            "Kalau website error: sampaikan agar customer menunggu balasan owner supaya bisa diperbaiki.",
            "Jangan menjanjikan waktu selesai dan jangan menyuruh customer mengubah hal teknis yang berisiko.",
        ],
        "keywords": [
            "error", "eror", "bug", "rusak", "ga jalan", "gak jalan", "tidak bisa", "ga bisa",
            "gak bisa", "ga kebuka", "tidak kebuka", "lemot", "down", "trouble", "issue",
            "broken", "not working", "错误", "打不开", "坏了", "用不了",
        ],
        "fallback": {
            "id": "tunggu balasan owner dulu ya kak nanti dibenerin",
            "en": "please wait for the owner's reply so it can be fixed",
            "zh": "先等 owner 回复一下，让他修好",
        },
    },
]

# Urutan penting: pembayaran dicek sebelum error supaya \"tidak bisa bayar\"
# tidak salah masuk ke FAQ error.
_PRIORITY = ("payment", "proxy_price", "website_price", "warranty", "own_script", "demo_script", "error")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def match_faq(text: str) -> str | None:
    norm = _norm(text)
    if not norm:
        return None
    best_key = None
    best_score = 0
    for entry in FAQ_ENTRIES:
        score = 0
        for kw in entry["keywords"]:
            kw_l = kw.lower()
            if kw_l in norm:
                # Frasa panjang lebih meyakinkan daripada kata tunggal pendek.
                score += max(1, min(4, len(kw_l.split())))
        if score > best_score:
            best_key, best_score = entry["key"], score
    if best_score > 0:
        return best_key
    # Proxy sering ditanya singkat: "1d 1user", "1 hari", "proxy berapa".
    if ("proxy" in norm or "代理" in norm or re.search(r"\b1\s*d\b", norm) or re.search(r"\b1\s*hari\b", norm)) and any(
        w in norm for w in ("berapa", "harga", "price", "biaya", "cost", "1user", "1 user", "30k", "berapa lama", "多少钱", "价格")
    ):
        return "proxy_price"
    # Pola harga umum: "web/website ... berapa/harga" termasuk variasi "nya".
    if ("website" in norm or "web" in norm) and any(
        w in norm for w in ("berapa", "harga", "price", "biaya", "cost", "多少钱", "价格")
    ):
        return "website_price"
    return None


def faq_entry(key: str) -> dict | None:
    for entry in FAQ_ENTRIES:
        if entry["key"] == key:
            return entry
    return None


def fallback_answer(key: str, lang: str = "id") -> str:
    entry = faq_entry(key)
    if not entry:
        return ""
    fb = entry.get("fallback") or {}
    return str(fb.get(lang) or fb.get("id") or "").strip()


def facts_block() -> str:
    lines: list[str] = []
    for entry in FAQ_ENTRIES:
        for fact in entry["facts"]:
            lines.append(f"- {fact}")
    return "\n".join(lines)
