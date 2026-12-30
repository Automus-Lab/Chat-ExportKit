# VCES Lightweight Check — desktop chat-export utility

Date: 2026-12-30 · Version checked: 1.3.6 · Standard: VCES v1.2.0
Scope: lightweight (personal/private portable utility, not public release).
Validation naming: app type only, no project name in public records.

## Scorecard

| Area (VCES §) | Result | Evidence |
|---|---|---|
| Architecture/code quality (§5) | PASS | Single-purpose core (Python + C# mirror), stdlib/OS libs only, no network code |
| Security/privacy (§6) | PASS with notes | Original profile read-only (copies only), decrypted copy deleted after export, keys/credentials never printed, DeviceKey never selected, CSV formula-injection guard, HTML escaping, LIKE wildcard escaping, reserved-filename guard |
| Data integrity/backup (§7) | PASS | Overwrite guard + confirm, incremental manifest carry-forward, source DB SHA-256 in manifest, WAL committed-frame recovery |
| Performance/reliability (§8) | PARTIAL | Python streaming writers; C# loads chat in memory (large chats OK for personal use) |
| Testing/release gates (§9) | PARTIAL | Python 24/24 tests; C# build-verified locally + CI; no C# unit tests; reactions/markers not yet verified on real profile |
| Git/CI/supply chain (§10) | PASS with notes | Private repo, tag-only release workflow, no artifact storage, SHA-256 asset; exe unsigned |
| Documentation (§13) | PASS | README, CHANGELOG, REPORT, this check |
| Health/exceptions (§14) | NOTED | Exceptions below are accepted for personal use |

## Accepted exceptions (personal use)

1. Unsigned exe (SmartScreen warning possible) — revisit before public release.
2. C# in-memory chat load (no streaming) — revisit if very large chats fail.
3. No C# unit tests — Python tests + CI build are the gate.
4. Real-profile verification pending for reactions/markers/media paths.

## Before any public release

- Code signing, full VCES pass, privacy notice, trademark disclaimer
  ("for Viber" naming), real-profile verification, C# tests.
