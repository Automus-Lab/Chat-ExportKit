#!/usr/bin/env python3
"""
Viber Export Tool - read-only export of your own Viber Desktop history.

Design rules (safety by construction):
  * Python standard library only. No installs, no network code at all.
  * Never writes to the Viber profile. Source files are copied to a temp
    folder first; only the copies are read.
  * The decrypted database lives in temp storage and is deleted after the
    export (unless --keep-decrypted is given explicitly).
  * Registry access is read-only (MachineGuid) and only to derive the key.
  * Keys and credentials are never printed. config.db is read for the
    account timestamp only; DeviceKey is never selected.

How it works:
  Viber Desktop encrypts viber.db with SQLite SEE (AES-OFB per page).
  Current builds derive the key from the machine id + Accounts.TimeStamp
  in config.db; older profiles use the Windows user SID / login name.
  This tool derives candidate keys, verifies one against page 1, decrypts
  a copy (including committed WAL frames), then exports chats.

Usage (Windows):
  py viber_export.py info
  py viber_export.py list
  py viber_export.py export --all
  py viber_export.py export --chat "Group Name"
  py viber_export.py export --chat "Group Name" --since 2026-12-01 --format txt,jsonl

Exit codes: 0 ok, 1 error, 2 usage / not found.
"""
from __future__ import annotations

import argparse
import csv
import html as html_lib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    YANGON = ZoneInfo("Asia/Yangon")
except Exception:  # pragma: no cover - tzdata missing on some Windows installs
    from datetime import timedelta

    YANGON = timezone(timedelta(hours=6, minutes=30), name="Asia/Yangon")

VERSION = "1.3.9"
SQLITE_MAGIC = b"SQLite format 3\x00"
NONCE_LEN = 12
LOCK_BYTE = 0x4000_0000  # SQLite PENDING_BYTE; its page holds no data


class ExportError(Exception):
    pass


# --------------------------------------------------------------------------
# AES-OFB backends. Preference: cryptography / PyCryptodome if already
# installed, then the OS crypto library (Windows BCrypt / OpenSSL), then a
# pure-Python AES (correct but slow). Nothing is downloaded or installed.
# --------------------------------------------------------------------------

def _ofb_xor(encrypt_block, iv: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    prev = iv
    for off in range(0, len(data), 16):
        prev = encrypt_block(prev)
        chunk = data[off:off + 16]
        for i, b in enumerate(chunk):
            out[off + i] = b ^ prev[i]
    return bytes(out)


class _PureAes:
    """Minimal AES-128/256 block encryption (FIPS-197), encrypt only."""

    _SBOX = None
    _RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36,
             0x6C, 0xD8, 0xAB, 0x4D]

    @classmethod
    def _sbox(cls):
        if cls._SBOX is not None:
            return cls._SBOX
        # Generate the S-box: multiplicative inverse in GF(2^8) + affine map.
        p = q = 1
        sbox = [0] * 256
        while True:
            p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
            q ^= (q << 1) & 0xFF
            q ^= (q << 2) & 0xFF
            q ^= (q << 4) & 0xFF
            q &= 0xFF
            if q & 0x80:
                q ^= 0x09
            x = q
            s = q
            for _ in range(4):
                x = ((x << 1) | (x >> 7)) & 0xFF
                s ^= x
            sbox[p] = (s ^ 0x63) & 0xFF
            if p == 1:
                break
        sbox[0] = 0x63
        cls._SBOX = sbox
        return sbox

    def __init__(self, key: bytes):
        if len(key) not in (16, 32):
            raise ExportError("AES key must be 16 or 32 bytes")
        sbox = self._sbox()
        nk = len(key) // 4
        self.rounds = nk + 6
        w = [list(key[i:i + 4]) for i in range(0, len(key), 4)]
        for i in range(nk, 4 * (self.rounds + 1)):
            temp = list(w[i - 1])
            if i % nk == 0:
                temp = [sbox[temp[1]] ^ self._RCON[i // nk - 1],
                        sbox[temp[2]], sbox[temp[3]], sbox[temp[0]]]
            elif nk > 6 and i % nk == 4:
                temp = [sbox[b] for b in temp]
            w.append([w[i - nk][j] ^ temp[j] for j in range(4)])
        self._w = w

    def encrypt_block(self, block: bytes) -> bytes:
        sbox = self._sbox()
        # state[column][row], column-major as in FIPS-197
        st = [[block[c * 4 + r] for r in range(4)] for c in range(4)]

        def add_round_key(rnd):
            for c in range(4):
                for r in range(4):
                    st[c][r] ^= self._w[rnd * 4 + c][r]

        def sub_bytes():
            for c in range(4):
                for r in range(4):
                    st[c][r] = sbox[st[c][r]]

        def shift_rows():
            for r in range(1, 4):
                row = [st[c][r] for c in range(4)]
                for c in range(4):
                    st[c][r] = row[(c + r) % 4]

        def xtime(a):
            return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1) & 0xFF

        def mix_columns():
            for c in range(4):
                a = list(st[c])
                t = a[0] ^ a[1] ^ a[2] ^ a[3]
                for r in range(4):
                    st[c][r] = a[r] ^ t ^ xtime(a[r] ^ a[(r + 1) % 4])

        add_round_key(0)
        for rnd in range(1, self.rounds):
            sub_bytes(); shift_rows(); mix_columns(); add_round_key(rnd)
        sub_bytes(); shift_rows(); add_round_key(self.rounds)
        return bytes(st[c][r] for c in range(4) for r in range(4))


class AesOfb:
    """AES-OFB over one page, using the best backend available."""

    def __init__(self, key: bytes):
        self.key = key
        self.backend = None
        self._impl = None
        self._init_backend()

    def _init_backend(self):
        # 1) cryptography (if the user already has it)
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

            def make(key):
                def run(iv, data):
                    enc = Cipher(algorithms.AES(key), modes.OFB(iv)).encryptor()
                    return enc.update(data) + enc.finalize()
                return run

            self._impl = make(self.key)
            self.backend = "cryptography"
            return
        except Exception:
            pass
        # 2) PyCryptodome (if already installed)
        try:
            from Crypto.Cipher import AES

            def make2(key):
                def run(iv, data):
                    return AES.new(key, AES.MODE_OFB, iv=iv).encrypt(data)
                return run

            self._impl = make2(self.key)
            self.backend = "pycryptodome"
            return
        except Exception:
            pass
        # 3) Windows BCrypt (built into Windows, no install)
        if sys.platform.startswith("win"):
            try:
                self._impl = _BcryptEcb(self.key).ofb
                self.backend = "windows-bcrypt"
                return
            except Exception:
                pass
        # 4) OpenSSL libcrypto (Linux / macOS system library)
        try:
            self._impl = _OpenSslOfb(self.key).run
            self.backend = "openssl"
            return
        except Exception:
            pass
        # 5) Pure Python fallback
        aes = _PureAes(self.key)
        self._impl = lambda iv, data: _ofb_xor(aes.encrypt_block, iv, data)
        self.backend = "pure-python (slow)"

    def apply(self, iv: bytes, data: bytes) -> bytes:
        if len(iv) != 16:
            raise ExportError("IV must be 16 bytes")
        return self._impl(iv, data)


