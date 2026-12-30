# Chat Export Kit — Viber Export Tool

Version 1.3.10. Portable: download `ViberExportTool.exe` from Releases,
double-click, tick chats, Export. No install.

Read-only export of your own Viber Desktop history to plain txt,
JSON Lines, CSV, and/or HTML. Built for all Viber export work (any chat).

## Features

- Formats: TXT, JSONL, CSV, HTML (photos/videos embedded in HTML)
- Chat filter: All / Personal / Group / Community, plus name search
- Copy media (photos/videos/files) into `media/<chat>/`, on by default in exe
- Reactions, reply/quote, forwarded and edited markers
- Keyword message search, date range with presets
  (Last 30/90 days, This year), media-only export
- Incremental export (only new messages), overwrite guard
- CLI: `--copy-media`, `--media-only`, `--incremental`, `--search TEXT`,
  `--since/--until YYYY-MM-DD`, `--overwrite`

## Safety design

- **Python standard library only.** Nothing to install, nothing downloaded.
- **No network code at all** (a test asserts this). No update check, no
  telemetry, no server.
- **Original profile untouched.** `viber.db`, its `-wal`, and `config.db`
  are copied to a temp folder; only the copies are read. Close Viber
  Desktop first for a consistent copy.
- **Decrypted copy is deleted** after the export. It is only kept if you
  pass `--keep-decrypted PATH` explicitly.
- **Registry is read-only** (`MachineGuid`, to derive the key). No PATH,
  shortcut, service, or config changes.
- **Keys/credentials are never printed.** `config.db` is read for
  `Accounts.TimeStamp` only; `DeviceKey` is never selected.
- AES uses Windows built-in BCrypt (via ctypes). Fallbacks, in order:
  `cryptography` / PyCryptodome if already installed, OpenSSL on
  Linux/macOS, then a pure-Python AES.

## How it works

Viber Desktop encrypts `viber.db` with SQLite SEE (AES-OFB per page,
12-byte nonce in the page reserve). Current builds (27.x/29.x) derive the
key from the machine id + `Accounts.TimeStamp`; older profiles use the
Windows user SID / login name. The tool tries both schemes, verifies the
key against page 1, decrypts the copy including committed WAL frames,
and exports. Schema 69 (Viber 27.x) and 83/85 (29.x) are supported.

## Mini app (portable, simple UI)

Double-click **`ViberExportTool.exe`** - that is the whole app (62 KB,
no install, no Python, no bat file). It uses .NET Framework 4.8 and
winsqlite3.dll, both built into Windows 10/11. Chats load automatically;
tick chats, pick formats/dates/output folder, click **Export selected
chats**. Source is in `src/` (Core.cs + Program.cs); rebuild with
`build_exe.bat` if you have the .NET SDK.

The exe is unsigned, so SmartScreen may warn on first run
(More info -> Run anyway).

Python version (`ViberExportTool.bat` / `viber_export.py`) is kept as a
fallback and command-line tool; both produce the same output format.

## Usage (Windows, command line)

```bat
py viber_export.py info
py viber_export.py list
py viber_export.py export --all
py viber_export.py export --chat "Group Name"
py viber_export.py export --chat "Group Name" --since 2026-12-01 --until 2026-12-31
py viber_export.py export --all --format txt,jsonl,csv,html --copy-media --out D:\ViberExport
py viber_export.py export --all --incremental --out D:\ViberExport
```

- Default output folder: `Viber_Export_YYYYMMDD_HHMM` in the current
  directory, one file per chat plus `manifest.json` (counts, schema, key
  scheme name, source SHA-256).
- Times are local time. Txt is plain original format
  (`[YYYY-MM-DD HH:MM:SS] Sender: message`); JSONL is the structured
  primary output. No LINE-format alignment is needed.
- Copied profile from another PC: pass `--db`, `--config`, and
  `--machine-id` (and/or `--user <SID>`) of the original PC.

## Tests

```bat
py -m unittest test_viber_export -v
```

Synthetic data only: AES vectors, key-derivation vectors, SEE page
round-trip, WAL frame parsing, schema 69 + 83 export, and the
no-network-code assertion.

## Limits

- Media files are copied only with `--copy-media` (or the UI checkbox);
  otherwise messages show `[Photo: name]` / `[File: name]` placeholders.
- Reactions in schema 83+ are exported when a `Reactions` table is
  present (column names are detected defensively); schema 69 likes
  appear as `[Reaction]`.
- The bundled `ViberExportTool.exe` is v1.2.1 until rebuilt on Windows
  (`build_exe.bat`); the Python version is v1.3.0.
- If Viber changes its key scheme, `info` will report that no key opened
  the database and which schemes were tried.

## Disclaimer

Chat Export Kit is an independent tool for exporting your own Viber
Desktop chat history from your own computer. It is not affiliated with,
endorsed by, or sponsored by Viber or Rakuten. "Viber" is a trademark of
its owner. Use only on data you own or have permission to export, and
respect the privacy of other chat participants. Provided as-is, without
warranty.
