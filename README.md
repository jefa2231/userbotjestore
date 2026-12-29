# userbotjestore

Bot auto-reply Telegram untuk **JeStore**. Jalan pakai sesi userbot Telegram (Telethon/MTProto) sebagai akun owner, jadi balasan terkirim dari akun owner sendiri, bukan bot.

## Fitur

- Auto-reply **semua private chat** + **hanya 2 grup**:
  - `JeStore Proxy Groups` (`-1003876421426`)
  - `JeStore Groups` (`-1001971615721`)
- Grup lain, channel, dan chat dengan bot diabaikan.
- Debounce 2 detik: beberapa pesan beruntun dijawab sekali.
- `/disapprove` (dikirim akun owner di private chat) menjeda auto-reply di chat itu sampai **10 menit tanpa aktivitas keluar/masuk**. Aktivitas apa pun memperpanjang timer; setelah 10 menit kosong, auto-reply aktif lagi di aktivitas berikutnya. Pesan perintah `/disapprove` dihapus dari chat customer.
- Draft yang ragu (confidence < 0.72, error AI tanpa FAQ, atau balasan terlalu panjang) dikirim ke supergroup **Reply Bot** (`-1005964588506`) dengan tombol inline **Approve / Reject / Edit Balasan / Edit Alasan** lewat bot `@jestore_approvals_bot` (call Bot API langsung tanpa proxy environment, retry otomatis kalau gagal, dan kartu pending dikirim ulang ke grup ini) (bot terpisah; tidak bentrok dengan bridge `@jestorereply_bot`).
  - **Approve** → draft dikirim ke customer.
  - **Reject** → diabaikan.
  - **Edit Balasan** → reply pesan approval dengan teks balasan yang benar → teks itu dikirim ke customer dan disimpan sebagai koreksi untuk pembelajaran AI.
  - **Edit Alasan** → reply pesan approval dengan alasan yang benar → alasan kartu diperbarui dan disimpan sebagai koreksi alasan untuk pembelajaran AI berikutnya (tidak mengirim balasan ke customer).
  - Fallback: reply pesan approval dengan `ok`/`ya`/`kirim` = approve, `no`/`batal`/`jangan` = reject, teks lain = revisi.
- Jawaban AI memakai fakta bisnis terkini (menang atas data grup lama):
  - Website **40.000 IDR / 1 minggu**, **80.000 IDR / 1 bulan**.
  - Demo/template/viewing: **demo.jestore.web.id**, password **jestore**.
  - Garansi penuh selama langganan aktif.
  - Bawa script sendiri boleh; minta customer kirim script-nya.
  - Website error → customer menunggu balasan owner supaya bisa diperbaiki.
  - Pembayaran/transfer → customer menunggu owner mengirim QRIS.
- Bahasa: Indonesia (default), English, Chinese (Mandarin).
- Belajar tiap jam: export chat yang diizinkan + rebuild memori gaya (`memory/telegram-reply-style.md`, gitignored) dan `profile.json` di data dir.
- Koreksi owner (Edit Balasan/Edit Alasan) selalu menang atas contoh lama; contoh candaan/singkatan tidak jelas dan balasan otomatis bot tidak dipelajari ulang sebagai balasan manual owner.
- AI memakai server OpenCode terisolasi milik bot sendiri (port `28995`, XDG dir terpisah) yang memuat plugin infinite yang sama dengan OpenCode desktop (retry/rotasi IP saat free limit). Plugin ditemukan otomatis dari `JESTORE_INFINITE_PLUGIN`, config global `~/.config/opencode/opencode.json`, atau folder `Downloads/opencode-infinite-plugin-0.8.0/plugin`.
- Autostart setelah reboot Windows: Scheduled Task `JeStoreAutoReplyBot` (at logon) + fallback Startup folder + watchdog single-instance yang restart daemon kalau mati.

## Layout

