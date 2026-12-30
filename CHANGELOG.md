# Changelog

## 1.3.10
- Public-ready cleanup: personal/internal references removed, internal reports removed, MIT license, SECURITY.md, disclaimer, SmartScreen note. Export times now use local timezone (time_local/exported_at fields).

## 1.3.9
- Personal references cleaned; release workflow deletes older releases so only the current clean release remains.

## 1.3.8
- Fix Export options group overlapping Output folder row (seen in real-PC screenshot).

## 1.3.7
- Portable exe UI refined: two-row export options (no overlap), version in title, anchored search/filter. README updated; keyword/media-only tests added.

## 1.3.6
- Fix C# compile error (regex escape) that broke v1.3.4/v1.3.5 Actions builds; release now also uploads standalone ViberExportTool.exe.

## 1.3.5
- Keyword message search export, date presets (Last 30/90 days, This year), media-only export (implies copy media) in exe + Python UI; CLI --media-only.

## 1.3.4
- Exe parity 1-4: reactions (B6), reply/forwarded/edited markers (B8), incremental export with manifest carry-forward (C10), overwrite guard with confirm dialog (A3).

## 1.3.3
- Chat list filter: All chats / Personal / Group / Community (exe + Python UI), combined with search.

## 1.3.2
- Exe: copy media (photos/videos/files) checkbox, on by default; media/ folder beside export, embedded in HTML, media_file in JSONL/CSV, media_copied in manifest (B7 parity with Python).

## 1.3.1 (2026-12-29)

Fixes from independent verification of 1.3.0:
- C10: incremental manifest entries carry forward when a chat has no new
  messages (and for chats not selected), so `last_event_id` is not lost.
- B8: string "false"/"no"/"0" markers no longer parse as True.
- A2: reserved Windows names with extensions (CON.txt) are neutralised
  in Python and C#.
- A3: overwrite guard also triggers on existing export files, not only
  manifest.json.
- A5: C# pinned text reads only inside the pin object (Python parity).
- C9: HTML quote no longer duplicated; media src URL-encoded.
- REPORT.md version updated.

## 1.3.0 (2026-12-29)
Selected one-by-one by the owner (A1-D11):
- A1 CSV formula-injection guard (Python + C#)
- A2 Windows reserved filename guard (Python + C#)
- A3 overwrite warning / --overwrite (Python CLI + UI)
- A4 search LIKE wildcard escape (Python)
- A5 pinned-message text parity (C#)
- B6 schema 83+ reactions export, defensive column detection (Python)
- B7 opt-in media copy --copy-media / UI checkbox (Python)
- B8 reply/quote, forwarded, edited markers from Info JSON (Python)
- C9 HTML export format (Python + C#)
- C10 incremental export --incremental / UI checkbox (Python)
- D11 streaming writers, no whole-chat list (Python)
Tests: 19/19 Python unit tests pass. C# changes are uncompiled here
(no .NET SDK in this VM); rebuild the exe on Windows to verify.
