"""Katalog produk JeStore (editable via products.json di data dir)."""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_CATALOG: dict = {
    "products": {
        "website_phishing": {
            "name": "Website phishing",
            "aliases": ["website", "web phishing", "phishing", "script phishing", "template"],
            "prices": [
                {"label": "1 minggu", "price": 40000, "currency": "IDR"},
                {"label": "1 bulan", "price": 80000, "currency": "IDR"},
            ],
            "notes": "Script/template website phishing.",
        },
        "proxy": {
            "name": "Proxy",
            "aliases": ["proxy", "1d 1user", "vpn", "server"],
            "prices": [
                {"label": "1 hari", "price": 30000, "currency": "IDR"},
                {"label": "1 minggu", "price": 120000, "currency": "IDR"},
                {"label": "1 bulan (sampai Des 2026)", "price": 300000, "currency": "IDR"},
                {"label": "1 bulan (mulai Jan 2027)", "price": 350000, "currency": "IDR"},
            ],
            "notes": "Produk terpisah dari website phishing.",
        },
    },
    "policies": [
        "Demo/template/viewing: demo.jestore.web.id dengan password jestore.",
        "Garansi website penuh selama masa langganan aktif.",
        "Customer boleh pakai script sendiri; minta kirim script-nya, tidak wajib pakai script demo.",
        "Website error: sampaikan customer menunggu balasan owner supaya bisa diperbaiki.",
        "Pembayaran/transfer: arahkan customer menunggu owner mengirim QRIS.",
        "Jangan pernah menyebut nomor rekening, e-wallet, atau tautan pembayaran lain.",
    ],
}
DEFAULT_CATALOG["policies"].insert(
    0,
    "Produk JeStore ada DUA: (1) Website phishing (script/template website phishing) dan (2) Proxy. Harganya beda, jangan dicampur.",
)


def default_catalog() -> dict:
    return json.loads(json.dumps(DEFAULT_CATALOG))


def catalog_path(data_dir) -> Path:
    return Path(data_dir) / "products.json"


def ensure_catalog(data_dir) -> Path:
    path = catalog_path(data_dir)
    if not path.exists():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(DEFAULT_CATALOG, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
    return path


def load_catalog(data_dir=None) -> dict:
    if data_dir is None:
        return default_catalog()
    path = catalog_path(data_dir)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("products"), dict):
            return loaded
    except (OSError, ValueError):
        pass
    return default_catalog()


def price_values(catalog: dict | None = None) -> frozenset[int]:
    """Semua angka harga resmi dari katalog (untuk guard anti-harga karangan)."""
    cat = catalog or default_catalog()
    values: set[int] = set()
    for prod in (cat.get("products") or {}).values():
        if not isinstance(prod, dict):
            continue
        for row in prod.get("prices") or []:
            try:
                values.add(int(row.get("price")))
            except (TypeError, ValueError, AttributeError):
                continue
    return frozenset(values)


def facts_block(catalog: dict | None = None) -> str:
    cat = catalog or default_catalog()
    lines: list[str] = []
    for policy in cat.get("policies") or []:
        lines.append(f"- {policy}")
    for key, prod in (cat.get("products") or {}).items():
        name = str(prod.get("name") or key)
        notes = str(prod.get("notes") or "").strip()
        lines.append(f"- Produk {name}." + (f" {notes}" if notes else ""))
        for row in prod.get("prices") or []:
            label = str(row.get("label") or "").strip()
            price = row.get("price")
            try:
                price_txt = f"{int(price):,}".replace(",", ".") + " IDR"
            except (TypeError, ValueError):
                price_txt = str(price)
            lines.append(f"  - Harga {name} {label}: {price_txt}.")
    return "\n".join(lines)