class _BcryptEcb:
    """AES-ECB single blocks via Windows CNG; OFB chaining done here."""

    def __init__(self, key: bytes):
        import ctypes
        from ctypes import wintypes

        self._ct = ctypes
        bcrypt = ctypes.WinDLL("bcrypt.dll")
        self._bcrypt = bcrypt
        bcrypt.BCryptOpenAlgorithmProvider.argtypes = [
            ctypes.POINTER(wintypes.HANDLE), wintypes.LPCWSTR,
            wintypes.LPCWSTR, wintypes.ULONG]
        bcrypt.BCryptOpenAlgorithmProvider.restype = wintypes.LONG
        bcrypt.BCryptSetProperty.argtypes = [
            wintypes.HANDLE, wintypes.LPCWSTR, ctypes.c_char_p,
            wintypes.ULONG, wintypes.ULONG]
        bcrypt.BCryptSetProperty.restype = wintypes.LONG
        bcrypt.BCryptGenerateSymmetricKey.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE),
            ctypes.c_void_p, wintypes.ULONG, ctypes.c_char_p,
            wintypes.ULONG, wintypes.ULONG]
        bcrypt.BCryptGenerateSymmetricKey.restype = wintypes.LONG
        bcrypt.BCryptEncrypt.argtypes = [
            wintypes.HANDLE, ctypes.c_char_p, wintypes.ULONG,
            ctypes.c_void_p, ctypes.c_char_p, wintypes.ULONG,
            ctypes.c_void_p, wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG), wintypes.ULONG]
        bcrypt.BCryptEncrypt.restype = wintypes.LONG
        alg = wintypes.HANDLE()
        status = bcrypt.BCryptOpenAlgorithmProvider(
            ctypes.byref(alg), "AES", None, 0)
        if status != 0:
            raise ExportError(f"BCryptOpenAlgorithmProvider failed: {status:#x}")
        self._alg = alg
        mode = "ChainingModeECB"
        buf = mode.encode("utf-16-le")
        status = bcrypt.BCryptSetProperty(
            alg, "ChainingMode", buf, len(buf), 0)
        if status != 0:
            raise ExportError(f"BCryptSetProperty failed: {status:#x}")
        key_handle = wintypes.HANDLE()
        status = bcrypt.BCryptGenerateSymmetricKey(
            alg, ctypes.byref(key_handle), None, 0, key, len(key), 0)
        if status != 0:
            raise ExportError(f"BCryptGenerateSymmetricKey failed: {status:#x}")
        self._key = key_handle

    def _encrypt_block(self, block: bytes) -> bytes:
        ct = self._ct
        out = ct.create_string_buffer(16)
        out_len = ct.c_ulong(0)
        status = self._bcrypt.BCryptEncrypt(
            self._key, block, 16, None, None, 0,
            out, 16, ct.byref(out_len), 0)
        if status != 0:
            raise ExportError(f"BCryptEncrypt failed: {status:#x}")
        return out.raw[:16]

    def ofb(self, iv: bytes, data: bytes) -> bytes:
        return _ofb_xor(self._encrypt_block, iv, data)


class _OpenSslOfb:
    """AES-OFB via the system OpenSSL libcrypto (EVP interface)."""

    def __init__(self, key: bytes):
        import ctypes
        import ctypes.util

        name = ctypes.util.find_library("crypto") or "libcrypto.so.3"
        lib = ctypes.CDLL(name)
        self._lib = lib
        self._key = key
        lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
        lib.EVP_CIPHER_CTX_new.argtypes = []
        lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
        lib.EVP_EncryptInit_ex.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_char_p, ctypes.c_char_p]
        lib.EVP_EncryptInit_ex.restype = ctypes.c_int
        lib.EVP_EncryptUpdate.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
        lib.EVP_EncryptUpdate.restype = ctypes.c_int
        cipher_fn = lib.EVP_aes_128_ofb if len(key) == 16 else lib.EVP_aes_256_ofb
        cipher_fn.restype = ctypes.c_void_p
        cipher_fn.argtypes = []
        self._cipher = cipher_fn()

    def run(self, iv: bytes, data: bytes) -> bytes:
        import ctypes

        lib = self._lib
        ctx = lib.EVP_CIPHER_CTX_new()
        if not ctx:
            raise ExportError("EVP_CIPHER_CTX_new failed")
        try:
            if lib.EVP_EncryptInit_ex(ctx, self._cipher, None,
                                      self._key, iv) != 1:
                raise ExportError("EVP_EncryptInit_ex failed")
            out = ctypes.create_string_buffer(len(data) + 16)
            out_len = ctypes.c_int(0)
            if lib.EVP_EncryptUpdate(ctx, out, ctypes.byref(out_len),
                                     data, len(data)) != 1:
                raise ExportError("EVP_EncryptUpdate failed")
            return out.raw[:out_len.value]
        finally:
            lib.EVP_CIPHER_CTX_free(ctx)


# --------------------------------------------------------------------------
# Key derivation
# --------------------------------------------------------------------------

_SALT = b"0987654321"


def machine_id_key(machine_id: str, timestamp: str) -> str:
    """Hex key of the machine-id scheme (Viber 27.x / 29.x)."""
    mid = machine_id.strip().encode()
    ts = str(timestamp).encode()
    a = bytearray(40 + len(ts))
    a[:min(30, len(mid))] = mid[:30]
    a[30:40] = _SALT
    a[40:] = ts
    sha_a = hashlib.sha1(bytes(a)).digest()
    b = bytearray(10 + len(ts) + 30)
    b[0:10] = _SALT
    b[10:10 + len(ts)] = ts
    tail = mid[-30:]
    b[10 + len(ts):10 + len(ts) + len(tail)] = tail
    sha_b = hashlib.sha1(bytes(b)).digest()
    joined_hex = (sha_a[-15:] + sha_b[:5]).hex()
    return hashlib.sha256(joined_hex.encode()).hexdigest()


def username_key(user: str) -> str:
    """Hex key of the username/SID scheme (older profiles)."""
    return f"aes128:{user[::-1]}".encode().hex()


def secret_to_aes_key(hexkey: str) -> bytes | None:
    """SEE key bytes from a hexkey: prefix picks length, bytes repeat."""
    try:
        secret = bytes.fromhex(hexkey.strip())
    except ValueError:
        return None
    if secret.startswith(b"aes256:"):
        secret, size = secret[7:], 32
    elif secret.startswith(b"aes128:"):
        secret, size = secret[7:], 16
    else:
        size = 16
    if not secret:
        return None
    repeats = (size + len(secret) - 1) // len(secret)
    return (secret * repeats)[:size]


# --------------------------------------------------------------------------
# Profile discovery and machine identity (read-only)
# --------------------------------------------------------------------------

@dataclass
class Profile:
    db_path: Path                 # .../<phone>/viber.db (original, untouched)
    phone: str = ""
    config_path: Path | None = None


def find_profiles() -> list[Profile]:
    bases = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        bases.append(Path(appdata) / "ViberPC")
    home = Path.home()
    bases += [
        home / ".ViberPC",
        home / "Library" / "Application Support" / "ViberPC",
        home / ".local" / "share" / "ViberPC",
    ]
    profiles = []
    for base in bases:
        if not base.is_dir():
            continue
        config = base / "config.db"
        for child in sorted(base.iterdir()):
            db = child / "viber.db"
            if child.is_dir() and db.is_file():
                profiles.append(Profile(
                    db_path=db, phone=child.name,
                    config_path=config if config.is_file() else None))
    return profiles


