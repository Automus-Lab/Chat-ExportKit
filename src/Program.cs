// Viber Export Tool - simple portable mini app (single exe, no install).
// Double-click ViberExportTool.exe, tick chats, click Export.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace ViberExportTool
{
    internal static class Program
    {
        [STAThread]
        private static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }
    }

    internal sealed class MainForm : Form
    {
        private readonly Label _status = new Label();
        private readonly TextBox _search = new TextBox();
        private readonly ComboBox _kindFilter = new ComboBox();
        private readonly ListView _list = new ListView();
        private readonly CheckBox _fmtTxt = new CheckBox { Text = "TXT", Checked = true };
        private readonly CheckBox _fmtJsonl = new CheckBox { Text = "JSONL", Checked = true };
        private readonly CheckBox _fmtCsv = new CheckBox { Text = "CSV" };
        private readonly CheckBox _fmtHtml = new CheckBox { Text = "HTML" };
        private readonly CheckBox _copyMedia = new CheckBox { Text = "Copy media (photos/files)", Checked = true };
        private readonly CheckBox _incremental = new CheckBox { Text = "Incremental" };
        private readonly CheckBox _mediaOnly = new CheckBox { Text = "Media only" };
        private readonly TextBox _keyword = new TextBox();
        private readonly ComboBox _preset = new ComboBox();
        private readonly TextBox _since = new TextBox();
        private readonly TextBox _until = new TextBox();
        private readonly TextBox _outDir = new TextBox();
        private readonly Button _exportBtn = new Button { Text = "Export selected chats" };
        private readonly ProgressBar _progress = new ProgressBar();
        private readonly TextBox _log = new TextBox();
        private OpenedHistory _opened;
        private List<Chat> _chats = new List<Chat>();
        private readonly HashSet<long> _checked = new HashSet<long>();
        private bool _busy;

        public MainForm()
        {
            Text = "Chat Export Kit - Viber Export Tool v" + Engine.Version;
            Width = 900; Height = 640;
            MinimumSize = new Size(740, 540);
            Font = new Font("Segoe UI", 9.5f);
            StartPosition = FormStartPosition.CenterScreen;

            var title = new Label
            {
                Text = "Chat Export Kit",
                Font = new Font("Segoe UI", 16f, FontStyle.Bold),
                AutoSize = true, Location = new Point(10, 8)
            };
            _status.Text = "Loading chats...";
            _status.AutoSize = true;
            _status.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            Controls.Add(title);
            Controls.Add(_status);

            var reload = new Button { Text = "Reload chats", Location = new Point(10, 48), Width = 110 };
            reload.Click += (s, e) => LoadChats();
            var all = new Button { Text = "Select all", Location = new Point(126, 48), Width = 90 };
            all.Click += (s, e) => SetAll(true);
            var none = new Button { Text = "Select none", Location = new Point(222, 48), Width = 95 };
            none.Click += (s, e) => SetAll(false);
            var searchLabel = new Label { Text = "Search:", Location = new Point(335, 52), AutoSize = true };
            _search.Location = new Point(390, 48); _search.Width = 240;
            _search.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            _search.TextChanged += (s, e) => RefreshRows();
            _kindFilter.Location = new Point(640, 48); _kindFilter.Width = 130;
            _kindFilter.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            _kindFilter.DropDownStyle = ComboBoxStyle.DropDownList;
            _kindFilter.Items.AddRange(new object[]
                { "All chats", "Personal", "Group", "Community" });
            _kindFilter.SelectedIndex = 0;
            _kindFilter.SelectedIndexChanged += (s, e) => RefreshRows();
            Controls.AddRange(new Control[]
                { reload, all, none, searchLabel, _search, _kindFilter });

            _list.Location = new Point(10, 84);
            _list.Anchor = AnchorStyles.Top | AnchorStyles.Bottom |
                           AnchorStyles.Left | AnchorStyles.Right;
            _list.View = View.Details;
            _list.CheckBoxes = true;
            _list.FullRowSelect = true;
            _list.Columns.Add("Chat", 400);
            _list.Columns.Add("Kind", 100);
            _list.Columns.Add("Messages", 90, HorizontalAlignment.Right);
            _list.Columns.Add("Last activity", 140);
            _list.ItemChecked += (s, e) =>
            {
                long id = (long)e.Item.Tag;
                if (e.Item.Checked) _checked.Add(id); else _checked.Remove(id);
                UpdateStatus();
            };
            Controls.Add(_list);

            var opts = new GroupBox { Text = "Export options", Height = 76 };
            opts.Anchor = AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right;
            _fmtTxt.Location = new Point(10, 22); _fmtTxt.Width = 55;
            _fmtJsonl.Location = new Point(68, 22); _fmtJsonl.Width = 65;
            _fmtCsv.Location = new Point(136, 22); _fmtCsv.Width = 55;
            _fmtHtml.Location = new Point(194, 22); _fmtHtml.Width = 65;
            var sinceLabel = new Label { Text = "Since:", Location = new Point(272, 25), AutoSize = true };
            _since.Location = new Point(312, 22); _since.Width = 92;
            var untilLabel = new Label { Text = "Until:", Location = new Point(412, 25), AutoSize = true };
            _until.Location = new Point(448, 22); _until.Width = 92;
            var presetLabel = new Label { Text = "Preset:", Location = new Point(552, 25), AutoSize = true };
            _preset.Location = new Point(598, 22); _preset.Width = 125;
            _preset.DropDownStyle = ComboBoxStyle.DropDownList;
            _preset.Items.AddRange(new object[]
                { "All time", "Last 30 days", "Last 90 days", "This year" });
            _preset.SelectedIndex = 0;
            _preset.SelectedIndexChanged += (s, e) => ApplyPreset();
            var keywordLabel = new Label { Text = "Keyword:", Location = new Point(10, 51), AutoSize = true };
            _keyword.Location = new Point(72, 48); _keyword.Width = 187;
            _copyMedia.Location = new Point(272, 48); _copyMedia.Width = 185;
            _incremental.Location = new Point(462, 48); _incremental.Width = 105;
            _mediaOnly.Location = new Point(572, 48); _mediaOnly.Width = 151;
            opts.Controls.AddRange(new Control[]
                { _fmtTxt, _fmtJsonl, _fmtCsv, _fmtHtml, sinceLabel, _since,
                  untilLabel, _until, presetLabel, _preset, keywordLabel,
                  _keyword, _copyMedia, _incremental, _mediaOnly });
            Controls.Add(opts);

            var outLabel = new Label { Text = "Output folder:", AutoSize = true };
            outLabel.Anchor = AnchorStyles.Bottom | AnchorStyles.Left;
            _outDir.Text = Path.Combine(Directory.GetCurrentDirectory(),
                "Viber_Export_" + DateTime.Now.ToString("yyyyMMdd_HHmm"));
            _outDir.Anchor = AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right;
            var browse = new Button { Text = "Browse...", Width = 90 };
            browse.Anchor = AnchorStyles.Bottom | AnchorStyles.Right;
            browse.Click += (s, e) =>
            {
                using (var dlg = new FolderBrowserDialog())
                {
                    dlg.SelectedPath = _outDir.Text;
                    if (dlg.ShowDialog() == DialogResult.OK) _outDir.Text = dlg.SelectedPath;
                }
            };
            Controls.AddRange(new Control[] { outLabel, _outDir, browse });

            _exportBtn.Width = 180; _exportBtn.Height = 32;
            _exportBtn.Anchor = AnchorStyles.Bottom | AnchorStyles.Left;
            _exportBtn.Click += (s, e) => ExportSelected();
            var openOut = new Button { Text = "Open output folder", Width = 150, Height = 32 };
            openOut.Anchor = AnchorStyles.Bottom | AnchorStyles.Left;
            openOut.Click += (s, e) =>
            {
                Directory.CreateDirectory(_outDir.Text);
                System.Diagnostics.Process.Start(_outDir.Text);
            };
            _progress.Width = 260; _progress.Height = 22;
            _progress.Anchor = AnchorStyles.Bottom | AnchorStyles.Right;
            Controls.AddRange(new Control[] { _exportBtn, openOut, _progress });

            _log.Multiline = true; _log.ReadOnly = true;
            _log.ScrollBars = ScrollBars.Vertical;
            _log.Font = new Font("Consolas", 9f);
            _log.Anchor = AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right;
            Controls.Add(_log);

            Layout += (s, e) => LayoutControls(opts, outLabel, browse, openOut);
            Load += (s, e) =>
            {
                LayoutControls(opts, outLabel, browse, openOut);
                Log("Close Viber Desktop before exporting for a consistent copy.");
                Log("Local only: no network, original profile untouched, " +
                    "decrypted copy deleted after export.");
                LoadChats();
            };
            FormClosing += (s, e) => { if (_opened != null) _opened.Dispose(); };
        }

        private void LayoutControls(GroupBox opts, Label outLabel, Button browse, Button openOut)
        {
            int w = ClientSize.Width, h = ClientSize.Height;
            _status.Location = new Point(w - _status.Width - 12, 16);
            _list.Width = w - 20;
            _list.Height = h - 84 - 262;
            opts.Location = new Point(10, h - 259);
            opts.Width = w - 20;
            outLabel.Location = new Point(10, h - 168);
            _outDir.Location = new Point(105, h - 172);
            _outDir.Width = w - 105 - 105;
            browse.Location = new Point(w - 100, h - 174);
            _exportBtn.Location = new Point(10, h - 140);
            openOut.Location = new Point(198, h - 140);
            _progress.Location = new Point(w - 272, h - 135);
            _log.Location = new Point(10, h - 100);
            _log.Width = w - 20;
            _log.Height = 92;
        }

        private void Log(string text)
        {
            if (InvokeRequired) { BeginInvoke(new Action<string>(Log), text); return; }
            _log.AppendText(text + Environment.NewLine);
        }

        private void UpdateStatus()
        {
            _status.Text = _checked.Count + " of " + _chats.Count + " chats selected";
            _status.Location = new Point(ClientSize.Width - _status.Width - 12, 16);
        }

        private List<Chat> VisibleChats()
        {
            string needle = _search.Text.Trim().ToLowerInvariant();
            string kind = _kindFilter.SelectedIndex == 1 ? "direct"
                : _kindFilter.SelectedIndex == 2 ? "group"
                : _kindFilter.SelectedIndex == 3 ? "community" : null;
            return _chats.Where(c =>
                (kind == null || c.Kind == kind) &&
                (needle.Length == 0 ||
                 c.Name.ToLowerInvariant().Contains(needle))).ToList();
        }

        private void RefreshRows()
        {
            _list.BeginUpdate();
            _list.Items.Clear();
            foreach (var chat in VisibleChats())
            {
                var item = new ListViewItem(chat.Name)
                {
                    Tag = chat.Id,
                    Checked = _checked.Contains(chat.Id)
                };
                item.SubItems.Add(chat.Kind);
                item.SubItems.Add(chat.MessageCount.ToString());
                item.SubItems.Add(chat.LastTs > 0
                    ? Engine.ExportTime(chat.LastTs).ToString("yyyy-MM-dd HH:mm") : "-");
                _list.Items.Add(item);
            }
            _list.EndUpdate();
            UpdateStatus();
        }

        private void SetAll(bool on)
        {
            foreach (var chat in VisibleChats())
            {
                if (on) _checked.Add(chat.Id); else _checked.Remove(chat.Id);
            }
            RefreshRows();
        }

        private void SetBusy(bool busy)
        {
            _busy = busy;
            _exportBtn.Enabled = !busy;
        }

        private async void LoadChats()
        {
            if (_busy) return;
            SetBusy(true);
            _status.Text = "Loading chats...";
            try
            {
                var opened = await Task.Run(() =>
                {
                    if (_opened != null) _opened.Dispose();
                    return Engine.Open();
                });
                _opened = opened;
                _chats = await Task.Run(() => _opened.History.Chats());
                _checked.Clear();
                RefreshRows();
                Log("Profile " + _opened.Profile.Phone + " | schema " + _opened.Schema +
                    " | key: " + _opened.Scheme + " | " + _chats.Count + " chats, " +
                    _chats.Sum(c => c.MessageCount) + " messages");
            }
            catch (Exception ex)
            {
                Log("ERROR: " + ex.Message);
                _status.Text = "Error - see log";
                MessageBox.Show(ex.Message, "Viber Export Tool",
                                MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            finally { SetBusy(false); }
        }

        private void ApplyPreset()
        {
            var now = TimeZoneInfo.ConvertTimeFromUtc(DateTime.UtcNow,
                Engine.ExportTz);
            DateTime? since = _preset.SelectedIndex == 1 ? now.AddDays(-30)
                : _preset.SelectedIndex == 2 ? now.AddDays(-90)
                : _preset.SelectedIndex == 3
                    ? new DateTime(now.Year, 1, 1) : (DateTime?)null;
            _since.Text = since.HasValue
                ? since.Value.ToString("yyyy-MM-dd") : "";
        }

        private static long? ParseDate(string text, bool end)
        {
            if (string.IsNullOrWhiteSpace(text)) return null;
            var dt = DateTime.ParseExact(text.Trim(), "yyyy-MM-dd",
                                         CultureInfo.InvariantCulture);
            if (end) dt = dt.AddDays(1);
            var local = new DateTimeOffset(dt, Engine.ExportTz.GetUtcOffset(dt));
            return local.ToUnixTimeMilliseconds();
        }

        private async void ExportSelected()
        {
            if (_busy) return;
            if (_opened == null)
            {
                MessageBox.Show("Chats are not loaded yet.", "Viber Export Tool");
                return;
            }
            var selected = _chats.Where(c => _checked.Contains(c.Id)).ToList();
            if (selected.Count == 0)
            {
                MessageBox.Show("Tick at least one chat.", "Viber Export Tool");
                return;
            }
            var formats = new List<string>();
            if (_fmtTxt.Checked) formats.Add("txt");
            if (_fmtJsonl.Checked) formats.Add("jsonl");
            if (_fmtCsv.Checked) formats.Add("csv");
            if (_fmtHtml.Checked) formats.Add("html");
            if (formats.Count == 0)
            {
                MessageBox.Show("Pick at least one format.", "Viber Export Tool");
                return;
            }
            long? since, until;
            try
            {
                since = ParseDate(_since.Text, false);
                until = ParseDate(_until.Text, true);
            }
            catch
            {
                MessageBox.Show("Dates must be YYYY-MM-DD, e.g. 2026-12-01.",
                                "Viber Export Tool");
                return;
            }
            string outDir = _outDir.Text.Trim();
            bool overwrite = false;
            if (!_incremental.Checked && Directory.Exists(outDir) &&
                File.Exists(Path.Combine(outDir, "manifest.json")))
            {
                var answer = MessageBox.Show(
                    outDir + " already contains an export. Overwrite it?",
                    "Viber Export Tool", MessageBoxButtons.YesNo,
                    MessageBoxIcon.Warning);
                if (answer != DialogResult.Yes) return;
                overwrite = true;
            }
            SetBusy(true);
            Log("Exporting " + selected.Count + " chat(s) to " + outDir + " ...");
            try
            {
                var result = await Task.Run(() => Engine.ExportChats(
                    _opened, selected, outDir, formats, since, until,
                    (chat, count, index, total) =>
                    {
                        BeginInvoke(new Action(() =>
                        {
                            _progress.Maximum = Math.Max(total, 1);
                            _progress.Value = index;
                        }));
                        Log("  " + chat.Name + ": " + count + " messages");
                    }, _copyMedia.Checked || _mediaOnly.Checked,
                    _incremental.Checked, overwrite,
                    _keyword.Text.Trim().Length > 0 ? _keyword.Text.Trim() : null,
                    _mediaOnly.Checked));
                string done = "Exported " + result["total_messages"] +
                              " messages from " + result["chats_exported"] +
                              " chat(s) to:\n" + Path.GetFullPath(outDir);
                Log(done.Replace("\n", " "));
                MessageBox.Show(done, "Viber Export Tool",
                                MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            catch (Exception ex)
            {
                Log("ERROR: " + ex.Message);
                MessageBox.Show(ex.Message, "Viber Export Tool",
                                MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            finally { SetBusy(false); }
        }
    }
}
