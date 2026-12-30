#!/usr/bin/env python3
"""Synthetic tests for viber_export.py. No real Viber data is used.

Run:  python3 -m unittest test_viber_export -v
"""
import hashlib
import json
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path

import viber_export as vx


class TestCrypto(unittest.TestCase):
    def test_pure_aes128_vector(self):
        # FIPS-197 Appendix B
        key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
        plain = bytes.fromhex("00112233445566778899aabbccddeeff")
        cipher = vx._PureAes(key).encrypt_block(plain)
        self.assertEqual(cipher.hex(), "69c4e0d86a7b0430d8cdb78070b4c55a")

    def test_pure_aes256_vector(self):
        key = bytes(range(32))
        plain = bytes.fromhex("00112233445566778899aabbccddeeff")
        cipher = vx._PureAes(key).encrypt_block(plain)
        self.assertEqual(cipher.hex(), "8ea2b7ca516745bfeafc49904b496089")

    def test_ofb_backend_matches_pure(self):
        key = bytes(range(16))
        iv = bytes(range(16, 32))
        data = bytes(range(256)) * 3
        expected = vx._ofb_xor(vx._PureAes(key).encrypt_block, iv, data)
        self.assertEqual(vx.AesOfb(key).apply(iv, data), expected)

    def test_machine_id_key_vector(self):
        self.assertEqual(
            vx.machine_id_key("0123456789abcdef0123456789abcdef",
                              "1700000000"),
            "a8ada8e3c093e42ce6bae39a2bb9ec25ee3a6a1e9f8062971c377be147d84624")

    def test_username_key_vector(self):
        self.assertEqual(vx.username_key("alice"),
                         "6165733132383a6563696c61")

    def test_secret_to_aes_key(self):
        self.assertEqual(
            vx.secret_to_aes_key(vx.username_key("alice")),
            b"ecilaecilaecilae")
        long_hex = bytes(range(32)).hex()
        self.assertEqual(vx.secret_to_aes_key(long_hex), bytes(range(16)))
        self.assertIsNone(vx.secret_to_aes_key("zz"))


def encrypt_page(cipher, pgno, page, layout, nonce):
    """Inverse of decrypt_page, for building synthetic encrypted DBs."""
    page = bytearray(page)
    usable = layout.usable
    take = min(layout.reserve, vx.NONCE_LEN)
    page[usable:usable + take] = nonce[:take]
    iv = struct.pack("<I", pgno) + layout.nonce(bytes(page))
    plain_head = bytes(page[16:24])
    page[:usable] = cipher.apply(iv, bytes(page[:usable]))
    if pgno == 1:
        page[16:24] = plain_head
    return bytes(page)


class TestDecrypt(unittest.TestCase):
    def test_page_round_trip(self):
        layout = vx.Layout(page_size=1024, reserve=12)
        cipher = vx.AesOfb(bytes(range(16)))
        for pgno in (1, 2, 700):
            plain = bytearray((i * 7 + pgno) % 256 for i in range(1024))
            if pgno == 1:
                plain[:16] = vx.SQLITE_MAGIC
                plain[16:18] = struct.pack(">H", 1024)
                plain[20] = 12
            encrypted = encrypt_page(cipher, pgno, bytes(plain), layout,
                                     bytes(range(1, 13)))
            self.assertNotEqual(encrypted[:16], bytes(plain[:16]))
            decrypted = vx.decrypt_page(cipher, pgno, encrypted, layout)
            self.assertEqual(decrypted[:layout.usable],
                             bytes(plain[:layout.usable]))
            if pgno == 1:
                self.assertTrue(vx.key_opens(cipher, encrypted, layout))

    def test_wrong_key_does_not_open(self):
        layout = vx.Layout(page_size=1024, reserve=12)
        plain = bytearray(1024)
        plain[:16] = vx.SQLITE_MAGIC
        plain[16:18] = struct.pack(">H", 1024)
        plain[20] = 12
        encrypted = encrypt_page(vx.AesOfb(bytes(range(16))), 1,
                                 bytes(plain), layout, b"\x09" * 12)
        self.assertFalse(vx.key_opens(vx.AesOfb(b"\xff" * 16),
                                      encrypted, layout))

    def test_wal_frames(self):
        page_size = 512
        layout = vx.Layout(page_size=page_size, reserve=12)
        cipher = vx.AesOfb(bytes(range(16)))
        salt = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        header = struct.pack(">IIII", 0x377F0682, 3007000, page_size, 0)
        header += salt
        s1, s2 = vx._wal_checksum(header[:24], 0, 0, False)
        header += struct.pack(">II", s1, s2)

        def frame(pgno, db_size, fill):
            page = bytes([fill]) * page_size
            fh = struct.pack(">II", pgno, db_size) + salt
            nonlocal_s = vx._wal_checksum(fh[:8], *frame.state, False)
            nonlocal_s = vx._wal_checksum(page, *nonlocal_s, False)
            frame.state = nonlocal_s
            return fh + struct.pack(">II", *nonlocal_s) + page

        frame.state = (s1, s2)
        wal = header + frame(2, 0, 0xAA) + frame(3, 3, 0xBB)
        wal += b"\x00" * (24 + page_size)  # invalid trailing frame
        frames = vx.wal_committed_frames(wal, page_size)
        self.assertEqual([(p, d) for p, _, d in frames], [(2, 0), (3, 3)])


