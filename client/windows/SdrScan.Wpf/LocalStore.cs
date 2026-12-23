// SPDX-License-Identifier: GPL-3.0-or-later
using System.Globalization;
using System.IO;
using System.Text.Json;

namespace SdrScan.Wpf;

public sealed class LocalStore
{
    private readonly object _lock = new();
    private readonly string _indexPath;
    private readonly string _defaultDirectory;
    private List<LocalRecording> _items = new();

    /// <summary>Where new recordings are written. Can be changed at runtime.</summary>
    public string DirectoryPath { get; private set; }

    public string DefaultDirectory => _defaultDirectory;

    public LocalStore(string? directory = null)
    {
        var appData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var appDir = Path.Combine(appData, "SdrScan");
        Directory.CreateDirectory(appDir);

        _defaultDirectory = Path.Combine(appDir, "recordings");
        DirectoryPath = string.IsNullOrWhiteSpace(directory) ? _defaultDirectory : directory;

        Directory.CreateDirectory(DirectoryPath);

        // the index is kept outside the recordings folder, so changing the
        // save location does not hide already recorded files
        _indexPath = Path.Combine(appDir, "index.json");
        var legacyIndex = Path.Combine(_defaultDirectory, "index.json");
        if (!File.Exists(_indexPath) && File.Exists(legacyIndex))
        {
            try { File.Move(legacyIndex, _indexPath); } catch { /* keep going */ }
        }

        Load();
    }

    public void ChangeDirectory(string directory)
    {
        DirectoryPath = directory;
        Directory.CreateDirectory(directory);
    }

    public LocalRecording? Find(string id)
    {
        lock (_lock)
        {
            return _items.FirstOrDefault(item => item.Id == id);
        }
    }

    public bool Has(string id)
    {
        var item = Find(id);
        return item != null && File.Exists(item.Path);
    }

    /// <summary>2026-12-13\2026-12-13_14-35-22_VHF-call.wav - dated folder.</summary>
    public string NewPath(DateTime startedAt, long freq, string? name)
    {
        var local = startedAt.ToLocalTime();
        var dayDirectory = Path.Combine(DirectoryPath, local.ToString("yyyy-MM-dd"));
        Directory.CreateDirectory(dayDirectory);

        var baseName = Names.FileLabel(startedAt, freq, name);
        var path = Path.Combine(dayDirectory, baseName + ".wav");

        var counter = 1;
        while (File.Exists(path))
        {
            path = Path.Combine(dayDirectory, $"{baseName}_{counter}.wav");
            counter++;
        }

        return path;
    }

    public void ClearAll()
    {
        List<LocalRecording> items;
        lock (_lock)
        {
            items = _items.ToList();
            _items.Clear();
            SaveLocked();
        }

        foreach (var item in items)
        {
            if (string.IsNullOrWhiteSpace(item.Path)) continue;
            try { File.Delete(item.Path); } catch { /* in use */ }
        }

        try
        {
            foreach (var folder in Directory.GetDirectories(DirectoryPath))
            {
                if (!Directory.EnumerateFileSystemEntries(folder).Any())
                    Directory.Delete(folder);
            }
        }
        catch { /* ignore */ }
    }

    public List<LocalRecording> All()
    {
        lock (_lock)
        {
            var missing = _items
                .Where(item => string.IsNullOrWhiteSpace(item.Path) || !File.Exists(item.Path))
                .ToList();
            if (missing.Count > 0)
            {
                foreach (var item in missing) _items.Remove(item);
                SaveLocked();
            }

            // Different sources store StartedAt with different offsets (local
            // recordings carry +02:00, server-synced ones often end in Z).
            // Compare the actual instants, not raw DateTime ticks, otherwise
            // a 21:39 local entry sorts above a 21:46 UTC entry.
            return _items
                .OrderByDescending(item => item.StartedAt.ToUniversalTime())
                .ThenByDescending(item => item.Id, StringComparer.Ordinal)
                .ToList();
        }
    }

