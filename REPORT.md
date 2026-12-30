# Viber Export Tool — report

Date: 2026-12-29. Author: Automus. Version 1.3.1.

## Verdict

Working portable mini app, verified on a real PC. Double-click
`ViberExportTool.exe` (62 KB, no install, no Python, no bat), tick chats,
click Export. This codebase + report were shared for review.

## Why it exists

Viber Desktop stores history in a SQLite SEE AES-128 encrypted `viber.db`;
the key is derived at runtime (machine-id scheme on Viber 27/29,
SID/username scheme on older profiles) and is not on disk. The phone
"Email chat history" option is removed on current Viber. A third-party
tool (viberdb) was statically analysed and rejected as oversized
(web server/MCP/backup service, auto update-check on by default, decrypted
cache left behind), so the owner chose a custom tool for quality, customisation
and safety, for all Viber export work.

## What it does

- Auto-detects the Viber Desktop profile, decrypts a copy (both key
  schemes, WAL committed-frame recovery, schema 69 and 83/85/86),
  lists all chats with kind/message count/last activity, search filter,
  tick-to-export, TXT/JSONL/CSV formats, Since/Until date filter,
  output folder picker, progress + log.
- Output: plain original-format TXT (`[YYYY-MM-DD HH:MM:SS] Sender: text`,
  Asia/Yangon), JSONL as structured primary, CSV, plus `manifest.json`
  (counts, schema, key scheme name only, WAL frames, source SHA-256).
  Media are placeholders (`[Photo: name]`); media files are not copied.
- Two implementations, same output format: C# WinForms mini app
  (`src/Core.cs`, `src/Program.cs`, net48 + winsqlite3.dll, both built
  into Windows 10/11) and Python stdlib CLI/UI fallback
  (`viber_export.py`, `viber_export_app.py`).

## Safety design

- No network code in either implementation (Python test asserts no
  socket/urllib/requests/http.client/subprocess imports).
- Original profile untouched: copies `viber.db`/`-wal`/`config.db` to a
  temp folder, decrypts the copy, deletes it after export.
- Registry MachineGuid read-only; `config.db` read for
  `Accounts.TimeStamp` only; `DeviceKey` never selected; keys never
  printed or stored. No credentials, personal or customer data in the
  codebase (test fixtures are synthetic).

## Verification

- Python: 14 unit tests (FIPS-197 AES vectors, OFB vs pure-Python,
  key-derivation vectors, SEE page round-trip, WAL frames, schema 69+83
  export, cross-thread regression, no-network assertion).
- C# core: verified on a Linux harness against a synthetic encrypted
  profile; outputs match the Python format.
- Real PC, 2026-12-29: profile loaded (hundreds of chats, tens of thousands of messages,
  schema 83+, machine-id key); mini app exported 2 chats / 2,479
  messages, counts matching the earlier CLI export exactly.
- Exe SHA256:
  `207d60475f9525b80fe3f20fd2bf283ee47e299e78e343326e77eabadf137b56`
  (unsigned; SmartScreen may warn on first run.)

## Known limits / next steps (only if requested)

- Media files not copied (placeholders + payload path in JSONL).
- Schema 83+ reactions not exported yet.
- If Viber changes the key scheme, the app reports schemes tried.