def make_history_db(path: Path, schema83: bool):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE ChatInfo (ChatID INTEGER PRIMARY KEY, Name TEXT,
            Token TEXT, Flags INTEGER, PGType INTEGER);
        CREATE TABLE Contact (ContactID INTEGER PRIMARY KEY, Name TEXT,
            ClientName TEXT, Number TEXT, MID TEXT);
        CREATE TABLE ChatRelation (ChatID INTEGER, ContactID INTEGER,
            PGRole INTEGER);
        INSERT INTO Contact VALUES (1, 'Owner', '', '959111111111', 'm1');
        INSERT INTO Contact VALUES (2, 'Team NOC', '', '959222222222', 'm2');
        INSERT INTO ChatInfo VALUES (10, 'Team Installation', 'tok10', 4, 255);
        INSERT INTO ChatInfo VALUES (11, '', '', 0, 255);
        INSERT INTO ChatRelation VALUES (10, 1, 2), (10, 2, 1),
                                        (11, 1, 1), (11, 2, 1);
    """)
    base_ts = 1767000000000  # 2025-12-29-ish UTC ms
    if schema83:
        con.executescript("""
            CREATE TABLE Events (EventID INTEGER PRIMARY KEY, Token TEXT,
                TimeStamp INTEGER, Direction INTEGER, ChatID INTEGER,
                ContactID INTEGER, MessageType INTEGER, Body TEXT,
                Info TEXT, PayloadPath TEXT, Duration INTEGER);
        """)
        rows = [
            (1, "t1", base_ts, 0, 10, 2, 1, "Install done FAT-12", None, None, None),
            (2, "t2", base_ts + 60000, 1, 10, 1, 2, "",
             json.dumps({"fileInfo": {"FileName": "photo.jpg"}}),
             "C:/x/photo.jpg", None),
            (3, "t3", base_ts + 120000, 0, 11, 2, 1, "hello direct", None, None, None),
        ]
        con.executemany("INSERT INTO Events VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        rows)
    else:
        con.executescript("""
            CREATE TABLE Events (EventID INTEGER PRIMARY KEY, Token TEXT,
                TimeStamp INTEGER, Direction INTEGER, Type INTEGER,
                ChatID INTEGER, ContactID INTEGER);
            CREATE TABLE Messages (EventID INTEGER, Type INTEGER, Body TEXT,
                Info TEXT, PayloadPath TEXT, Duration INTEGER,
                Subject TEXT, StickerID INTEGER);
        """)
        con.executemany("INSERT INTO Events VALUES (?,?,?,?,?,?,?)", [
            (1, "t1", base_ts, 0, 0, 10, 2),
            (2, "t2", base_ts + 60000, 1, 0, 10, 1),
            (3, "t3", base_ts + 120000, 0, 0, 11, 2),
        ])
        con.executemany("INSERT INTO Messages VALUES (?,?,?,?,?,?,?,?)", [
            (1, 1, "Install done FAT-12", None, None, None, None, None),
            (2, 11, "", json.dumps({"fileInfo": {"FileName": "report.pdf"}}),
             None, None, None, None),
            (3, 1, "hello direct", None, None, None, None, None),
        ])
    con.commit()
    con.close()


class TestExport(unittest.TestCase):
    def _check(self, schema83):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "plain.db"
            make_history_db(db, schema83)
            history = vx.History(db, owner_phone="959111111111")
            try:
                chats = history.chats()
                self.assertEqual(len(chats), 2)
                group = [c for c in chats if c.chat_id == 10][0]
                self.assertEqual(group.name, "Team Installation")
                self.assertEqual(group.kind, "group")
                direct = [c for c in chats if c.chat_id == 11][0]
                self.assertEqual(direct.name, "Team NOC")
                messages = history.messages(10)
                self.assertEqual(len(messages), 2)
                self.assertEqual(messages[0].sender, "Team NOC")
                self.assertEqual(messages[0].text, "Install done FAT-12")
                self.assertEqual(messages[1].sender, "Owner")
                self.assertIn("[Photo: photo.jpg]" if schema83
                              else "[File: report.pdf]", messages[1].text)
                txt = Path(tmp) / "out.txt"
                vx.write_txt(txt, group, messages)
                self.assertIn("Install done FAT-12", txt.read_text())
                jsonl = Path(tmp) / "out.jsonl"
                vx.write_jsonl(jsonl, group, messages)
                first = json.loads(jsonl.read_text().splitlines()[0])
                self.assertEqual(first["chat_name"], "Team Installation")
            finally:
                history.close()

    def test_schema69(self):
        self._check(schema83=False)

    def test_schema83(self):
        self._check(schema83=True)

    def test_plain_db_decrypt_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "plain.db"
            make_history_db(db, schema83=True)
            out = Path(tmp) / "decrypted.db"
            result = vx.decrypt_copy(db, None, out, [])
            self.assertEqual(result.scheme, "plain")
            self.assertEqual(out.read_bytes(), db.read_bytes())

    def test_history_usable_from_another_thread(self):
        # Regression: UI loads in one worker thread, exports in another.
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "plain.db"
            make_history_db(db, schema83=True)
            holder = {}
            def load():
                holder["history"] = vx.History(db, owner_phone="959111111111")
            t = threading.Thread(target=load); t.start(); t.join()
            history = holder["history"]
            try:
                result = {}
                def read():
                    result["n"] = len(history.messages(10))
                t2 = threading.Thread(target=read); t2.start(); t2.join()
                self.assertEqual(result["n"], 2)
            finally:
                history.close()

    def test_no_network_code(self):
        source = Path(vx.__file__).read_text()
        for forbidden in ("import socket", "urllib", "requests",
                          "http.client", "subprocess"):
            self.assertNotIn(forbidden, source)


class TestImprovements130(unittest.TestCase):
    def test_csv_formula_injection(self):
        self.assertEqual(vx.csv_safe("=SUM(A1)"), "'=SUM(A1)")
        self.assertEqual(vx.csv_safe("  +cmd"), "'  +cmd")
        self.assertEqual(vx.csv_safe("normal"), "normal")
        self.assertEqual(vx.csv_safe(None), "")

    def test_reserved_filename(self):
        self.assertTrue(vx.safe_filename("CON", 5).startswith("CON_"))
        self.assertTrue(vx.safe_filename("normal", 5).startswith("normal"))

    def test_search_like_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "plain.db"
            make_history_db(db, schema83=True)
            history = vx.History(db, owner_phone="959111111111")
            try:
                # % must be literal, not wildcard: no body contains %
                self.assertEqual(history.messages(10, search="%"), [])
                self.assertEqual(
                    len(history.messages(10, search="FAT-12")), 1)
            finally:
                history.close()

    def test_reactions_and_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "plain.db"
            make_history_db(db, schema83=True)
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE Reactions (EventID INTEGER, "
                        "ContactID INTEGER, Reaction TEXT)")
            con.execute("INSERT INTO Reactions VALUES (1, 1, 'heart')")
            con.execute("UPDATE Events SET Info=? WHERE EventID=1",
                        (json.dumps({"forwarded": True, "edited": True,
                                     "quote": {"text": "earlier"}}),))
            con.commit(); con.close()
            history = vx.History(db, owner_phone="959111111111")
            try:
                msg = history.messages(10)[0]
                self.assertEqual(msg.reactions[0]["reaction"], "heart")
                self.assertTrue(msg.forwarded)
                self.assertTrue(msg.edited)
                self.assertEqual(msg.quote, "earlier")
            finally:
                history.close()

    def test_html_media_incremental_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db = tmp / "plain.db"
            make_history_db(db, schema83=True)
            media = tmp / "photo.jpg"
            media.write_bytes(b"\xff\xd8fake")
            con = sqlite3.connect(db)
            con.execute("UPDATE Events SET PayloadPath=? WHERE EventID=2",
                        (str(media),))
            con.execute("UPDATE Events SET Body=? WHERE EventID=1",
                        ("<script>alert(1)</script>",))
            con.commit(); con.close()
            history = vx.History(db, owner_phone="959111111111")
            try:
                chats = [c for c in history.chats() if c.chat_id == 10]
                profile = vx.Profile(db_path=db, phone="959111111111",
                                     config_path=None)
                decrypted = vx.DecryptedDb(
                    path=db, scheme="plain", backend="none",
                    layout=vx.Layout(4096, 0), wal_frames_applied=0)
                out = tmp / "out"
                manifest = vx.export_chats(
                    history, decrypted, profile, chats, out,
                    ["txt", "html", "csv"], copy_media=True)
                self.assertEqual(manifest["total_messages"], 2)
                html_files = list(out.glob("*.html"))
                self.assertEqual(len(html_files), 1)
                html_text = html_files[0].read_text()
                self.assertNotIn("<script>alert", html_text)
                self.assertIn("&lt;script&gt;", html_text)
                self.assertIn("<img", html_text)
                self.assertTrue(list((out / "media").rglob("*.jpg")))
                # overwrite guard
                with self.assertRaises(vx.ExportError):
                    vx.export_chats(history, decrypted, profile, chats,
                                    out, ["txt"])
                # incremental: nothing new
                manifest2 = vx.export_chats(
                    history, decrypted, profile, chats, out, ["txt"],
                    incremental=True)
                self.assertEqual(manifest2["total_messages"], 0)
            finally:
                history.close()


class TestFixes131(unittest.TestCase):
    def test_reserved_filename_with_extension(self):
        self.assertTrue(vx.safe_filename("CON.txt", 5).startswith("CON.txt_"))
        self.assertTrue(vx.safe_filename("com1.log", 5).startswith("com1.log_"))

    def test_marker_string_false(self):
        quote, forwarded, edited = vx.History._parse_markers(
            {"forwarded": "false", "edited": "0"})
        self.assertFalse(forwarded)
        self.assertFalse(edited)
        _, forwarded, edited = vx.History._parse_markers(
            {"forwarded": "true", "edited": 1})
        self.assertTrue(forwarded)
        self.assertTrue(edited)

    def test_incremental_carry_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db = tmp / "plain.db"
            make_history_db(db, schema83=True)
            history = vx.History(db, owner_phone="959111111111")
            try:
                chats = [c for c in history.chats() if c.chat_id == 10]
                profile = vx.Profile(db_path=db, phone="959111111111",
                                     config_path=None)
                decrypted = vx.DecryptedDb(
                    path=db, scheme="plain", backend="none",
                    layout=vx.Layout(4096, 0), wal_frames_applied=0)
                out = tmp / "out"
                m1 = vx.export_chats(history, decrypted, profile, chats,
                                     out, ["txt"])
                self.assertEqual(m1["total_messages"], 2)
                for _ in range(2):
                    m = vx.export_chats(history, decrypted, profile, chats,
                                        out, ["txt"], incremental=True)
                    self.assertEqual(m["total_messages"], 0)
                    self.assertEqual(len(m["chats"]), 1)
                    self.assertEqual(m["chats"][0]["last_event_id"],
                                     m1["chats"][0]["last_event_id"])
            finally:
                history.close()

    def test_overwrite_guard_export_files_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db = tmp / "plain.db"
            make_history_db(db, schema83=True)
            history = vx.History(db, owner_phone="959111111111")
            try:
                chats = [c for c in history.chats() if c.chat_id == 10]
                profile = vx.Profile(db_path=db, phone="959111111111",
                                     config_path=None)
                decrypted = vx.DecryptedDb(
                    path=db, scheme="plain", backend="none",
                    layout=vx.Layout(4096, 0), wal_frames_applied=0)
                out = tmp / "out"; out.mkdir()
                (out / "old.txt").write_text("previous")
                with self.assertRaises(vx.ExportError):
                    vx.export_chats(history, decrypted, profile, chats,
                                    out, ["txt"])
            finally:
                history.close()

    def test_html_quote_not_duplicated_and_media_encoded(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            chat = vx.Chat(chat_id=10, name="Team Installation",
                           kind="group", message_count=1, last_ts=0)
            msg = vx.Message(event_id=1, token="t", ts_ms=1767000000000,
                             direction=0, type_code=1, sender="A",
                             sender_number="", text="hello",
                             payload_path="", quote="earlier",
                             media_file="media/my chat/a b.jpg")
            vx.write_html(out / "x.html", chat, [msg])
            html_text = (out / "x.html").read_text()
            self.assertEqual(html_text.count("earlier"), 1)
            self.assertIn("media/my%20chat/a%20b.jpg", html_text)


class TestFeatures135(unittest.TestCase):
    def _export(self, tmp, **kw):
        db = tmp / "plain.db"
        make_history_db(db, schema83=True)
        history = vx.History(db, owner_phone="959111111111")
        try:
            chats = [c for c in history.chats() if c.chat_id == 10]
            profile = vx.Profile(db_path=db, phone="959111111111",
                                 config_path=None)
            decrypted = vx.DecryptedDb(
                path=db, scheme="plain", backend="none",
                layout=vx.Layout(4096, 0), wal_frames_applied=0)
            return vx.export_chats(history, decrypted, profile, chats,
                                   tmp / "out", ["txt"], **kw)
        finally:
            history.close()

    def test_keyword_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = self._export(Path(tmp), search="Install")
            self.assertGreaterEqual(m["total_messages"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            m = self._export(Path(tmp), search="no-such-word-xyz")
            self.assertEqual(m["total_messages"], 0)

    def test_media_only_keeps_photo(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = self._export(Path(tmp), media_only=True)
            self.assertEqual(m["total_messages"], 1)  # photo only


if __name__ == "__main__":
    unittest.main()