```
run_bot.py                    entry point
jestorebot/
  cli.py                      CLI
  config.py                   konstanta & path data
  faq.py                      fakta bisnis + keyword FAQ + fallback jawaban
  engine.py                   filter chat, deteksi bahasa, prompt, parsing, routing
  store.py                    SQLite state: pause, dedupe, approvals, corrections
  ai.py                       OpenCodeAI (spawn server terisolasi + generate)
  approval.py                 Bot API approval (inline buttons, edit via reply)
  daemon.py                   event handler Telethon, debounce, hourly learn
  telegram_userbot.py         login/export/sync/learn/suggest/stats/ask (Telethon)
  watchdog.py                 restart-on-crash + single instance
  windows.py                  install/uninstall/status autostart Windows
memory/                       memori gaya hasil belajar (gitignored)
tests/                        unit test (127 tes)
```

## Data & rahasia (di luar repo)

Windows: `%LOCALAPPDATA%\userbotjestore\`

- `config.json` — api_id, api_hash, phone (jangan pernah commit)
- `userbot.session` — sesi MTProto owner (jangan pernah commit)
- `approval_bot.json` — token bot `@jestore_approvals_bot` (`token`, `bot_id`, `username`) (jangan pernah commit)
- `history.sqlite3`, `profile.json` — hasil export & profile gaya
- `state.sqlite3` — pause, dedupe, approval, koreksi
- `ai-server.json` — port/password server AI lokal
- `logs/daemon.log`, `logs/watchdog.log`, `logs/ai-server.log`
- `start-hidden.vbs` — launcher autostart

Repo ini publik. `.gitignore` memblokir semua file di atas plus `memory/`.

## Setup (sekali)

```powershell
cd E:\github\userbotjestore
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
# butuh opencode-cli.exe + plugin infinite OpenCode (lihat JESTORE_INFINITE_PLUGIN)
.venv\Scripts\python.exe -m jestorebot login          # sekali, butuh OTP Telegram
.venv\Scripts\python.exe -m jestorebot sync           # export + learn awal
```

Kalau data lama dari `%LOCALAPPDATA%\vda-telegram-userbot` mau dipakai, copy `config.json`, `userbot.session`, `history.sqlite3`, `profile.json` ke `%LOCALAPPDATA%\userbotjestore`. `approval_bot.json` berisi token bot approval baru.

## Menjalankan

```powershell
.venv\Scripts\python.exe -m jestorebot daemon       # foreground (testing)
.venv\Scripts\python.exe -m jestorebot install-windows  # pasang autostart + start sekarang
.venv\Scripts\python.exe -m jestorebot status-windows
.venv\Scripts\python.exe -m jestorebot uninstall-windows
```

Perintah lain: `login`, `export`, `sync`, `learn`, `suggest`, `stats`, `ask` (lihat `python -m jestorebot --help`).

Setelah `install-windows`, reboot lalu login Windows: watchdog jalan otomatis (Task Scheduler `JeStoreAutoReplyBot` + Startup folder `JeStoreAutoReplyBot.vbs`). Watchdog memakai mutex Windows supaya tidak dobel dan menyalakan ulang daemon kalau crash. AI server dinyalakan lazy oleh daemon saat balasan pertama dibutuhkan.

## Environment opsional

- `JESTORE_BOT_DATA` — override data dir
- `JESTORE_MEMORY_PATH` — override lokasi file memori markdown
- `JESTORE_OPENCODE_CLI` — path `opencode-cli.exe` kalau tidak terdeteksi otomatis
- `JESTORE_INFINITE_PLUGIN` — path folder plugin infinite OpenCode (retry/rotasi free limit); otomatis dari config global kalau kosong
- `JESTORE_AI_PORT` — port server AI lokal (default 28995)
- `JESTORE_AI_MODEL` — model utama (default `deepseek-v4.1-flash-free`)
- `JESTORE_AI_FALLBACK_MODELS` — daftar model cadangan dipisah koma kalau model utama tetap kena limit setelah retry (default kosong/nonaktif, jadi bot selalu pakai `deepseek-v4.1-flash-free`; model utama diulang dengan jeda 5/10/20/40 detik dulu karena limit free-tier reset otomatis, kalau tetap limit draft masuk approval owner)
- `JESTORE_APPROVAL_BOT_TOKEN` — override token bot approval
- `JESTORE_CONFIDENCE_THRESHOLD` — ambang confidence kirim langsung (default 0.72)

## Tes

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```