    /// <summary>Sync the list with the files on disk: drop deleted, add new ones.</summary>
    public void Reconcile()
    {
        lock (_lock)
        {
            var changed = false;

            var missing = _items
                .Where(item => string.IsNullOrWhiteSpace(item.Path) || !File.Exists(item.Path))
                .ToList();
            if (missing.Count > 0)
            {
                foreach (var item in missing) _items.Remove(item);
                changed = true;
            }

            if (Directory.Exists(DirectoryPath))
            {
                var known = new HashSet<string>(
                    _items.Where(i => !string.IsNullOrWhiteSpace(i.Path))
                          .Select(i => Path.GetFullPath(i.Path)),
                    StringComparer.OrdinalIgnoreCase);

                foreach (var file in Directory.EnumerateFiles(DirectoryPath, "*.wav", SearchOption.AllDirectories))
                {
                    var full = Path.GetFullPath(file);
                    if (known.Contains(full)) continue;

                    var rec = FromFile(full);
                    if (rec != null)
                    {
                        _items.Add(rec);
                        known.Add(full);
                        changed = true;
                    }
                }
            }

            if (changed) SaveLocked();
        }
    }

    private static LocalRecording? FromFile(string path)
    {
        try
        {
            var size = new FileInfo(path).Length;
            if (size <= 44) return null;

            var name = Path.GetFileNameWithoutExtension(path);
            var started = File.GetLastWriteTime(path);

            long freq = 0;
            string? label = null;

            if (name.Length >= 19 &&
                DateTime.TryParseExact(name[..19], "yyyy-MM-dd_HH-mm-ss",
                    CultureInfo.InvariantCulture, DateTimeStyles.AssumeLocal, out var parsed))
            {
                started = parsed;
                var rest = name.Length > 20 ? name[20..] : "";

                if (rest.EndsWith("MHz", StringComparison.OrdinalIgnoreCase))
                {
                    var body = rest[..^3];
                    var sep = body.LastIndexOf('_');
                    var freqText = sep >= 0 ? body[(sep + 1)..] : body;
                    freqText = freqText.Replace(',', '.').Trim();
                    if (double.TryParse(freqText, NumberStyles.Float,
                            CultureInfo.InvariantCulture, out var mhz) && mhz > 0)
                    {
                        freq = (long)Math.Round(mhz * 1e6);
                        if (sep > 0) label = body[..sep].Replace('_', ' ');
                    }
                }
            }

            // A recording with no recoverable frequency is a legacy/orphan
            // fragment (e.g. an old mirror copy of a server recording); do
            // not show it as a bogus "0 MHz" entry.
            if (freq <= 0) return null;

            return new LocalRecording
            {
                Id = Path.GetFileNameWithoutExtension(path),
                Freq = freq,
                Mode = "nfm",
                Name = label,
                StartedAt = started,
                DurationMs = (int)((size - 44) / 32),
                Path = path,
                Source = "local",
            };
        }
        catch
        {
            return null;
        }
    }

    public void Add(LocalRecording recording)
    {
        lock (_lock)
        {
            _items.RemoveAll(item => item.Id == recording.Id);
            _items.Add(recording);
            SaveLocked();
        }
    }

    public void Delete(string id)
    {
        string? path;
        lock (_lock)
        {
            path = _items.FirstOrDefault(item => item.Id == id)?.Path;
            _items.RemoveAll(item => item.Id == id);
            SaveLocked();
        }

        if (!string.IsNullOrEmpty(path))
        {
            try { File.Delete(path); } catch { /* in use */ }
        }
    }

    private void Load()
    {
        try
        {
            if (File.Exists(_indexPath))
            {
                _items = JsonSerializer.Deserialize<List<LocalRecording>>(
                    File.ReadAllText(_indexPath), Json.Options) ?? new List<LocalRecording>();
                var removed = _items.RemoveAll(item => item.Freq <= 0);
                if (removed > 0) SaveLocked();
            }
        }
        catch
        {
            _items = new List<LocalRecording>();
        }
    }

    private void SaveLocked()
    {
        try
        {
            var options = new JsonSerializerOptions(Json.Options) { WriteIndented = true };
            File.WriteAllText(_indexPath, JsonSerializer.Serialize(_items, options));
        }
        catch { /* disk full / locked */ }
    }
}
