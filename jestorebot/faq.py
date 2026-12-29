"""Pengetahuan bisnis JeStore yang dikurasi.

Data grup lama masih menyimpan harga lama (120k/300k). Nilai di modul ini
selalu menang; prompt AI dan fallback deterministik memakai angka ini.
"""
from __future__ import annotations

import re

from . import catalog as catalog_mod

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
    {
        "key": "technical_support",
        "facts": [
            "Pertanyaan teknis pemasangan/penggunaan yang tidak ada di fakta lain: minta customer menunggu balasan owner; jangan mengarang langkah teknis.",
        ],
        "keywords": [
            "cara pasang", "cara install", "cara setting", "cara seting", "cara upload",
            "cara pakai", "cara pake", "cara mengatur", "cara bikin", "tutorial",
            "how to install", "how to setup", "how to use", "怎么安装", "怎么设置",
            "使用方法", "怎么用",
        ],
        "fallback": {
            "id": "untuk teknis pemasangan/penggunaan, tunggu balasan owner dulu ya kak",
            "en": "for setup or usage technical details, please wait for the owner's reply",
            "zh": "安装或使用方面的技术问题，先等 owner 回复一下",
        },
    },
]

# Urutan penting: pembayaran dicek sebelum error supaya \"tidak bisa bayar\"
# tidak salah masuk ke FAQ error.
_PRIORITY = (
    "payment", "proxy_price", "website_price", "warranty", "own_script",
    "demo_script", "error", "technical_support",
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _entry_order(key: str) -> int:
    for idx, entry in enumerate(FAQ_ENTRIES):
        if entry["key"] == key:
            return idx
    return 999


def _faq_scores(norm: str) -> dict[str, int]:
    scores: dict[str, int] = {}
    for entry in FAQ_ENTRIES:
        score = 0
        for kw in entry["keywords"]:
            kw_l = kw.lower()
            if kw_l in norm:
                # Frasa panjang lebih meyakinkan daripada kata tunggal pendek.
                score += max(1, min(4, len(kw_l.split())))
        if score:
            scores[entry["key"]] = score
    if scores:
        return scores
    # Proxy sering ditanya singkat: "1d 1user", "1 hari", "proxy berapa".
    if ("proxy" in norm or "代理" in norm or re.search(r"\b1\s*d\b", norm) or re.search(r"\b1\s*hari\b", norm)) and any(
        w in norm for w in ("berapa", "harga", "price", "biaya", "cost", "1user", "1 user", "30k", "berapa lama", "多少钱", "价格")
    ):
        scores["proxy_price"] = 2
    # Pola harga umum: "web/website ... berapa/harga" termasuk variasi "nya".
    if ("website" in norm or "web" in norm) and any(
        w in norm for w in ("berapa", "harga", "price", "biaya", "cost", "多少钱", "价格")
    ):
        scores["website_price"] = 2
    return scores


def match_faq(text: str) -> str | None:
    norm = _norm(text)
    if not norm:
        return None
    scores = _faq_scores(norm)
    if not scores:
        return None
    return sorted(scores.items(), key=lambda kv: (-kv[1], _entry_order(kv[0])))[0][0]


_INTERROGATIVE_RE = re.compile(
    r"\b(berapa|brp|gimana|gmn|bagaimana|apa|apakah|bisa|boleh|ada|mau|min|kak|dong|kah|"
    r"how|what|can|is|does|price|harga|biaya|cost)\b|\?",
    re.IGNORECASE,
)


def match_faq_strict(text: str) -> str | None:
    """Pertanyaan FAQ yang cukup jelas untuk dijawab deterministik tanpa AI.

    Hanya dipakai untuk pertanyaan tunggal yang pendek; pesan campuran/ambigu
    tetap diteruskan ke model supaya konteksnya dinilai manusia/approval.
    """
    norm = _norm(text)
    if not norm or len(norm) > 220:
        return None
    words = re.findall(r"[0-9a-z]+", norm)
    if not words or len(words) > 32:
        return None
    scores = _faq_scores(norm)
    if not scores:
        return None
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], _entry_order(kv[0])))
    best_key, best_score = ordered[0]
    second_score = ordered[1][1] if len(ordered) > 1 else 0
    if best_score < 2:
        if not (len(words) <= 6 and _INTERROGATIVE_RE.search(norm)):
            return None
        if best_key not in {"demo_script", "warranty", "error", "payment", "own_script"}:
            return None
    if second_score and best_score <= second_score:
        return None
    return best_key


