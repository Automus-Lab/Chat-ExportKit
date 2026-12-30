// Viber Export Tool - core engine (C# port of viber_export.py).
// Safety: no network code, original profile untouched (copies only),
// decrypted copy deleted after export, keys/credentials never printed.
// SQLite via the OS library (winsqlite3.dll ships with Windows 10/11).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32;

namespace ViberExportTool
{
    public class ExportException : Exception
    {
        public ExportException(string message) : base(message) { }
    }

    // ------------------------------------------------------------ SQLite
    public sealed class SqliteDb : IDisposable
    {
#if LINUX_TEST
        private const string Lib = "libsqlite3.so.0";
#else
        private const string Lib = "winsqlite3.dll";
#endif
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_open_v2(byte[] filename, out IntPtr db, int flags, IntPtr vfs);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_prepare_v2(IntPtr db, byte[] sql, int nbyte, out IntPtr stmt, IntPtr tail);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_step(IntPtr stmt);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_finalize(IntPtr stmt);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_close(IntPtr db);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_column_count(IntPtr stmt);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern IntPtr sqlite3_column_name(IntPtr stmt, int i);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_column_type(IntPtr stmt, int i);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern IntPtr sqlite3_column_text(IntPtr stmt, int i);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_column_bytes(IntPtr stmt, int i);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern long sqlite3_column_int64(IntPtr stmt, int i);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_bind_int64(IntPtr stmt, int i, long v);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern int sqlite3_bind_text(IntPtr stmt, int i, byte[] v, int n, IntPtr destructor);
        [DllImport(Lib, CallingConvention = CallingConvention.Cdecl)]
        private static extern IntPtr sqlite3_errmsg(IntPtr db);

        private IntPtr _db;
        private static readonly IntPtr SqliteTransient = new IntPtr(-1);

        public SqliteDb(string path)
        {
            int rc = sqlite3_open_v2(Utf8(path), out _db, 1 /*READONLY*/, IntPtr.Zero);
            if (rc != 0) throw new ExportException("cannot open database copy: " + Err());
        }

        private static byte[] Utf8(string s)
        {
            var bytes = Encoding.UTF8.GetBytes(s);
            var z = new byte[bytes.Length + 1];
            Array.Copy(bytes, z, bytes.Length);
            return z;
        }

        private string Err()
        {
            if (_db == IntPtr.Zero) return "unknown";
            var p = sqlite3_errmsg(_db);
            return p == IntPtr.Zero ? "unknown" : Marshal.PtrToStringAnsi(p);
        }

        public List<Dictionary<string, object>> Query(string sql, params object[] args)
        {
            IntPtr stmt;
            int rc = sqlite3_prepare_v2(_db, Utf8(sql), -1, out stmt, IntPtr.Zero);
            if (rc != 0) throw new ExportException("SQL error: " + Err());
            try
            {
                for (int i = 0; i < args.Length; i++)
                {
                    if (args[i] is long || args[i] is int)
                        sqlite3_bind_int64(stmt, i + 1, Convert.ToInt64(args[i]));
                    else
                    {
                        var b = Encoding.UTF8.GetBytes(Convert.ToString(args[i]) ?? "");
                        sqlite3_bind_text(stmt, i + 1, b, b.Length, SqliteTransient);
                    }
                }
                var rows = new List<Dictionary<string, object>>();
                while (true)
                {
                    rc = sqlite3_step(stmt);
                    if (rc == 101) break;               // DONE
                    if (rc != 100) throw new ExportException("SQL step error: " + Err());
                    var row = new Dictionary<string, object>();
                    int n = sqlite3_column_count(stmt);
                    for (int i = 0; i < n; i++)
                    {
                        string name = Marshal.PtrToStringAnsi(sqlite3_column_name(stmt, i));
                        int type = sqlite3_column_type(stmt, i);
                        if (type == 5) row[name] = null;
                        else if (type == 1) row[name] = sqlite3_column_int64(stmt, i);
                        else
                        {
                            var p = sqlite3_column_text(stmt, i);
                            int len = sqlite3_column_bytes(stmt, i);
                            if (p == IntPtr.Zero || len <= 0) row[name] = "";
                            else
                            {
                                var buf = new byte[len];
                                Marshal.Copy(p, buf, 0, len);
                                row[name] = Encoding.UTF8.GetString(buf);
                            }
                        }
                    }
                    rows.Add(row);
                }
                return rows;
            }
            finally { sqlite3_finalize(stmt); }
        }

        public void Dispose()
        {
            if (_db != IntPtr.Zero) { sqlite3_close(_db); _db = IntPtr.Zero; }
        }
    }

    // ------------------------------------------------------------ models
    public class Chat
    {
        public long Id; public string Name; public string Kind;
        public long MessageCount; public long LastTs;
    }

    public class Message
    {
        public long EventId; public string Token; public long TsMs;
        public int Direction; public int TypeCode; public string Sender;
        public string SenderNumber; public string Text; public string PayloadPath;
        public string MediaFile = "";
        public List<string> Reactions = new List<string>();
        public string Quote = ""; public bool Forwarded; public bool Edited;
    }

    public class Profile
    {
        public string DbPath; public string Phone; public string ConfigPath;
    }

    public class OpenedHistory : IDisposable
    {
        public History History; public string Scheme; public string Schema;
        public int WalFrames; public Profile Profile; public string TempDir;
        public void Dispose()
        {
            if (History != null) History.Dispose();
            try { if (TempDir != null) Directory.Delete(TempDir, true); } catch { }
        }
    }

    // ------------------------------------------------------------ engine
    public static class Engine
    {
        public const string Version = "1.3.7";
        private static readonly byte[] Magic = Encoding.ASCII.GetBytes("SQLite format 3\0");
        public static readonly TimeZoneInfo Yangon = TimeZoneInfo.CreateCustomTimeZone(
            "Asia/Yangon", TimeSpan.FromMinutes(390), "Asia/Yangon", "Asia/Yangon");

        public static DateTime YangonTime(long tsMs)
        {
            var utc = DateTimeOffset.FromUnixTimeMilliseconds(tsMs).UtcDateTime;
            return TimeZoneInfo.ConvertTimeFromUtc(utc, Yangon);
        }

        // ---- key derivation
        public static string MachineIdKey(string machineId, string timestamp)
        {
            byte[] mid = Encoding.ASCII.GetBytes(machineId.Trim());
            byte[] ts = Encoding.ASCII.GetBytes(timestamp);
            byte[] salt = Encoding.ASCII.GetBytes("0987654321");
            var a = new byte[40 + ts.Length];
            Array.Copy(mid, 0, a, 0, Math.Min(30, mid.Length));
            Array.Copy(salt, 0, a, 30, 10);
            Array.Copy(ts, 0, a, 40, ts.Length);
            var b = new byte[10 + ts.Length + 30];
            Array.Copy(salt, 0, b, 0, 10);
            Array.Copy(ts, 0, b, 10, ts.Length);
            int tailLen = Math.Min(30, mid.Length);
            Array.Copy(mid, mid.Length - tailLen, b, 10 + ts.Length, tailLen);
            using (var sha1 = SHA1.Create())
            {
                byte[] shaA = sha1.ComputeHash(a);
                byte[] shaB = sha1.ComputeHash(b);
                var joined = new byte[20];
                Array.Copy(shaA, shaA.Length - 15, joined, 0, 15);
                Array.Copy(shaB, 0, joined, 15, 5);
                string joinedHex = Hex(joined);
                using (var sha256 = SHA256.Create())
                    return Hex(sha256.ComputeHash(Encoding.ASCII.GetBytes(joinedHex)));
            }
        }