def windows_machine_guid() -> str | None:
    try:
        import winreg

        with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography") as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(value)
    except Exception:
        return None


def windows_user_sid() -> str | None:
    try:
        import ctypes
        from ctypes import wintypes

        advapi = ctypes.WinDLL("advapi32.dll")
        kernel = ctypes.WinDLL("kernel32.dll")
        token = wintypes.HANDLE()
        TOKEN_QUERY = 0x0008
        if not advapi.OpenProcessToken(
                kernel.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            size = wintypes.DWORD(0)
            advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            if not advapi.GetTokenInformation(
                    token, 1, buf, size, ctypes.byref(size)):
                return None
            sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
            text = wintypes.LPWSTR()
            if not advapi.ConvertSidToStringSidW(sid_ptr, ctypes.byref(text)):
                return None
            try:
                return text.value
            finally:
                kernel.LocalFree(text)
        finally:
            kernel.CloseHandle(token)
    except Exception:
        return None


def system_machine_id() -> str | None:
    if sys.platform.startswith("win"):
        return windows_machine_guid()
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            value = Path(path).read_text().strip()
            if value:
                return value
        except OSError:
            pass
    return None


def account_timestamp(config_copy: Path | None, phone: str) -> str | None:
    """Accounts.TimeStamp from a COPY of config.db. Nothing else is read."""
    if config_copy is None or not config_copy.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{config_copy}?mode=ro", uri=True)
        try:
            cols = [r[1] for r in con.execute("PRAGMA table_info(Accounts)")]
            if "TimeStamp" not in cols:
                return None
            # Pick the row for this phone when a phone-like column exists.
            phone_cols = [c for c in cols
                          if c.lower() in ("phonenumber", "phone", "number",
                                           "accountid", "id")]
            rows = con.execute(
                "SELECT TimeStamp"
                + (f", {phone_cols[0]}" if phone_cols else "")
                + " FROM Accounts").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    digits = re.sub(r"\D", "", phone or "")
    for row in rows:
        if digits and len(row) > 1 and digits in re.sub(r"\D", "", str(row[1])):
            return str(row[0])
    return str(rows[0][0]) if rows else None


def candidate_keys(machine_id, timestamp, users, explicit):
    """(scheme name, hexkey) pairs in the order to try. Names only are
    ever printed; key material stays in memory."""
    out, seen = [], set()

    def add(scheme, hexkey):
        if hexkey and hexkey not in seen:
            seen.add(hexkey)
            out.append((scheme, hexkey))

    if explicit:
        add("explicit", explicit)
    if machine_id and timestamp and str(timestamp) != "0":
        stripped = re.sub(r"[{} \- /]", "", machine_id.strip())
        for variant in (stripped.lower(), stripped, machine_id.strip()):
            add("machine-id", machine_id_key(variant, str(timestamp)))
    for user in users:
        if user:
            add("username/sid", username_key(user))
    return out


# --------------------------------------------------------------------------
# SEE page decryption + WAL recovery (on copies only)
# --------------------------------------------------------------------------

@dataclass
class Layout:
    page_size: int
    reserve: int

    @property
    def usable(self) -> int:
        return self.page_size - self.reserve

    def nonce(self, page: bytes) -> bytes:
        n = bytearray(NONCE_LEN)
        take = min(self.reserve, NONCE_LEN)
        n[:take] = page[self.usable:self.usable + take]
        return bytes(n)


def read_layout(head: bytes) -> Layout:
    if len(head) < 21:
        raise ExportError("file too short to be an SQLite database")
    raw = struct.unpack(">H", head[16:18])[0]
    page_size = 65536 if raw == 1 else raw
    if page_size < 512 or page_size > 65536 or page_size & (page_size - 1):
        raise ExportError(f"not an SQLite database (page size field {raw})")
    reserve = head[20]
    if page_size - reserve < 480:
        raise ExportError(f"not an SQLite database (reserve {reserve})")
    return Layout(page_size, reserve)


def decrypt_page(cipher: AesOfb, pgno: int, page: bytes,
                 layout: Layout) -> bytes:
    if len(page) != layout.page_size:
        raise ExportError(f"page {pgno}: {len(page)} bytes, "
                          f"expected {layout.page_size}")
    if not any(page):
        return page  # zero page (e.g. lock page) stays zero
    iv = struct.pack("<I", pgno) + layout.nonce(page)
    plain = bytearray(page)
    plain[:layout.usable] = cipher.apply(iv, page[:layout.usable])
    if pgno == 1:
        plain[16:24] = page[16:24]  # header bytes SEE leaves in the clear
    return bytes(plain)


def key_opens(cipher: AesOfb, page1: bytes, layout: Layout) -> bool:
    return decrypt_page(cipher, 1, page1, layout)[:16] == SQLITE_MAGIC


def _wal_checksum(data: bytes, s1: int, s2: int, big_endian: bool):
    fmt = ">II" if big_endian else "<II"
    for off in range(0, len(data), 8):
        x, y = struct.unpack(fmt, data[off:off + 8])
        s1 = (s1 + x + s2) & 0xFFFFFFFF
        s2 = (s2 + y + s1) & 0xFFFFFFFF
    return s1, s2


def wal_committed_frames(wal: bytes, page_size: int):
    """Yield (pgno, encrypted page, db_size_pages) for frames up to the
    last valid commit frame. Stops at the first invalid frame."""
    if len(wal) < 32:
        return []
    magic, _fmt, wal_page_size = struct.unpack(">III", wal[:12])
    if magic not in (0x377F0682, 0x377F0683):
        return []
    if wal_page_size != page_size:
        return []
    big_endian = bool(magic & 1)
    salt = wal[16:24]
    s1, s2 = _wal_checksum(wal[:24], 0, 0, big_endian)
    if struct.unpack(">II", wal[24:32]) != (s1, s2):
        return []
    frames = []
    committed = []
    off = 32
    frame_size = 24 + page_size
    while off + frame_size <= len(wal):
        header = wal[off:off + 24]
        pgno, db_size = struct.unpack(">II", header[:8])
        if header[8:16] != salt or pgno == 0:
            break
        page = wal[off + 24:off + frame_size]
        s1, s2 = _wal_checksum(header[:8], s1, s2, big_endian)
        s1, s2 = _wal_checksum(page, s1, s2, big_endian)
        if struct.unpack(">II", header[16:24]) != (s1, s2):
            break
        frames.append((pgno, page, db_size))
        if db_size:
            committed = list(frames)
        off += frame_size
    return committed


@dataclass
class DecryptedDb:
    path: Path
    scheme: str            # key scheme name, or "plain"
    backend: str
    layout: Layout
    wal_frames_applied: int = 0


def decrypt_copy(db_copy: Path, wal_copy: Path | None, out_path: Path,
                 candidates) -> DecryptedDb:
    data = db_copy.read_bytes()
    if len(data) < 512:
        raise ExportError("viber.db copy is too small")
    layout = read_layout(data[:64])
    if len(data) % layout.page_size:
        raise ExportError("viber.db size is not a whole number of pages; "
                          "close Viber Desktop and try again")
    page1 = data[:layout.page_size]

    cipher, scheme = None, None
    if page1[:16] == SQLITE_MAGIC:
        scheme = "plain"
    else:
        for name, hexkey in candidates:
            key = secret_to_aes_key(hexkey)
            if key is None:
                continue
            trial = AesOfb(key)
            if key_opens(trial, page1, layout):
                cipher, scheme = trial, name
                break
        if cipher is None:
            tried = ", ".join(sorted({n for n, _ in candidates})) or "none"
            raise ExportError(
                f"no key opened viber.db (schemes tried: {tried}). "
                "Run on the PC where Viber Desktop is signed in, close "
                "Viber first, or pass --machine-id / --user / --key.")

    lock_page = LOCK_BYTE // layout.page_size + 1
    pages = []
    for i in range(0, len(data), layout.page_size):
        pgno = i // layout.page_size + 1
        page = data[i:i + layout.page_size]
        if cipher is not None and pgno != lock_page:
            page = decrypt_page(cipher, pgno, page, layout)
        pages.append(bytearray(page))

    applied = 0
    if wal_copy is not None and wal_copy.is_file() and wal_copy.stat().st_size:
        frames = wal_committed_frames(wal_copy.read_bytes(), layout.page_size)
        final_size = None
        for pgno, page, db_size in frames:
            if cipher is not None and pgno != lock_page:
                page = decrypt_page(cipher, pgno, page, layout)
            while len(pages) < pgno:
                pages.append(bytearray(layout.page_size))
            pages[pgno - 1] = bytearray(page)
            applied += 1
            if db_size:
                final_size = db_size
        if final_size:
            pages = pages[:final_size]

    out_path.write_bytes(b"".join(bytes(p) for p in pages))
    return DecryptedDb(path=out_path, scheme=scheme,
                       backend=cipher.backend if cipher else "none (plain)",
                       layout=layout, wal_frames_applied=applied)


# --------------------------------------------------------------------------
# Reading chats and messages (schema 69 = Viber 27.x, 83/85 = 29.x)
# --------------------------------------------------------------------------

MESSAGE_TYPES = {
    0: "placeholder", 1: "text", 2: "photo", 3: "video", 4: "sticker",
    5: "location", 6: "voice", 7: "voice", 8: "formatted", 9: "link",
    10: "contact", 11: "file", 15: "pin", 65: "service", 66: "service",
    67: "service", 69: "service", 72: "deleted", 77: "service", 80: "call",
}

SERVICE_TEXT = {
    66: "added {members}",
    67: "added {members}",
    69: "removed {members}",
    77: "left the group",
}


def clean_name(name) -> str:
    if not name:
        return ""
    return str(name).replace("\u2068", "").replace("\u2069", "").strip()


@dataclass
class Chat:
    chat_id: int
    name: str
    kind: str              # group / community / direct
    token: str = ""
    message_count: int = 0
    last_ts: int = 0
    members: list = field(default_factory=list)


@dataclass
class Message:
    event_id: int
    token: str
    ts_ms: int
    direction: int
    type_code: int
    sender: str
    sender_number: str
    text: str
    raw_body: str = ""
    info: dict = field(default_factory=dict)
    payload_path: str = ""
    duration: int | None = None
    reactions: list = field(default_factory=list)
    quote: str = ""
    forwarded: bool = False
    edited: bool = False
    media_file: str = ""   # relative path when media was copied (B7)


def _truthy(value) -> bool:
    """JSON-ish truthiness: string "false"/"no"/"0" must be False (B8)."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


class History:
    def __init__(self, db_path: Path, owner_phone: str = ""):
        # check_same_thread=False: the UI loads chats in one worker thread
        # and exports in another. Access is read-only and serialized by
        # the caller's busy flag / single CLI flow.
        self.con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True,
                                   check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.owner_phone = re.sub(r"\D", "", owner_phone or "")
        tables = {r[0] for r in self.con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "Events" not in tables or "ChatInfo" not in tables:
            raise ExportError("decrypted database has no Events/ChatInfo "
                              "tables; unsupported Viber schema")
        event_cols = {r[1] for r in self.con.execute(
            "PRAGMA table_info(Events)")}
        self.schema = "83+" if "MessageType" in event_cols else "69"
        if self.schema == "69" and "Messages" not in tables:
            raise ExportError("schema 69 database without Messages table")
        self._tables = tables
        self._reactions = self._load_reactions()
        self._contacts = {}
        self._mid_names = {}
        for row in self.con.execute(
                "SELECT ContactID, Name, ClientName, Number, MID "
                "FROM Contact"):
            name = clean_name(row["Name"]) or clean_name(row["ClientName"])
            self._contacts[row["ContactID"]] = {
                "name": name, "number": row["Number"] or ""}
            if row["MID"]:
                self._mid_names[str(row["MID"])] = name or str(row["Number"] or row["MID"])
        self.owner_name = "Me"
        for contact in self._contacts.values():
            if self.owner_phone and re.sub(
                    r"\D", "", contact["number"]) == self.owner_phone:
                if contact["name"]:
                    self.owner_name = contact["name"]
                break

    def _load_reactions(self) -> dict:
        """Schema 83+ Reactions table, column names vary by build: detect
        the event reference / value / contact columns defensively (B6)."""
        if "Reactions" not in self._tables:
            return {}
        cols = [r[1] for r in self.con.execute("PRAGMA table_info(Reactions)")]
        lower = {c.lower(): c for c in cols}
        def pick(*names):
            for n in names:
                if n in lower:
                    return lower[n]
            return None
        ref = pick("eventid", "messageid", "eventtoken", "token", "msgtoken")
        val = pick("reaction", "emoji", "type", "value", "reactiontype")
        who = pick("contactid", "mid", "memberid", "senderid")
        if not ref or not val:
            return {}
        sel = [ref, val] + ([who] if who else [])
        out = {}
        try:
            for row in self.con.execute(
                    f"SELECT {', '.join(sel)} FROM Reactions"):
                key = row[0]
                entry = {"reaction": str(row[1])}
                if who and row[2] is not None:
                    entry["by"] = row[2]
                out.setdefault(key, []).append(entry)
                out.setdefault(str(key), []).append(entry)
        except sqlite3.Error:
            return {}
        return out

    @staticmethod
    def _parse_markers(info: dict):
        """Reply/quote, forwarded, edited markers from Info JSON (B8).
        Key names vary by build, so match case-insensitively."""
        quote, forwarded, edited = "", False, False
        def walk(obj, depth=0):
            nonlocal quote, forwarded, edited
            if depth > 2 or not isinstance(obj, dict):
                return
            for k, v in obj.items():
                lk = str(k).lower()
                if lk in ("quote", "quoted", "reply", "replyto",
                          "quotedmessage", "originalmessage"):
                    if isinstance(v, dict):
                        quote = quote or str(
                            v.get("text") or v.get("body") or
                            v.get("Text") or v.get("Body") or "")
                    elif v:
                        quote = quote or str(v)
                elif lk in ("forwarded", "isforwarded", "forward"):
                    forwarded = forwarded or _truthy(v)
                elif lk in ("edited", "isedited", "edit", "modified"):
                    edited = edited or _truthy(v)
                elif isinstance(v, dict):
                    walk(v, depth + 1)
        walk(info)
        return quote, forwarded, edited

    def close(self):
        self.con.close()

    def _contact_label(self, contact_id) -> tuple[str, str]:
        contact = self._contacts.get(contact_id, {})
        name = contact.get("name") or contact.get("number") or "Unknown"
        return name, contact.get("number", "")

    def chats(self) -> list[Chat]:
        rows = self.con.execute("""
            SELECT c.ChatID, c.Name, c.Token, c.Flags, c.PGType,
                   COUNT(e.EventID) AS n, MAX(e.TimeStamp) AS last_ts
            FROM ChatInfo c LEFT JOIN Events e ON e.ChatID = c.ChatID
            GROUP BY c.ChatID ORDER BY last_ts DESC""").fetchall()
        members = {}
        try:
            for row in self.con.execute(
                    "SELECT ChatID, ContactID FROM ChatRelation"):
                members.setdefault(row["ChatID"], []).append(row["ContactID"])
        except sqlite3.Error:
            pass
        chats = []
        for row in rows:
            member_ids = members.get(row["ChatID"], [])
            member_names = [self._contact_label(i)[0] for i in member_ids]
            name = clean_name(row["Name"])
            if row["PGType"] == 3:
                kind = "community"
            elif (row["Flags"] or 0) & 0x4:
                kind = "group"
            else:
                kind = "direct"
            if not name:
                others = [n for i, n in zip(member_ids, member_names)
                          if re.sub(r"\D", "", self._contacts.get(i, {})
                                    .get("number", "")) != self.owner_phone]
                name = ", ".join(others) or f"Chat {row['ChatID']}"
            chats.append(Chat(
                chat_id=row["ChatID"], name=name, kind=kind,
                token=row["Token"] or "", message_count=row["n"] or 0,
                last_ts=row["last_ts"] or 0, members=member_names))
        return chats

    def messages(self, chat_id: int, since_ms=None, until_ms=None,
                 search=None) -> list[Message]:
        return list(self.iter_messages(chat_id, since_ms, until_ms, search))

    def iter_messages(self, chat_id: int, since_ms=None, until_ms=None,
                      search=None):
        """Stream messages one at a time (D11: no whole-chat list)."""
        if self.schema == "83+":
            sql = """
                SELECT e.EventID, e.Token, e.TimeStamp, e.Direction,
                       e.ContactID, e.MessageType AS Type, e.Body, e.Info,
                       e.PayloadPath, e.Duration, NULL AS Subject,
                       NULL AS StickerID
                FROM Events e WHERE e.ChatID = ?"""
        else:
            sql = """
                SELECT e.EventID, e.Token, e.TimeStamp, e.Direction,
                       e.ContactID, m.Type, m.Body, m.Info, m.PayloadPath,
                       m.Duration, m.Subject, m.StickerID, e.Type AS EventType
                FROM Events e LEFT JOIN Messages m ON m.EventID = e.EventID
                WHERE e.ChatID = ?"""
        params: list = [chat_id]
        if since_ms is not None:
            sql += " AND e.TimeStamp >= ?"
            params.append(since_ms)
        if until_ms is not None:
            sql += " AND e.TimeStamp < ?"
            params.append(until_ms)
        if search:
            col = "m.Body" if self.schema == "69" else "e.Body"
            sql += f" AND {col} LIKE ? ESCAPE '\\'"
            esc = (search.replace("\\", "\\\\").replace("%", "\\%")
                   .replace("_", "\\_"))
            params.append(f"%{esc}%")
        sql += " ORDER BY e.TimeStamp, e.EventID"
        for row in self.con.execute(sql, params):
            keys = row.keys()
            event_type = row["EventType"] if "EventType" in keys else None
            type_code = row["Type"]
            if event_type == 1:
                type_code = 80          # call (schema 69)
            elif event_type == 3:
                type_code = -3          # like / reaction (schema 69)
            if type_code is None:
                type_code = 1 if row["Body"] else 0
            sender, number = self._contact_label(row["ContactID"])
            if row["Direction"] == 1:
                sender = self.owner_name
            info = {}
            if row["Info"]:
                try:
                    parsed = json.loads(row["Info"])
                    if isinstance(parsed, dict):
                        info = parsed
                except (ValueError, TypeError):
                    pass
            msg = Message(
                event_id=row["EventID"], token=str(row["Token"] or ""),
                ts_ms=row["TimeStamp"] or 0, direction=row["Direction"] or 0,
                type_code=type_code, sender=sender, sender_number=number,
                text="", raw_body=row["Body"] or "", info=info,
                payload_path=row["PayloadPath"] or "",
                duration=row["Duration"])
            msg.text = self._render(msg, row)
            msg.quote, msg.forwarded, msg.edited = \
                self._parse_markers(info)
            seen = set()
            for key in (msg.event_id, msg.token):
                for entry in self._reactions.get(key, []):
                    marker = (str(entry.get("reaction")),
                              str(entry.get("by", "")))
                    if marker not in seen:
                        seen.add(marker)
                        msg.reactions.append(entry)
            yield msg

    def _member_names(self, body: str) -> str:
        names = []
        for mid in re.split(r"[,\s]+", body.strip()):
            if mid:
                names.append(self._mid_names.get(mid, mid))
        return ", ".join(names) or "a member"

    def _render(self, msg: Message, row) -> str:
        code, body, info = msg.type_code, msg.raw_body.strip(), msg.info
        file_info = info.get("fileInfo") or {}
        filename = (file_info.get("FileName") or file_info.get("fileName")
                    or Path(msg.payload_path).name if msg.payload_path else
                    file_info.get("FileName") or "")
        if code in (1, 8):
            return body or (row["Subject"] or "")
        if code == 9:
            parts = [body, info.get("Title", ""), info.get("URL", "")]
            return "\n".join(p for p in parts if p) or "[Link]"
        if code in (2, 3, 11):
            label = {2: "Photo", 3: "Video", 11: "File"}[code]
            text = f"[{label}" + (f": {filename}" if filename else "") + "]"
            return text + (f" {body}" if body and body != filename else "")
        if code == 4:
            sticker = row["StickerID"] if "StickerID" in row.keys() else None
            return f"[Sticker {sticker or body}]".replace(" ]", "]")
        if code in (6, 7):
            secs = round((msg.duration or 0) / 1000)
            return f"[Voice message{f' {secs}s' if secs else ''}]"
        if code == 5:
            lat = info.get("Latitude") or info.get("latitude") or ""
            lon = info.get("Longitude") or info.get("longitude") or ""
            return f"[Location {lat},{lon}]" if lat else "[Location]"
        if code == 10:
            name = info.get("Name", "")
            phone = info.get("PhoneNumber", "")
            return f"[Contact: {name} {phone}]".strip()
        if code == 15:
            pin = info.get("pin") or {}
            return f"[Pinned: {pin.get('text', body)}]"
        if code in SERVICE_TEXT:
            return "[Service: " + SERVICE_TEXT[code].format(
                members=self._member_names(body)) + "]"
        if code == 65:
            return "[Service message]"
        if code == 72:
            return "[Deleted message]"
        if code == 80:
            secs = msg.duration or 0
            return f"[Call{f' {secs}s' if secs else ''}]"
        if code == -3:
            return "[Reaction]"
        if code == 0:
            return "[Placeholder]"
        return body or f"[Type {code}]"


# --------------------------------------------------------------------------
# Export writers
# --------------------------------------------------------------------------

def fmt_dt(ts_ms: int) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000, tz=YANGON)


_RESERVED = {"CON", "PRN", "AUX", "NUL"} | \
    {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


def safe_filename(name: str, chat_id: int) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)[:80].strip(" .") or "chat"
    if cleaned.split(".")[0].upper() in _RESERVED:
        cleaned += "_"
    return f"{cleaned} [{chat_id}]"


def _url_quote(segment: str) -> str:
    """Percent-encode a path segment (no network library needed)."""
    safe = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    return "".join(ch if ch in safe else "".join(
        f"%{b:02X}" for b in ch.encode("utf-8")) for ch in segment)


def csv_safe(value) -> str:
    """Neutralize spreadsheet formula injection (A1): a cell starting
    with = + - @ (after whitespace) gets a leading apostrophe."""
    text = "" if value is None else str(value)
    if text.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def _markers(msg: Message) -> str:
    parts = []
    if msg.forwarded:
        parts.append("[Forwarded]")
    if msg.quote:
        parts.append(f"[Reply to: {msg.quote}]")
    if msg.edited:
        parts.append("[Edited]")
    if msg.reactions:
        parts.append("[Reactions: " + ", ".join(
            str(r.get("reaction", "")) for r in msg.reactions) + "]")
    return " ".join(parts)


class _ChatWriters:
    """Streaming writers for one chat (D11): open once, write per
    message, never hold the whole chat in memory."""

    def __init__(self, out_dir: Path, base: str, chat: Chat, formats):
        self.chat = chat
        self.files = {}
        self.count = 0
        self.last_event_id = 0
        self.last_ts = 0
        for fmt in formats:
            path = out_dir / f"{base}.{fmt}"
            if fmt == "csv":
                f = path.open("w", encoding="utf-8-sig", newline="")
                w = csv.writer(f)
                w.writerow(["time_yangon", "sender", "sender_number",
                            "direction", "type", "text", "reactions",
                            "media_file"])
                self.files[fmt] = (f, w)
            elif fmt == "txt":
                f = path.open("w", encoding="utf-8")
                f.write(f"Viber chat: {chat.name}\n"
                        f"Type: {chat.kind}   ChatID: {chat.chat_id}\n"
                        f"Exported: {datetime.now(YANGON):%Y-%m-%d %H:%M} "
                        "Asia/Yangon\n\n")
                self.files[fmt] = (f, None)
            elif fmt == "html":
                f = path.open("w", encoding="utf-8")
                f.write("<!DOCTYPE html>\n<html><head><meta charset="
                        "\"utf-8\"><meta name=\"viewport\" content="
                        "\"width=device-width, initial-scale=1\">"
                        f"<title>{html_lib.escape(chat.name)}</title>"
                        "<style>body{font-family:system-ui,sans-serif;"
                        "max-width:760px;margin:0 auto;padding:16px;"
                        "line-height:1.5}.m{margin:0 0 10px}.t{color:#888;"
                        "font-size:.8em}.s{font-weight:600}.out{text-align:"
                        "right}img,video{max-width:100%;border-radius:8px}"
                        ".q{color:#666;border-left:3px solid #ccc;"
                        "padding-left:8px}</style></head><body>"
                        f"<h2>{html_lib.escape(chat.name)}</h2>")
                self.files[fmt] = (f, None)
            else:  # jsonl
                self.files[fmt] = (path.open("w", encoding="utf-8"), None)

    def write(self, msg: Message):
        self.count += 1
        self.last_event_id = max(self.last_event_id, msg.event_id or 0)
        self.last_ts = max(self.last_ts, msg.ts_ms or 0)
        chat = self.chat
        markers = _markers(msg)
        text = (markers + " " + msg.text).strip() if markers else msg.text
        for fmt, (f, w) in self.files.items():
            if fmt == "txt":
                dt = fmt_dt(msg.ts_ms)
                body = text.replace("\r\n", "\n")
                first, _, rest = body.partition("\n")
                f.write(f"[{dt:%Y-%m-%d %H:%M:%S}] {msg.sender}: {first}\n")
                for extra in rest.split("\n") if rest else []:
                    f.write(f"    {extra}\n")
            elif fmt == "jsonl":
                f.write(json.dumps({
                    "chat_id": chat.chat_id, "chat_name": chat.name,
                    "chat_kind": chat.kind, "event_id": msg.event_id,
                    "token": msg.token,
                    "time_yangon": fmt_dt(msg.ts_ms).isoformat(),
                    "ts_ms": msg.ts_ms,
                    "direction": "out" if msg.direction == 1 else "in",
                    "sender": msg.sender,
                    "sender_number": msg.sender_number,
                    "type": MESSAGE_TYPES.get(msg.type_code,
                                              f"type{msg.type_code}"),
                    "type_code": msg.type_code, "text": msg.text,
                    "payload_path": msg.payload_path,
                    "reactions": msg.reactions, "quote": msg.quote,
                    "forwarded": msg.forwarded, "edited": msg.edited,
                    "media_file": msg.media_file,
                }, ensure_ascii=False) + "\n")
            elif fmt == "csv":
                w.writerow([
                    fmt_dt(msg.ts_ms).strftime("%Y-%m-%d %H:%M:%S"),
                    csv_safe(msg.sender), csv_safe(msg.sender_number),
                    "out" if msg.direction == 1 else "in",
                    MESSAGE_TYPES.get(msg.type_code,
                                      f"type{msg.type_code}"),
                    csv_safe(text),
                    csv_safe(", ".join(str(r.get("reaction", ""))
                                       for r in msg.reactions)),
                    csv_safe(msg.media_file)])
            elif fmt == "html":
                esc = html_lib.escape
                cls = "m out" if msg.direction == 1 else "m"
                f.write(f'<div class="{cls}"><span class="t">'
                        f'{fmt_dt(msg.ts_ms):%Y-%m-%d %H:%M:%S}</span> '
                        f'<span class="s">{esc(msg.sender)}</span><br>')
                if msg.quote:
                    f.write(f'<div class="q">{esc(msg.quote)}</div>')
                html_text = text.replace(f"[Reply to: {msg.quote}]", "", 1).strip() \
                    if msg.quote else text
                f.write(esc(html_text).replace("\n", "<br>"))
                if msg.media_file:
                    rel = esc("/".join(_url_quote(seg) for seg in
                                       msg.media_file.split("/")))
                    low = msg.media_file.lower()
                    if low.endswith((".jpg", ".jpeg", ".png", ".gif",
                                     ".webp")):
                        f.write(f'<br><img src="{rel}">')
                    elif low.endswith((".mp4", ".mov", ".webm")):
                        f.write(f'<br><video controls src="{rel}"></video>')
                    elif low.endswith((".mp3", ".ogg", ".m4a", ".wav")):
                        f.write(f'<br><audio controls src="{rel}"></audio>')
                    else:
                        f.write(f'<br><a href="{rel}">{rel}</a>')
                f.write("</div>\n")

    def close(self):
        for fmt, (f, _w) in self.files.items():
            if fmt == "html":
                f.write("</body></html>\n")
            f.close()


def write_txt(path: Path, chat: Chat, messages):
    w = _ChatWriters(path.parent, path.stem, chat, ["txt"])
    for msg in messages:
        w.write(msg)
    w.close()


def write_jsonl(path: Path, chat: Chat, messages):
    w = _ChatWriters(path.parent, path.stem, chat, ["jsonl"])
    for msg in messages:
        w.write(msg)
    w.close()


def write_csv(path: Path, chat: Chat, messages):
    w = _ChatWriters(path.parent, path.stem, chat, ["csv"])
    for msg in messages:
        w.write(msg)
    w.close()


def write_html(path: Path, chat: Chat, messages):
    w = _ChatWriters(path.parent, path.stem, chat, ["html"])
    for msg in messages:
        w.write(msg)
    w.close()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _copy_to_temp(src: Path, tmp: Path, name: str) -> Path:
    dst = tmp / name
    shutil.copyfile(src, dst)
    return dst


def open_history(args) -> tuple[History, DecryptedDb, tempfile.TemporaryDirectory, Profile]:
    """Copy sources to temp, decrypt the copy, open it read-only.
    The caller must clean up the TemporaryDirectory."""
    if args.db:
        db_path = Path(args.db)
        phone = db_path.parent.name
        config = Path(args.config) if args.config else db_path.parent.parent / "config.db"
        profile = Profile(db_path=db_path, phone=phone,
                          config_path=config if config.is_file() else None)
    else:
        profiles = find_profiles()
        if not profiles:
            raise ExportError(
                "no Viber Desktop profile found. Install/sign in to Viber "
                "Desktop on this PC, or pass --db <path to viber.db copy>.")
        if args.profile:
            wanted = re.sub(r"\D", "", args.profile)
            matches = [p for p in profiles
                       if re.sub(r"\D", "", p.phone) == wanted]
            if not matches:
                raise ExportError(f"profile {args.profile} not found; "
                                  f"available: {[p.phone for p in profiles]}")
            profile = matches[0]
        elif len(profiles) > 1:
            raise ExportError(
                "several Viber profiles found; pick one with --profile: "
                + ", ".join(p.phone for p in profiles))
        else:
            profile = profiles[0]
    if not profile.db_path.is_file():
        raise ExportError(f"viber.db not found: {profile.db_path}")

    tmp = tempfile.TemporaryDirectory(prefix="viber-export-tool-")
    tmp_path = Path(tmp.name)
    db_copy = _copy_to_temp(profile.db_path, tmp_path, "viber.db")
    wal_src = profile.db_path.with_name(profile.db_path.name + "-wal")
    wal_copy = (_copy_to_temp(wal_src, tmp_path, "viber.db-wal")
                if wal_src.is_file() else None)
    config_copy = (_copy_to_temp(profile.config_path, tmp_path, "config.db")
                   if profile.config_path else None)

    machine_id = args.machine_id or system_machine_id()
    timestamp = account_timestamp(config_copy, profile.phone)
    users = []
    if args.user:
        users.append(args.user)
    if sys.platform.startswith("win"):
        sid = windows_user_sid()
        if sid:
            users.append(sid)
    users.append(os.environ.get("USERNAME") or os.environ.get("USER") or "")
    explicit = args.key or os.environ.get("VIBER_KEY")
    candidates = candidate_keys(machine_id, timestamp, users, explicit)

    decrypted = decrypt_copy(db_copy, wal_copy, tmp_path / "decrypted.db",
                             candidates)
    history = History(decrypted.path, owner_phone=profile.phone)
    return history, decrypted, tmp, profile


def _parse_date(value: str, end: bool = False) -> int:
    dt = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=YANGON)
    if end:
        from datetime import timedelta
        dt += timedelta(days=1)
    return int(dt.timestamp() * 1000)


def select_chats(chats: list[Chat], patterns: list[str] | None,
                 export_all: bool) -> list[Chat]:
    if export_all or not patterns:
        return chats
    selected = []
    for pattern in patterns:
        matches = [c for c in chats
                   if pattern.lower() in c.name.lower()
                   or pattern == str(c.chat_id)]
        if not matches:
            raise ExportError(f"no chat matches '{pattern}' "
                              "(run: viber_export.py list)")
        for chat in matches:
            if chat not in selected:
                selected.append(chat)
    return selected


def cmd_info(args) -> int:
    history, decrypted, tmp, profile = open_history(args)
    try:
        chats = history.chats()
        print(f"Profile phone : {profile.phone}")
        print(f"Database      : {profile.db_path}")
        print(f"Schema        : {history.schema}")
        print(f"Key scheme    : {decrypted.scheme} "
              f"(AES backend: {decrypted.backend})")
        print(f"Page size     : {decrypted.layout.page_size} "
              f"(reserve {decrypted.layout.reserve})")
        print(f"WAL frames    : {decrypted.wal_frames_applied} applied")
        print(f"Chats         : {len(chats)}")
        print(f"Messages      : {sum(c.message_count for c in chats)}")
        return 0
    finally:
        history.close()
        tmp.cleanup()


def cmd_list(args) -> int:
    history, decrypted, tmp, profile = open_history(args)
    try:
        print(f"{'ID':>6}  {'Kind':<10} {'Messages':>8}  Last activity   Name")
        for chat in history.chats():
            last = (fmt_dt(chat.last_ts).strftime("%Y-%m-%d %H:%M")
                    if chat.last_ts else "-")
            print(f"{chat.chat_id:>6}  {chat.kind:<10} "
                  f"{chat.message_count:>8}  {last:<15} {chat.name}")
        return 0
    finally:
        history.close()
        tmp.cleanup()


def make_args(db=None, config=None, profile=None, machine_id=None,
              user=None, key=None):
    """Argument namespace for open_history(), for the UI / library use."""
    return argparse.Namespace(db=db, config=config, profile=profile,
                              machine_id=machine_id, user=user, key=key)


def _resolve_media(payload_path: str, profile) -> Path | None:
    if not payload_path:
        return None
    raw = Path(payload_path)
    candidates = [raw]
    if profile is not None:
        base = profile.db_path.parent
        candidates += [base / payload_path, base.parent / payload_path,
                       base / raw.name]
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def export_chats(history, decrypted, profile, chats, out_dir, formats,
                 since=None, until=None, search=None, include_empty=False,
                 progress=None, copy_media=False, incremental=False,
                 overwrite=False, media_only=False):
    """Export selected chats; returns the manifest dict. Used by CLI + UI.
    progress(chat, message_count, index, total_chats) is called per chat.
    Streaming (D11); optional media copy (B7), incremental (C10),
    overwrite guard (A3)."""
    bad = [f for f in formats if f not in ("txt", "jsonl", "csv", "html")]
    if bad or not formats:
        raise ExportError(
            f"unknown format(s): {bad} (use txt,jsonl,csv,html)")
    out_dir = Path(out_dir)
    prev = {}
    manifest_path = out_dir / "manifest.json"
    if incremental and manifest_path.is_file():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            prev = {c["chat_id"]: c for c in old.get("chats", [])}
        except (ValueError, OSError, KeyError):
            prev = {}
    if not overwrite and not incremental and out_dir.is_dir():
        existing = [f.name for f in out_dir.iterdir()
                    if f.is_file() and (f.name == "manifest.json" or
                                        f.suffix.lower() in
                                        (".txt", ".jsonl", ".csv", ".html"))]
        if existing:
            raise ExportError(
                f"{out_dir} already contains export file(s): "
                f"{', '.join(sorted(existing)[:5])}. Pick another folder, "
                "or pass --overwrite / --incremental.")
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_chats, total = [], 0
    for index, chat in enumerate(chats, 1):
        base = safe_filename(chat.name, chat.chat_id)
        last_id = (prev.get(chat.chat_id, {}).get("last_event_id", 0)
                   if incremental else 0)
        writers = None
        count = 0
        media_copied = 0
        for msg in history.iter_messages(chat.chat_id, since, until,
                                         search):
            if incremental and (msg.event_id or 0) <= last_id:
                continue
            if media_only and msg.type_code not in (2, 3, 6, 7, 11):
                continue
            if writers is None:
                writers = _ChatWriters(out_dir, base, chat, formats)
            if copy_media and msg.payload_path:
                src = _resolve_media(msg.payload_path, profile)
                if src is not None:
                    media_dir = out_dir / "media" / base
                    media_dir.mkdir(parents=True, exist_ok=True)
                    dest_name = f"{msg.event_id}_{src.name}"
                    dest = media_dir / dest_name
                    if not dest.exists():
                        shutil.copyfile(src, dest)
                    msg.media_file = f"media/{base}/{dest_name}"
                    media_copied += 1
            writers.write(msg)
            count += 1
        if writers is None and include_empty:
            writers = _ChatWriters(out_dir, base, chat, formats)
        if writers is None and incremental and chat.chat_id in prev:
            # No new messages: carry the previous manifest entry forward
            # so last_event_id is not lost (C10).
            manifest_chats.append(prev[chat.chat_id])
        if writers is not None:
            writers.close()
            manifest_chats.append({
                "chat_id": chat.chat_id, "name": chat.name,
                "kind": chat.kind, "messages": count,
                "last_event_id": max(last_id, writers.last_event_id),
                "last_ts": writers.last_ts,
                "media_copied": media_copied,
                "files": [f"{base}.{fmt}" for fmt in formats]})
            total += count
        if progress:
            progress(chat, count, index, len(chats))
    if incremental:
        selected_ids = {c.chat_id for c in chats}
        for chat_id, entry in prev.items():
            if chat_id not in selected_ids:
                manifest_chats.append(entry)
    manifest = {
        "tool": "viber-export-tool", "version": VERSION,
        "exported_at_yangon": datetime.now(YANGON).isoformat(),
        "profile_phone": profile.phone, "schema": history.schema,
        "key_scheme": decrypted.scheme,
        "wal_frames_applied": decrypted.wal_frames_applied,
        "source_viber_db_sha256": hashlib.sha256(
            profile.db_path.read_bytes()).hexdigest(),
        "incremental": bool(incremental),
        "total_messages": total, "chats": manifest_chats,
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8")
    return manifest


def cmd_export(args) -> int:
    formats = [f.strip().lower() for f in args.format.split(",") if f.strip()]
    history, decrypted, tmp, profile = open_history(args)
    try:
        chats = select_chats(history.chats(), args.chat, args.all)
        out_dir = Path(args.out) if args.out else Path(
            "Viber_Export_" + datetime.now(YANGON).strftime("%Y%m%d_%H%M"))
        overwrite = args.overwrite
        if (out_dir / "manifest.json").is_file() and not overwrite \
                and not args.incremental:
            if sys.stdin.isatty():
                answer = input(f"{out_dir} already contains an export. "
                               "Overwrite? [y/N] ").strip().lower()
                overwrite = answer in ("y", "yes")
                if not overwrite:
                    print("cancelled")
                    return 1
        manifest = export_chats(
            history, decrypted, profile, chats, out_dir, formats,
            since=_parse_date(args.since) if args.since else None,
            until=_parse_date(args.until, end=True) if args.until else None,
            search=args.search, include_empty=args.include_empty,
            copy_media=args.copy_media or args.media_only,
            media_only=args.media_only, incremental=args.incremental,
            overwrite=overwrite,
            progress=lambda chat, n, i, total: print(
                f"  {chat.name}: {n} messages"))
        if args.keep_decrypted:
            keep = Path(args.keep_decrypted)
            shutil.copyfile(decrypted.path, keep)
            print(f"WARNING: decrypted database kept at {keep} - "
                  "it contains your full Viber history. Delete it when done.")
        print(f"Exported {manifest['total_messages']} messages from "
              f"{len(manifest['chats'])} chat(s) to {out_dir.resolve()}")
        return 0
    finally:
        history.close()
        tmp.cleanup()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="viber_export.py",
        description="Read-only export of your own Viber Desktop history. "
                    "No network, no installs, original profile untouched.")
    parser.add_argument("--version", action="version",
                        version=f"viber-export-tool {VERSION}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", help="path to viber.db (default: auto-find)")
    common.add_argument("--config", help="path to config.db")
    common.add_argument("--profile", help="profile phone number to use")
    common.add_argument("--machine-id",
                        help="machine id / MachineGuid of the PC that "
                             "wrote the database (for copied profiles)")
    common.add_argument("--user",
                        help="Windows SID or login name for older profiles")
    common.add_argument("--key",
                        help="explicit hexkey (prefer VIBER_KEY env var)")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("info", parents=[common],
                   help="profile, schema, key scheme, counts")
    sub.add_parser("list", parents=[common], help="list chats")
    export = sub.add_parser("export", parents=[common], help="export chats")
    export.add_argument("--all", action="store_true",
                        help="export every chat (default when no --chat)")
    export.add_argument("--chat", action="append", metavar="NAME_OR_ID",
                        help="chat name substring or ChatID; repeatable")
    export.add_argument("--out", help="output folder")
    export.add_argument("--format", default="txt,jsonl",
                        help="comma list: txt,jsonl,csv,html (default txt,jsonl)")
    export.add_argument("--since", metavar="YYYY-MM-DD",
                        help="only messages on/after this Yangon date")
    export.add_argument("--until", metavar="YYYY-MM-DD",
                        help="only messages on/before this Yangon date")
    export.add_argument("--search", metavar="TEXT",
                        help="only messages containing TEXT")
    export.add_argument("--include-empty", action="store_true",
                        help="also write chats with no matching messages")
    export.add_argument("--copy-media", action="store_true",
                        help="copy photo/video/file payloads into "
                             "media/ beside the export")
    export.add_argument("--media-only", action="store_true",
                        help="export only photo/video/voice/file messages "
                             "(implies --copy-media)")
    export.add_argument("--incremental", action="store_true",
                        help="only export messages newer than the "
                             "previous manifest in --out")
    export.add_argument("--overwrite", action="store_true",
                        help="overwrite an existing export in --out")
    export.add_argument("--keep-decrypted", metavar="PATH",
                        help="keep the decrypted DB at PATH (sensitive!)")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        print("\nTip: start with  py viber_export.py list")
        return 2
    handler = {"info": cmd_info, "list": cmd_list,
               "export": cmd_export}[args.command]
    try:
        return handler(args)
    except ExportError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("cancelled", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
