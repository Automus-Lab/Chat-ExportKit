# Security

- No network code, no telemetry, no update check.
- Original Viber profile is read-only: files are copied to a temp folder
  and only the copies are read.
- The decrypted database copy is deleted after export unless
  `--keep-decrypted PATH` is passed explicitly.
- Keys and credentials are never printed or stored.
- Report security issues via a private GitHub security advisory on this
  repository. Do not include real chat data, phone numbers, or keys in
  reports; use synthetic examples only.