        public static string UsernameKey(string user)
        {
            char[] rev = user.ToCharArray(); Array.Reverse(rev);
            return Hex(Encoding.UTF8.GetBytes("aes128:" + new string(rev)));
        }

        public static byte[] SecretToAesKey(string hexkey)
        {
            byte[] secret;
            try { secret = Unhex(hexkey.Trim()); } catch { return null; }
            int size = 16;
            if (StartsWith(secret, "aes256:")) { secret = secret.Skip(7).ToArray(); size = 32; }
            else if (StartsWith(secret, "aes128:")) { secret = secret.Skip(7).ToArray(); }
            if (secret.Length == 0) return null;
            var key = new byte[size];
            for (int i = 0; i < size; i++) key[i] = secret[i % secret.Length];
            return key;
        }

        private static bool StartsWith(byte[] data, string prefix)
        {
            var p = Encoding.ASCII.GetBytes(prefix);
            return data.Length >= p.Length && data.Take(p.Length).SequenceEqual(p);
        }

        public static string Hex(byte[] bytes)
        {
            var sb = new StringBuilder(bytes.Length * 2);
            foreach (byte b in bytes) sb.Append(b.ToString("x2"));
            return sb.ToString();
        }

        private static byte[] Unhex(string s)
        {
            if (s.Length % 2 != 0) throw new FormatException("odd hex");
            var outBytes = new byte[s.Length / 2];
            for (int i = 0; i < outBytes.Length; i++)
                outBytes[i] = Convert.ToByte(s.Substring(i * 2, 2), 16);
            return outBytes;
        }

        // ---- AES-OFB page decryption
        private sealed class AesOfb : IDisposable
        {
            private readonly Aes _aes;
            private readonly ICryptoTransform _enc;
            public AesOfb(byte[] key)
            {
                _aes = Aes.Create();
                _aes.Mode = CipherMode.ECB;
                _aes.Padding = PaddingMode.None;
                _aes.Key = key;
                _enc = _aes.CreateEncryptor();
            }
            public byte[] Apply(byte[] iv, byte[] data, int offset, int length)
            {
                var outBytes = new byte[length];
                byte[] prev = (byte[])iv.Clone();
                var block = new byte[16];
                for (int off = 0; off < length; off += 16)
                {
                    _enc.TransformBlock(prev, 0, 16, block, 0);
                    prev = (byte[])block.Clone();
                    int take = Math.Min(16, length - off);
                    for (int i = 0; i < take; i++)
                        outBytes[off + i] = (byte)(data[offset + off + i] ^ block[i]);
                }
                return outBytes;
            }
            public void Dispose() { _enc.Dispose(); _aes.Dispose(); }
        }

        private class Layout { public int PageSize; public int Reserve; public int Usable { get { return PageSize - Reserve; } } }

        private static Layout ReadLayout(byte[] head)
        {
            if (head.Length < 21) throw new ExportException("file too short to be an SQLite database");
            int raw = (head[16] << 8) | head[17];
            int pageSize = raw == 1 ? 65536 : raw;
            if (pageSize < 512 || pageSize > 65536 || (pageSize & (pageSize - 1)) != 0)
                throw new ExportException("not an SQLite database (page size field " + raw + ")");
            int reserve = head[20];
            if (pageSize - reserve < 480)
                throw new ExportException("not an SQLite database (reserve " + reserve + ")");
            return new Layout { PageSize = pageSize, Reserve = reserve };
        }

        private static byte[] DecryptPage(AesOfb cipher, int pgno, byte[] page, Layout layout)
        {
            if (page.All(b => b == 0)) return page;
            var nonce = new byte[12];
            int take = Math.Min(layout.Reserve, 12);
            Array.Copy(page, layout.Usable, nonce, 0, take);
            var iv = new byte[16];
            Array.Copy(BitConverter.GetBytes(pgno), iv, 4);
            Array.Copy(nonce, 0, iv, 4, 12);
            var plain = (byte[])page.Clone();
            var dec = cipher.Apply(iv, page, 0, layout.Usable);
            Array.Copy(dec, plain, layout.Usable);
            if (pgno == 1) Array.Copy(page, 16, plain, 16, 8);
            return plain;
        }

        private static void WalChecksum(byte[] data, int offset, int length,
                                        ref uint s1, ref uint s2, bool bigEndian)
        {
            for (int i = offset; i < offset + length; i += 8)
            {
                uint x, y;
                if (bigEndian)
                {
                    x = (uint)(data[i] << 24 | data[i + 1] << 16 | data[i + 2] << 8 | data[i + 3]);
                    y = (uint)(data[i + 4] << 24 | data[i + 5] << 16 | data[i + 6] << 8 | data[i + 7]);
                }
                else
                {
                    x = BitConverter.ToUInt32(data, i);
                    y = BitConverter.ToUInt32(data, i + 4);
                }
                s1 = s1 + x + s2;
                s2 = s2 + y + s1;
            }
        }

        private class WalFrame { public int Pgno; public byte[] Page; public int DbSize; }

        private static List<WalFrame> WalCommittedFrames(byte[] wal, int pageSize)
        {
            var committed = new List<WalFrame>();
            if (wal.Length < 32) return committed;
            uint magic = (uint)(wal[0] << 24 | wal[1] << 16 | wal[2] << 8 | wal[3]);
            if (magic != 0x377F0682 && magic != 0x377F0683) return committed;
            int walPageSize = (wal[8] << 24) | (wal[9] << 16) | (wal[10] << 8) | wal[11];
            if (walPageSize != pageSize) return committed;
            bool bigEndian = (magic & 1) == 1;
            uint s1 = 0, s2 = 0;
            WalChecksum(wal, 0, 24, ref s1, ref s2, bigEndian);
            uint hs1 = (uint)(wal[24] << 24 | wal[25] << 16 | wal[26] << 8 | wal[27]);
            uint hs2 = (uint)(wal[28] << 24 | wal[29] << 16 | wal[30] << 8 | wal[31]);
            if (s1 != hs1 || s2 != hs2) return committed;
            var frames = new List<WalFrame>();
            int frameSize = 24 + pageSize;
            for (int off = 32; off + frameSize <= wal.Length; off += frameSize)
            {
                int pgno = (wal[off] << 24) | (wal[off + 1] << 16) | (wal[off + 2] << 8) | wal[off + 3];
                int dbSize = (wal[off + 4] << 24) | (wal[off + 5] << 16) | (wal[off + 6] << 8) | wal[off + 7];
                bool saltOk = true;
                for (int i = 0; i < 8; i++) if (wal[off + 8 + i] != wal[16 + i]) saltOk = false;
                if (!saltOk || pgno == 0) break;
                WalChecksum(wal, off, 8, ref s1, ref s2, bigEndian);
                WalChecksum(wal, off + 24, pageSize, ref s1, ref s2, bigEndian);
                uint fs1 = (uint)(wal[off + 16] << 24 | wal[off + 17] << 16 | wal[off + 18] << 8 | wal[off + 19]);
                uint fs2 = (uint)(wal[off + 20] << 24 | wal[off + 21] << 16 | wal[off + 22] << 8 | wal[off + 23]);
                if (s1 != fs1 || s2 != fs2) break;
                var page = new byte[pageSize];
                Array.Copy(wal, off + 24, page, 0, pageSize);
                frames.Add(new WalFrame { Pgno = pgno, Page = page, DbSize = dbSize });
                if (dbSize != 0) committed = new List<WalFrame>(frames);
            }
            return committed;
        }