def faq_entry(key: str) -> dict | None:
    for entry in FAQ_ENTRIES:
        if entry["key"] == key:
            return entry
    return None


def _compact_k(price: int) -> str:
    if price % 1000 == 0:
        return f"{price // 1000}k"
    return str(price)


def _idr(price: int, lang: str) -> str:
    if lang == "id":
        return f"{price:,}".replace(",", ".") + " IDR"
    return f"{price:,} IDR"


def _label_lang(label: str, lang: str) -> str:
    raw = str(label or "").strip()
    m = re.search(r"1\s*(hari|minggu|bulan)", raw.lower())
    period = m.group(1) if m else raw.lower()
    if lang == "en":
        return {"hari": "1 day", "minggu": "1 week", "bulan": "1 month"}.get(period, raw)
    if lang == "zh":
        return {"hari": "1 天", "minggu": "1 周", "bulan": "1 个月"}.get(period, raw)
    return f"1 {period}" if m else raw


def _catalog_price_rows(product_key: str, catalog: dict | None) -> list[tuple[str, int]]:
    cat = catalog or catalog_mod.default_catalog()
    prod = (cat.get("products") or {}).get(product_key) or {}
    rows: list[tuple[str, int]] = []
    for row in prod.get("prices") or []:
        if not isinstance(row, dict):
            continue
        try:
            price = int(row.get("price"))
        except (TypeError, ValueError):
            continue
        rows.append((str(row.get("label") or "").strip(), price))
    return rows


def _price_fallback(key: str, lang: str, catalog: dict | None) -> str:
    """Harga selalu dibaca dari katalog, bukan angka hardcode di FAQ."""
    if key == "website_price":
        rows = _catalog_price_rows("website_phishing", catalog)
        if not rows:
            return ""
        if lang == "en":
            parts = [f"{_idr(price, 'en')} for {_label_lang(label, 'en')}" for label, price in rows]
            return "phishing website is " + " or ".join(parts)
        if lang == "zh":
            parts = [f"{_idr(price, 'zh')} {_label_lang(label, 'zh')}" for label, price in rows]
            return "钓鱼网站是 " + "，".join(parts)
        parts = [f"{_idr(price, 'id')}/{_label_lang(label, 'id').replace('1 ', '')}" for label, price in rows]
        return "website phishing " + " atau ".join(parts) + " ya kak"
    if key == "proxy_price":
        rows = _catalog_price_rows("proxy", catalog)
        if not rows:
            return ""
        current = [(label, price) for label, price in rows if "mulai" not in label.lower()]
        future = [(label, price) for label, price in rows if "mulai" in label.lower()]
        if lang == "en":
            base = ", ".join(f"{_compact_k(price)} IDR for {_label_lang(label, 'en')}" for label, price in current)
            out = f"proxy is {base}" if base else "proxy"
            if future:
                notes = [f"{_label_lang(label, 'en')} becomes {_compact_k(price)} from January 2027" for label, price in future]
                out += " (" + "; ".join(notes) + ")"
            return out
        if lang == "zh":
            base = "，".join(f"{_label_lang(label, 'zh')} {_compact_k(price)}" for label, price in current)
            out = f"代理 {base}" if base else "代理"
            if future:
                notes = [f"2027 年 1 月起 {_label_lang(label, 'zh')} {_compact_k(price)}" for label, price in future]
                out += "（" + "；".join(notes) + "）"
            return out
        base = ", ".join(f"{_label_lang(label, 'id')} {_compact_k(price)}" for label, price in current)
        out = f"proxy {base} ya kak" if base else "proxy"
        if future:
            notes = [f"{_label_lang(label, 'id')} jadi {_compact_k(price)} mulai januari 2027" for label, price in future]
            out += " (" + ", ".join(notes) + ")"
        return out
    return ""


def fallback_answer(key: str, lang: str = "id", catalog: dict | None = None) -> str:
    entry = faq_entry(key)
    if not entry:
        return ""
    if key in ("proxy_price", "website_price"):
        dyn = _price_fallback(str(key), lang, catalog)
        if dyn:
            return dyn
    fb = entry.get("fallback") or {}
    return str(fb.get(lang) or fb.get("id") or "").strip()


def facts_block(catalog: dict | None = None) -> str:
    lines: list[str] = []
    for entry in FAQ_ENTRIES:
        for fact in entry["facts"]:
            lines.append(f"- {fact}")
    return "\n".join(lines)