        // ---- profile / identity (read-only)
        public static List<Profile> FindProfiles()
        {
            var profiles = new List<Profile>();
            var bases = new List<string>();
            string appdata = Environment.GetEnvironmentVariable("APPDATA");
            if (!string.IsNullOrEmpty(appdata)) bases.Add(Path.Combine(appdata, "ViberPC"));
            string home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            bases.Add(Path.Combine(home, ".ViberPC"));
            foreach (string baseDir in bases)
            {
                if (!Directory.Exists(baseDir)) continue;
                string config = Path.Combine(baseDir, "config.db");
                foreach (string child in Directory.GetDirectories(baseDir).OrderBy(x => x))
                {
                    string db = Path.Combine(child, "viber.db");
                    if (File.Exists(db))
                        profiles.Add(new Profile
                        {
                            DbPath = db,
                            Phone = Path.GetFileName(child),
                            ConfigPath = File.Exists(config) ? config : null
                        });
                }
            }
            return profiles;
        }

        private static string WindowsMachineGuid()
        {
            try
            {
                using (var key = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Cryptography"))
                    return key == null ? null : Convert.ToString(key.GetValue("MachineGuid"));
            }
            catch { return null; }
        }

        private static string WindowsUserSid()
        {
            try
            {
                using (var id = WindowsIdentity.GetCurrent())
                    return id.User == null ? null : id.User.Value;
            }
            catch { return null; }
        }

        private static string AccountTimestamp(string configCopy, string phone)
        {
            if (configCopy == null || !File.Exists(configCopy)) return null;
            try
            {
                using (var db = new SqliteDb(configCopy))
                {
                    var cols = db.Query("PRAGMA table_info(Accounts)")
                                 .Select(r => Convert.ToString(r["name"])).ToList();
                    if (!cols.Contains("TimeStamp")) return null;
                    string phoneCol = cols.FirstOrDefault(c =>
                        new[] { "phonenumber", "phone", "number", "accountid", "id" }
                            .Contains(c.ToLowerInvariant()));
                    var rows = db.Query("SELECT TimeStamp" +
                        (phoneCol != null ? ", " + phoneCol + " AS PhoneVal" : "") +
                        " FROM Accounts");
                    string digits = Regex.Replace(phone ?? "", @"\D", "");
                    foreach (var row in rows)
                    {
                        if (digits.Length > 0 && row.ContainsKey("PhoneVal") &&
                            Regex.Replace(Convert.ToString(row["PhoneVal"]) ?? "", @"\D", "")
                                 .Contains(digits))
                            return Convert.ToString(row["TimeStamp"]);
                    }
                    return rows.Count > 0 ? Convert.ToString(rows[0]["TimeStamp"]) : null;
                }
            }
            catch { return null; }
        }

        public static OpenedHistory Open(string dbPath = null, string machineId = null,
                                         string user = null)
        {
            Profile profile;
            if (dbPath != null)
            {
                string dir = Path.GetDirectoryName(Path.GetFullPath(dbPath));
                string config = Path.Combine(Path.GetDirectoryName(dir) ?? dir, "config.db");
                profile = new Profile
                {
                    DbPath = dbPath,
                    Phone = Path.GetFileName(dir),
                    ConfigPath = File.Exists(config) ? config : null
                };
            }
            else
            {
                var profiles = FindProfiles();
                if (profiles.Count == 0)
                    throw new ExportException(
                        "No Viber Desktop profile found. Sign in to Viber Desktop on this PC first.");
                if (profiles.Count > 1)
                    throw new ExportException("Several Viber profiles found: " +
                        string.Join(", ", profiles.Select(p => p.Phone)));
                profile = profiles[0];
            }
            if (!File.Exists(profile.DbPath))
                throw new ExportException("viber.db not found: " + profile.DbPath);

            string tempDir = Path.Combine(Path.GetTempPath(),
                "viber-export-tool-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(tempDir);
            try
            {
                string dbCopy = Path.Combine(tempDir, "viber.db");
                File.Copy(profile.DbPath, dbCopy);
                string walSrc = profile.DbPath + "-wal";
                string walCopy = null;
                if (File.Exists(walSrc))
                {
                    walCopy = Path.Combine(tempDir, "viber.db-wal");
                    File.Copy(walSrc, walCopy);
                }
                string configCopy = null;
                if (profile.ConfigPath != null)
                {
                    configCopy = Path.Combine(tempDir, "config.db");
                    File.Copy(profile.ConfigPath, configCopy);
                }

                string mid = machineId ?? WindowsMachineGuid();
                string timestamp = AccountTimestamp(configCopy, profile.Phone);
                var candidates = new List<KeyValuePair<string, string>>();
                var seen = new HashSet<string>();
                Action<string, string> add = (scheme, hexkey) =>
                {
                    if (!string.IsNullOrEmpty(hexkey) && seen.Add(hexkey))
                        candidates.Add(new KeyValuePair<string, string>(scheme, hexkey));
                };
                if (!string.IsNullOrEmpty(mid) && !string.IsNullOrEmpty(timestamp)
                    && timestamp != "0")
                {
                    string stripped = Regex.Replace(mid.Trim(), @"[{} \- /]", "");
                    add("machine-id", MachineIdKey(stripped.ToLowerInvariant(), timestamp));
                    add("machine-id", MachineIdKey(stripped, timestamp));
                    add("machine-id", MachineIdKey(mid.Trim(), timestamp));
                }
                if (!string.IsNullOrEmpty(user)) add("username/sid", UsernameKey(user));
                string sid = WindowsUserSid();
                if (!string.IsNullOrEmpty(sid)) add("username/sid", UsernameKey(sid));
                string login = Environment.UserName;
                if (!string.IsNullOrEmpty(login)) add("username/sid", UsernameKey(login));

                byte[] data = File.ReadAllBytes(dbCopy);
                if (data.Length < 512) throw new ExportException("viber.db copy is too small");
                var layout = ReadLayout(data.Take(64).ToArray());
                if (data.Length % layout.PageSize != 0)
                    throw new ExportException(
                        "viber.db size is not a whole number of pages; close Viber Desktop and try again.");
                var page1 = data.Take(layout.PageSize).ToArray();

                AesOfb cipher = null;
                string scheme = null;
                if (page1.Take(16).SequenceEqual(Magic)) scheme = "plain";
                else
                {
                    foreach (var cand in candidates)
                    {
                        byte[] key = SecretToAesKey(cand.Value);
                        if (key == null) continue;
                        var trial = new AesOfb(key);
                        if (DecryptPage(trial, 1, page1, layout).Take(16).SequenceEqual(Magic))
                        {
                            cipher = trial; scheme = cand.Key; break;
                        }
                        trial.Dispose();
                    }
                    if (cipher == null)
                        throw new ExportException(
                            "No key opened viber.db (schemes tried: " +
                            string.Join(", ", candidates.Select(c => c.Key).Distinct()) +
                            "). Run on the PC where Viber Desktop is signed in and close Viber first.");
                }

                int lockPage = (int)(0x40000000L / layout.PageSize) + 1;
                var pages = new List<byte[]>();
                for (int i = 0; i < data.Length; i += layout.PageSize)
                {
                    int pgno = i / layout.PageSize + 1;
                    var page = new byte[layout.PageSize];
                    Array.Copy(data, i, page, 0, layout.PageSize);
                    if (cipher != null && pgno != lockPage)
                        page = DecryptPage(cipher, pgno, page, layout);
                    pages.Add(page);
                }
                int applied = 0;
                if (walCopy != null && new FileInfo(walCopy).Length > 0)
                {
                    var frames = WalCommittedFrames(File.ReadAllBytes(walCopy), layout.PageSize);
                    int finalSize = 0;
                    foreach (var frame in frames)
                    {
                        byte[] page = frame.Page;
                        if (cipher != null && frame.Pgno != lockPage)
                            page = DecryptPage(cipher, frame.Pgno, page, layout);
                        while (pages.Count < frame.Pgno) pages.Add(new byte[layout.PageSize]);
                        pages[frame.Pgno - 1] = page;
                        applied++;
                        if (frame.DbSize != 0) finalSize = frame.DbSize;
                    }
                    if (finalSize > 0) pages = pages.Take(finalSize).ToList();
                }
                if (cipher != null) cipher.Dispose();

                string decryptedPath = Path.Combine(tempDir, "decrypted.db");
                using (var fs = File.Create(decryptedPath))
                    foreach (var page in pages) fs.Write(page, 0, page.Length);

                var history = new History(decryptedPath, profile.Phone);
                return new OpenedHistory
                {
                    History = history, Scheme = scheme, Schema = history.Schema,
                    WalFrames = applied, Profile = profile, TempDir = tempDir
                };
            }
            catch
            {
                try { Directory.Delete(tempDir, true); } catch { }
                throw;
            }
        }

        // ---- export
        public static string SafeFilename(string name, long chatId)
        {
            string cleaned = Regex.Replace(name ?? "", @"[\\/:*?""<>|\x00-\x1f]", "_").Trim(' ', '.');
            cleaned = Regex.Replace(cleaned, @"\s+", " ");
            if (cleaned.Length > 80) cleaned = cleaned.Substring(0, 80);
            cleaned = cleaned.Trim(' ', '.');
            if (cleaned.Length == 0) cleaned = "chat";
            string upper = cleaned.Split('.')[0].ToUpperInvariant();
            if (upper == "CON" || upper == "PRN" || upper == "AUX" ||
                upper == "NUL" || Regex.IsMatch(upper, "^(COM|LPT)[1-9]$"))
                cleaned += "_";
            return cleaned + " [" + chatId + "]";
        }

        public static string JsonEscape(string s)
        {
            if (s == null) return "";
            var sb = new StringBuilder();
            foreach (char c in s)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 0x20) sb.Append("\\u" + ((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
            return sb.ToString();
        }

        private static string CsvField(string s)
        {
            s = s ?? "";
            string trimmed = s.TrimStart();
            if (trimmed.Length > 0 && "=+-@".IndexOf(trimmed[0]) >= 0)
                s = "'" + s;   // formula-injection guard (A1)
            return s.IndexOfAny(new[] { ',', '"', '\n', '\r' }) >= 0
                ? "\"" + s.Replace("\"", "\"\"") + "\"" : s;
        }

        public static readonly Dictionary<int, string> TypeNames = new Dictionary<int, string>
        {
            {0,"placeholder"},{1,"text"},{2,"photo"},{3,"video"},{4,"sticker"},
            {5,"location"},{6,"voice"},{7,"voice"},{8,"formatted"},{9,"link"},
            {10,"contact"},{11,"file"},{15,"pin"},{65,"service"},{66,"service"},
            {67,"service"},{69,"service"},{72,"deleted"},{77,"service"},{80,"call"}
        };

        public static Dictionary<string, object> ExportChats(
            OpenedHistory opened, List<Chat> chats, string outDir,
            List<string> formats, long? sinceMs, long? untilMs,
            Action<Chat, int, int, int> progress, bool copyMedia = false,
            bool incremental = false, bool overwrite = false,
            string search = null, bool mediaOnly = false)
        {
            string manifestPath = Path.Combine(outDir, "manifest.json");
            var prevLast = new Dictionary<long, long>();
            var prevEntries = new Dictionary<long, string>();
            if (incremental && File.Exists(manifestPath))
            {
                try
                {
                    string old = File.ReadAllText(manifestPath);
                    foreach (Match em in Regex.Matches(old,
                        "\\{\"chat_id\":\\s*([0-9]+)[^}]*\\}"))
                    {
                        long cid = long.Parse(em.Groups[1].Value);
                        var lm = Regex.Match(em.Value,
                            "\"last_event_id\":\\s*([0-9]+)");
                        prevLast[cid] = lm.Success ? long.Parse(lm.Groups[1].Value) : 0;
                        prevEntries[cid] = em.Value;
                    }
                }
                catch { prevLast.Clear(); prevEntries.Clear(); }
            }
            if (!overwrite && !incremental && Directory.Exists(outDir) &&
                Directory.GetFiles(outDir).Any(f =>
                    Path.GetFileName(f) == "manifest.json" ||
                    new[] { ".txt", ".jsonl", ".csv", ".html" }.Contains(
                        Path.GetExtension(f).ToLowerInvariant())))
                throw new ExportException(
                    outDir + " already contains export file(s). " +
                    "Pick another folder, or confirm overwrite / incremental.");
            Directory.CreateDirectory(outDir);
            var manifestChats = new List<string>();
            long total = 0;
            int index = 0;
            foreach (var chat in chats)
            {
                index++;
                var messages = opened.History.Messages(chat.Id, sinceMs, untilMs,
                    search, mediaOnly);
                long prevId;
                if (incremental && prevLast.TryGetValue(chat.Id, out prevId))
                    messages = messages.Where(m => m.EventId > prevId).ToList();
                if (messages.Count > 0)
                {
                    string baseName = SafeFilename(chat.Name, chat.Id);
                    int mediaCopied = 0;
                    if (copyMedia)
                    {
                        foreach (var m in messages)
                        {
                            string src = ResolveMedia(m.PayloadPath, opened.Profile);
                            if (src == null) continue;
                            string mediaDir = Path.Combine(outDir, "media", baseName);
                            Directory.CreateDirectory(mediaDir);
                            string destName = m.EventId + "_" +
                                Regex.Replace(Path.GetFileName(src),
                                    @"[\\/:*?""<>|\x00-\x1f]", "_");
                            string dest = Path.Combine(mediaDir, destName);
                            if (!File.Exists(dest)) File.Copy(src, dest);
                            m.MediaFile = "media/" + baseName + "/" + destName;
                            mediaCopied++;
                        }
                    }
                    var files = new List<string>();
                    foreach (string fmt in formats)
                    {
                        string path = Path.Combine(outDir, baseName + "." + fmt);
                        if (fmt == "txt") WriteTxt(path, chat, messages);
                        else if (fmt == "jsonl") WriteJsonl(path, chat, messages);
                        else if (fmt == "csv") WriteCsv(path, chat, messages);
                        else if (fmt == "html") WriteHtml(path, chat, messages);
                        files.Add(baseName + "." + fmt);
                    }
                    manifestChats.Add(
                        "{\"chat_id\": " + chat.Id +
                        ", \"name\": \"" + JsonEscape(chat.Name) + "\"" +
                        ", \"kind\": \"" + chat.Kind + "\"" +
                        ", \"messages\": " + messages.Count +
                        ", \"media_copied\": " + mediaCopied +
                        ", \"last_event_id\": " +
                            messages.Max(m => m.EventId) +
                        ", \"files\": [" + string.Join(", ",
                            files.Select(f => "\"" + JsonEscape(f) + "\"")) + "]}");
                    total += messages.Count;
                }
                else if (incremental && prevEntries.ContainsKey(chat.Id))
                    manifestChats.Add(prevEntries[chat.Id]);
                if (progress != null) progress(chat, messages.Count, index, chats.Count);
            }
            if (incremental)
            {
                var selectedIds = new HashSet<long>(chats.Select(c => c.Id));
                foreach (var kv in prevEntries)
                    if (!selectedIds.Contains(kv.Key))
                        manifestChats.Add(kv.Value);
            }
            string sourceHash;
            using (var sha = SHA256.Create())
            using (var fs = File.OpenRead(opened.Profile.DbPath))
                sourceHash = Hex(sha.ComputeHash(fs));
            string manifest =
                "{\n  \"tool\": \"viber-export-tool\", \"version\": \"" + Version + "\",\n" +
                "  \"exported_at_yangon\": \"" +
                    TimeZoneInfo.ConvertTimeFromUtc(DateTime.UtcNow, Yangon)
                        .ToString("yyyy-MM-ddTHH:mm:ss") + "+06:30\",\n" +
                "  \"profile_phone\": \"" + JsonEscape(opened.Profile.Phone) + "\",\n" +
                "  \"schema\": \"" + opened.Schema + "\",\n" +
                "  \"key_scheme\": \"" + opened.Scheme + "\",\n" +
                "  \"wal_frames_applied\": " + opened.WalFrames + ",\n" +
                "  \"source_viber_db_sha256\": \"" + sourceHash + "\",\n" +
                "  \"total_messages\": " + total + ",\n" +
                "  \"chats\": [" + string.Join(", ", manifestChats) + "]\n}\n";
            File.WriteAllText(Path.Combine(outDir, "manifest.json"), manifest,
                              new UTF8Encoding(false));
            return new Dictionary<string, object>
            {
                { "total_messages", total },
                { "chats_exported", manifestChats.Count }
            };
        }

        private static string ResolveMedia(string payloadPath, Profile profile)
        {
            if (string.IsNullOrEmpty(payloadPath)) return null;
            var candidates = new List<string> { payloadPath };
            if (profile != null && !string.IsNullOrEmpty(profile.DbPath))
            {
                string baseDir = Path.GetDirectoryName(profile.DbPath);
                candidates.Add(Path.Combine(baseDir, payloadPath));
                string parent = Path.GetDirectoryName(baseDir);
                if (parent != null) candidates.Add(Path.Combine(parent, payloadPath));
                candidates.Add(Path.Combine(baseDir, Path.GetFileName(payloadPath)));
            }
            foreach (string cand in candidates)
            {
                try { if (File.Exists(cand)) return cand; } catch { }
            }
            return null;
        }

        private static string Markers(Message m)
        {
            var parts = new List<string>();
            if (m.Forwarded) parts.Add("[Forwarded]");
            if (!string.IsNullOrEmpty(m.Quote))
                parts.Add("[Reply to: " + m.Quote + "]");
            if (m.Edited) parts.Add("[Edited]");
            if (m.Reactions.Count > 0)
                parts.Add("[Reactions: " + string.Join(", ", m.Reactions) + "]");
            return string.Join(" ", parts);
        }

        private static string MarkedText(Message m)
        {
            string markers = Markers(m);
            return markers.Length > 0 ? (markers + " " + m.Text).Trim() : m.Text;
        }

        private static void WriteTxt(string path, Chat chat, List<Message> messages)
        {
            var sb = new StringBuilder();
            sb.AppendLine("Viber chat: " + chat.Name);
            sb.AppendLine("Type: " + chat.Kind + "   ChatID: " + chat.Id);
            sb.AppendLine("Messages: " + messages.Count);
            sb.AppendLine("Exported: " +
                TimeZoneInfo.ConvertTimeFromUtc(DateTime.UtcNow, Yangon)
                    .ToString("yyyy-MM-dd HH:mm") + " Asia/Yangon");
            sb.AppendLine();
            foreach (var m in messages)
            {
                string[] lines = MarkedText(m).Replace("\r\n", "\n").Split('\n');
                sb.AppendLine("[" + YangonTime(m.TsMs).ToString("yyyy-MM-dd HH:mm:ss") +
                              "] " + m.Sender + ": " + lines[0]);
                for (int i = 1; i < lines.Length; i++) sb.AppendLine("    " + lines[i]);
            }
            File.WriteAllText(path, sb.ToString(), new UTF8Encoding(false));
        }

        private static void WriteJsonl(string path, Chat chat, List<Message> messages)
        {
            var sb = new StringBuilder();
            foreach (var m in messages)
            {
                string type;
                if (!TypeNames.TryGetValue(m.TypeCode, out type)) type = "type" + m.TypeCode;
                sb.Append("{\"chat_id\": ").Append(chat.Id)
                  .Append(", \"chat_name\": \"").Append(JsonEscape(chat.Name)).Append("\"")
                  .Append(", \"chat_kind\": \"").Append(chat.Kind).Append("\"")
                  .Append(", \"event_id\": ").Append(m.EventId)
                  .Append(", \"token\": \"").Append(JsonEscape(m.Token)).Append("\"")
                  .Append(", \"time_yangon\": \"")
                  .Append(YangonTime(m.TsMs).ToString("yyyy-MM-ddTHH:mm:ss")).Append("+06:30\"")
                  .Append(", \"ts_ms\": ").Append(m.TsMs)
                  .Append(", \"direction\": \"").Append(m.Direction == 1 ? "out" : "in").Append("\"")
                  .Append(", \"sender\": \"").Append(JsonEscape(m.Sender)).Append("\"")
                  .Append(", \"sender_number\": \"").Append(JsonEscape(m.SenderNumber)).Append("\"")
                  .Append(", \"type\": \"").Append(type).Append("\"")
                  .Append(", \"type_code\": ").Append(m.TypeCode)
                  .Append(", \"text\": \"").Append(JsonEscape(m.Text)).Append("\"")
                  .Append(", \"payload_path\": \"").Append(JsonEscape(m.PayloadPath)).Append("\"")
                  .Append(", \"media_file\": \"").Append(JsonEscape(m.MediaFile)).Append("\"")
                  .Append(", \"reactions\": [")
                  .Append(string.Join(", ", m.Reactions.Select(
                      r => "{\"reaction\": \"" + JsonEscape(r) + "\"}")))
                  .Append("], \"quote\": \"").Append(JsonEscape(m.Quote)).Append("\"")
                  .Append(", \"forwarded\": ").Append(m.Forwarded ? "true" : "false")
                  .Append(", \"edited\": ").Append(m.Edited ? "true" : "false")
                  .Append("}")
                  .AppendLine();
            }
            File.WriteAllText(path, sb.ToString(), new UTF8Encoding(false));
        }

        private static void WriteCsv(string path, Chat chat, List<Message> messages)
        {
            var sb = new StringBuilder();
            sb.AppendLine("time_yangon,sender,sender_number,direction,type,text,reactions,media_file");
            foreach (var m in messages)
            {
                string type;
                if (!TypeNames.TryGetValue(m.TypeCode, out type)) type = "type" + m.TypeCode;
                sb.AppendLine(string.Join(",", new[]
                {
                    YangonTime(m.TsMs).ToString("yyyy-MM-dd HH:mm:ss"),
                    CsvField(m.Sender), CsvField(m.SenderNumber),
                    m.Direction == 1 ? "out" : "in", type, CsvField(MarkedText(m)),
                    CsvField(string.Join(", ", m.Reactions)), CsvField(m.MediaFile)
                }));
            }
            File.WriteAllText(path, sb.ToString(), new UTF8Encoding(true));
        }

        private static string HtmlEscape(string s)
        {
            return (s ?? "").Replace("&", "&amp;").Replace("<", "&lt;")
                .Replace(">", "&gt;").Replace("\"", "&quot;");
        }

        private static string MediaHtml(string mediaFile)
        {
            if (string.IsNullOrEmpty(mediaFile)) return "";
            string rel = string.Join("/", mediaFile.Split('/')
                .Select(seg => Uri.EscapeDataString(seg)));
            string low = mediaFile.ToLowerInvariant();
            if (low.EndsWith(".jpg") || low.EndsWith(".jpeg") ||
                low.EndsWith(".png") || low.EndsWith(".gif") ||
                low.EndsWith(".webp"))
                return "<br><img src=\"" + rel + "\">";
            if (low.EndsWith(".mp4") || low.EndsWith(".mov") ||
                low.EndsWith(".webm"))
                return "<br><video controls src=\"" + rel + "\"></video>";
            if (low.EndsWith(".mp3") || low.EndsWith(".ogg") ||
                low.EndsWith(".m4a") || low.EndsWith(".wav"))
                return "<br><audio controls src=\"" + rel + "\"></audio>";
            return "<br><a href=\"" + rel + "\">" + HtmlEscape(mediaFile) + "</a>";
        }

        private static void WriteHtml(string path, Chat chat,
                                      List<Message> messages)
        {
            var sb = new StringBuilder();
            sb.AppendLine("<!DOCTYPE html>");
            sb.AppendLine("<html><head><meta charset=\"utf-8\">" +
                "<meta name=\"viewport\" content=\"width=device-width, " +
                "initial-scale=1\"><title>" + HtmlEscape(chat.Name) +
                "</title><style>body{font-family:system-ui,sans-serif;" +
                "max-width:760px;margin:0 auto;padding:16px;line-height:1.5}" +
                ".m{margin:0 0 10px}.t{color:#888;font-size:.8em}" +
                ".s{font-weight:600}.out{text-align:right}</style>" +
                "</head><body>");
            sb.AppendLine("<h2>" + HtmlEscape(chat.Name) + "</h2>");
            foreach (var m in messages)
            {
                sb.AppendLine("<div class=\"m" +
                    (m.Direction == 1 ? " out" : "") +
                    "\"><span class=\"t\">" +
                    YangonTime(m.TsMs).ToString("yyyy-MM-dd HH:mm:ss") +
                    "</span> <span class=\"s\">" + HtmlEscape(m.Sender) +
                    "</span><br>" +
                    (string.IsNullOrEmpty(m.Quote) ? ""
                        : "<div class=\"q\">" + HtmlEscape(m.Quote) + "</div>") +
                    HtmlEscape(MarkedText(m)
                        .Replace("[Reply to: " + m.Quote + "]", "").Trim())
                        .Replace("\n", "<br>") +
                    MediaHtml(m.MediaFile) + "</div>");
            }
            sb.AppendLine("</body></html>");
            File.WriteAllText(path, sb.ToString(), new UTF8Encoding(false));
        }
    }

    // ------------------------------------------------------------ history
    public sealed class History : IDisposable
    {
        private readonly SqliteDb _db;
        private readonly string _ownerPhone;
        private readonly Dictionary<long, string[]> _contacts =
            new Dictionary<long, string[]>();   // id -> [name, number]
        private readonly Dictionary<string, string> _midNames =
            new Dictionary<string, string>();
        public string Schema { get; private set; }
        private readonly Dictionary<string, List<string>> _reactions =
            new Dictionary<string, List<string>>();
        public string OwnerName { get; private set; }

        public History(string dbPath, string ownerPhone)
        {
            _db = new SqliteDb(dbPath);
            _ownerPhone = Regex.Replace(ownerPhone ?? "", @"\D", "");
            var tables = _db.Query(
                "SELECT name FROM sqlite_master WHERE type='table'")
                .Select(r => Convert.ToString(r["name"])).ToList();
            if (!tables.Contains("Events") || !tables.Contains("ChatInfo"))
                throw new ExportException(
                    "Decrypted database has no Events/ChatInfo tables; unsupported Viber schema.");
            var eventCols = _db.Query("PRAGMA table_info(Events)")
                .Select(r => Convert.ToString(r["name"])).ToList();
            Schema = eventCols.Contains("MessageType") ? "83+" : "69";
            LoadReactions(tables);
            OwnerName = "Me";
            foreach (var row in _db.Query(
                "SELECT ContactID, Name, ClientName, Number, MID FROM Contact"))
            {
                long id = Convert.ToInt64(row["ContactID"]);
                string name = CleanName(Str(row, "Name"));
                if (name.Length == 0) name = CleanName(Str(row, "ClientName"));
                string number = Str(row, "Number");
                _contacts[id] = new[] { name, number };
                string mid = Str(row, "MID");
                if (mid.Length > 0)
                    _midNames[mid] = name.Length > 0 ? name : number;
                if (_ownerPhone.Length > 0 &&
                    Regex.Replace(number, @"\D", "") == _ownerPhone && name.Length > 0)
                    OwnerName = name;
            }
        }

        private void LoadReactions(List<string> tables)
        {
            // Schema 83+ Reactions table; column names vary (B6).
            if (!tables.Contains("Reactions")) return;
            try
            {
                var cols = _db.Query("PRAGMA table_info(Reactions)")
                    .Select(r => Convert.ToString(r["name"])).ToList();
                Func<string[], string> pick = names => cols.FirstOrDefault(
                    c => names.Contains(c.ToLowerInvariant()));
                string refCol = pick(new[] { "eventid", "messageid",
                    "eventtoken", "token", "msgtoken" });
                string valCol = pick(new[] { "reaction", "emoji", "type",
                    "value", "reactiontype" });
                string whoCol = pick(new[] { "contactid", "mid",
                    "memberid", "senderid" });
                if (refCol == null || valCol == null) return;
                string sel = refCol + " AS RefVal, " + valCol + " AS ReactVal" +
                    (whoCol != null ? ", " + whoCol + " AS WhoVal" : "");
                foreach (var row in _db.Query("SELECT " + sel + " FROM Reactions"))
                {
                    string key = Convert.ToString(row["RefVal"]);
                    string entry = Convert.ToString(row["ReactVal"]);
                    if (whoCol != null && row["WhoVal"] != null)
                        entry += "\u0001" + Convert.ToString(row["WhoVal"]);
                    List<string> list;
                    if (!_reactions.TryGetValue(key, out list))
                        _reactions[key] = list = new List<string>();
                    if (!list.Contains(entry)) list.Add(entry);
                }
            }
            catch { }
        }

        private static bool Truthy(string v)
        {
            if (string.IsNullOrEmpty(v)) return false;
            v = v.Trim().Trim('"').ToLowerInvariant();
            return v == "true" || v == "1" || v == "yes";
        }

        private static void ParseMarkers(Message msg, string info)
        {
            // Reply/quote, forwarded, edited from Info JSON (B8).
            if (string.IsNullOrEmpty(info)) return;
            var q = Regex.Match(info,
                "\"(quote|quoted|reply|replyto|quotedmessage|originalmessage)\"\\s*:\\s*(\\{[^}]*\\}|\"((?:\\\\.|[^\"\\\\])*)\")",
                RegexOptions.IgnoreCase);
            if (q.Success)
            {
                if (q.Groups[2].Value.StartsWith("{"))
                {
                    string t = InfoValue(q.Groups[2].Value, "text");
                    if (t.Length == 0) t = InfoValue(q.Groups[2].Value, "body");
                    if (t.Length == 0) t = InfoValue(q.Groups[2].Value, "Text");
                    if (t.Length == 0) t = InfoValue(q.Groups[2].Value, "Body");
                    msg.Quote = t;
                }
                else msg.Quote = Regex.Replace(q.Groups[3].Value, @"\\(.)", "$1");
            }
            var f = Regex.Match(info,
                "\"(forwarded|isforwarded|forward)\"\\s*:\\s*(\"[^\"]*\"|true|false|[0-9]+)",
                RegexOptions.IgnoreCase);
            if (f.Success) msg.Forwarded = Truthy(f.Groups[2].Value);
            var e = Regex.Match(info,
                "\"(edited|isedited|edit|modified)\"\\s*:\\s*(\"[^\"]*\"|true|false|[0-9]+)",
                RegexOptions.IgnoreCase);
            if (e.Success) msg.Edited = Truthy(e.Groups[2].Value);
        }

        private static string Str(Dictionary<string, object> row, string key)
        {
            object v;
            return row.TryGetValue(key, out v) && v != null ? Convert.ToString(v) : "";
        }

        private static long Long(Dictionary<string, object> row, string key)
        {
            object v;
            return row.TryGetValue(key, out v) && v != null ? Convert.ToInt64(v) : 0;
        }

        private static string CleanName(string name)
        {
            return (name ?? "").Replace("\u2068", "").Replace("\u2069", "").Trim();
        }

        private string[] ContactLabel(long id)
        {
            string[] c;
            if (_contacts.TryGetValue(id, out c))
                return new[] { c[0].Length > 0 ? c[0] : (c[1].Length > 0 ? c[1] : "Unknown"), c[1] };
            return new[] { "Unknown", "" };
        }

        public List<Chat> Chats()
        {
            var members = new Dictionary<long, List<long>>();
            try
            {
                foreach (var row in _db.Query("SELECT ChatID, ContactID FROM ChatRelation"))
                {
                    long chatId = Long(row, "ChatID");
                    if (!members.ContainsKey(chatId)) members[chatId] = new List<long>();
                    members[chatId].Add(Long(row, "ContactID"));
                }
            }
            catch { }
            var chats = new List<Chat>();
            foreach (var row in _db.Query(
                "SELECT c.ChatID, c.Name, c.Flags, c.PGType, COUNT(e.EventID) AS n, " +
                "MAX(e.TimeStamp) AS last_ts FROM ChatInfo c " +
                "LEFT JOIN Events e ON e.ChatID = c.ChatID " +
                "GROUP BY c.ChatID ORDER BY last_ts DESC"))
            {
                long id = Long(row, "ChatID");
                string name = CleanName(Str(row, "Name"));
                string kind = Long(row, "PGType") == 3 ? "community"
                    : (Long(row, "Flags") & 0x4) != 0 ? "group" : "direct";
                if (name.Length == 0)
                {
                    List<long> ids;
                    var others = new List<string>();
                    if (members.TryGetValue(id, out ids))
                        foreach (long mid in ids)
                        {
                            string[] c;
                            string number = _contacts.TryGetValue(mid, out c) ? c[1] : "";
                            if (Regex.Replace(number, @"\D", "") != _ownerPhone)
                                others.Add(ContactLabel(mid)[0]);
                        }
                    name = others.Count > 0 ? string.Join(", ", others) : "Chat " + id;
                }
                chats.Add(new Chat
                {
                    Id = id, Name = name, Kind = kind,
                    MessageCount = Long(row, "n"), LastTs = Long(row, "last_ts")
                });
            }
            return chats;
        }

        public List<Message> Messages(long chatId, long? sinceMs, long? untilMs,
                                      string search = null, bool mediaOnly = false)
        {
            string sql = Schema == "83+"
                ? "SELECT e.EventID, e.Token, e.TimeStamp, e.Direction, e.ContactID, " +
                  "e.MessageType AS Type, e.Body, e.Info, e.PayloadPath, e.Duration, " +
                  "NULL AS Subject, NULL AS StickerID, NULL AS EventType " +
                  "FROM Events e WHERE e.ChatID = ?"
                : "SELECT e.EventID, e.Token, e.TimeStamp, e.Direction, e.ContactID, " +
                  "m.Type, m.Body, m.Info, m.PayloadPath, m.Duration, m.Subject, " +
                  "m.StickerID, e.Type AS EventType FROM Events e " +
                  "LEFT JOIN Messages m ON m.EventID = e.EventID WHERE e.ChatID = ?";
            var args = new List<object> { chatId };
            if (sinceMs.HasValue) { sql += " AND e.TimeStamp >= ?"; args.Add(sinceMs.Value); }
            if (untilMs.HasValue) { sql += " AND e.TimeStamp < ?"; args.Add(untilMs.Value); }
            if (!string.IsNullOrEmpty(search))
            {
                string col = Schema == "69" ? "m.Body" : "e.Body";
                sql += " AND " + col + " LIKE ? ESCAPE '\\'";
                string esc = search.Replace("\\", "\\\\")
                    .Replace("%", "\\%").Replace("_", "\\_");
                args.Add("%" + esc + "%");
            }
            sql += " ORDER BY e.TimeStamp, e.EventID";
            var outMessages = new List<Message>();
            foreach (var row in _db.Query(sql, args.ToArray()))
            {
                long eventType = row["EventType"] == null ? -1 : Long(row, "EventType");
                int typeCode = row["Type"] == null
                    ? (Str(row, "Body").Length > 0 ? 1 : 0)
                    : (int)Long(row, "Type");
                if (eventType == 1) typeCode = 80;
                else if (eventType == 3) typeCode = -3;
                int direction = (int)Long(row, "Direction");
                string[] label = ContactLabel(Long(row, "ContactID"));
                var msg = new Message
                {
                    EventId = Long(row, "EventID"),
                    Token = Str(row, "Token"),
                    TsMs = Long(row, "TimeStamp"),
                    Direction = direction,
                    TypeCode = typeCode,
                    Sender = direction == 1 ? OwnerName : label[0],
                    SenderNumber = label[1],
                    PayloadPath = Str(row, "PayloadPath")
                };
                if (mediaOnly && !(typeCode == 2 || typeCode == 3 ||
                    typeCode == 6 || typeCode == 7 || typeCode == 11))
                    continue;
                msg.Text = Render(msg, row);
                ParseMarkers(msg, Str(row, "Info"));
                foreach (string key in new[] { msg.EventId.ToString(), msg.Token })
                {
                    List<string> found;
                    if (_reactions.TryGetValue(key, out found))
                        foreach (string entry in found)
                        {
                            string reaction = entry.Split('\u0001')[0];
                            if (!msg.Reactions.Contains(reaction))
                                msg.Reactions.Add(reaction);
                        }
                }
                outMessages.Add(msg);
            }
            return outMessages;
        }

        private static string InfoValue(string info, string key)
        {
            if (string.IsNullOrEmpty(info)) return "";
            var m = Regex.Match(info, "\"" + Regex.Escape(key) +
                "\"\\s*:\\s*\"((?:\\\\.|[^\"\\\\])*)\"");
            if (!m.Success) return "";
            return Regex.Replace(m.Groups[1].Value, @"\\(.)", "$1");
        }

        private static string PinText(string info)
        {
            // Only the text inside the "pin" object, not the first
            // "text" field anywhere in Info (A5 parity with Python).
            if (string.IsNullOrEmpty(info)) return "";
            var m = Regex.Match(info, "\"pin\"\\s*:\\s*\\{");
            if (!m.Success) return "";
            return InfoValue(info.Substring(m.Index), "text");
        }

        private string MemberNames(string body)
        {
            var names = new List<string>();
            foreach (string mid in Regex.Split((body ?? "").Trim(), @"[,\s]+"))
            {
                if (mid.Length == 0) continue;
                string name;
                names.Add(_midNames.TryGetValue(mid, out name) ? name : mid);
            }
            return names.Count > 0 ? string.Join(", ", names) : "a member";
        }

        private string Render(Message msg, Dictionary<string, object> row)
        {
            int code = msg.TypeCode;
            string body = Str(row, "Body").Trim();
            string info = Str(row, "Info");
            string filename = InfoValue(info, "FileName");
            if (filename.Length == 0) filename = InfoValue(info, "fileName");
            if (filename.Length == 0 && msg.PayloadPath.Length > 0)
                filename = Path.GetFileName(msg.PayloadPath);
            switch (code)
            {
                case 1: case 8:
                    return body.Length > 0 ? body : Str(row, "Subject");
                case 9:
                    var parts = new[] { body, InfoValue(info, "Title"), InfoValue(info, "URL") }
                        .Where(p => p.Length > 0).ToArray();
                    return parts.Length > 0 ? string.Join("\n", parts) : "[Link]";
                case 2: case 3: case 11:
                    string label = code == 2 ? "Photo" : code == 3 ? "Video" : "File";
                    string text = "[" + label +
                        (filename.Length > 0 ? ": " + filename : "") + "]";
                    return text + (body.Length > 0 && body != filename ? " " + body : "");
                case 4:
                    string sticker = Str(row, "StickerID");
                    return "[Sticker" + ((sticker.Length > 0 ? sticker : body).Length > 0
                        ? " " + (sticker.Length > 0 ? sticker : body) : "") + "]";
                case 6: case 7:
                    long secs = (long)Math.Round(Long(row, "Duration") / 1000.0);
                    return "[Voice message" + (secs > 0 ? " " + secs + "s" : "") + "]";
                case 5:
                    string lat = InfoValue(info, "Latitude");
                    string lon = InfoValue(info, "Longitude");
                    return lat.Length > 0 ? "[Location " + lat + "," + lon + "]" : "[Location]";
                case 10:
                    return ("[Contact: " + InfoValue(info, "Name") + " " +
                            InfoValue(info, "PhoneNumber") + "]").Trim();
                case 15:
                    string pinText = PinText(info);
                    return "[Pinned: " +
                        (pinText.Length > 0 ? pinText : body) + "]";
                case 66: case 67:
                    return "[Service: added " + MemberNames(body) + "]";
                case 69:
                    return "[Service: removed " + MemberNames(body) + "]";
                case 77:
                    return "[Service: left the group]";
                case 65: return "[Service message]";
                case 72: return "[Deleted message]";
                case 80:
                    long dur = Long(row, "Duration");
                    return "[Call" + (dur > 0 ? " " + dur + "s" : "") + "]";
                case -3: return "[Reaction]";
                case 0: return "[Placeholder]";
                default: return body.Length > 0 ? body : "[Type " + code + "]";
            }
        }

        public void Dispose() { _db.Dispose(); }
    }
}
