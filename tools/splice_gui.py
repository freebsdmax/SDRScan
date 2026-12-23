# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path

path = Path(r"D:\sdrscan\server\windows-gui\SdrScan.ServerGui\MainWindow.xaml.cs")
lines = path.read_text(encoding="utf-8").splitlines()

start = next(i for i, line in enumerate(lines) if "private async Task RefreshClientsAsync" in line)
end = next(i for i, line in enumerate(lines) if "private void StartServer()" in line)

new_method = '''    private void RefreshState()
    {
        if (_process is not { HasExited: false })
        {
            ClientsText.Text = "сервер зупинено";
            ScanStateText.Text = "сервер зупинено";
            ProfileText.Text = "";
            return;
        }

        try
        {
            if (!File.Exists(AppPaths.StatePath))
            {
                ClientsText.Text = "очікування…";
                ScanStateText.Text = "очікування…";
                ProfileText.Text = "";
                return;
            }

            using var doc = JsonDocument.Parse(File.ReadAllText(AppPaths.StatePath));
            var root = doc.RootElement;

            var state = root.TryGetProperty("state", out var s) ? s.GetString() : "?";
            var freq = root.TryGetProperty("freq", out var f) ? f.GetInt64() : 0;
            var snr = root.TryGetProperty("snr", out var n) ? n.GetDouble() : 0;
            ScanStateText.Text = freq > 0
                ? $"Стан: {state}   {freq / 1e6:0.0000} MHz   SNR {snr:0.0} dB"
                : $"Стан: {state}";

            var clients = root.TryGetProperty("clients", out var c) && c.ValueKind == JsonValueKind.Array
                ? c
                : default;
            var addresses = new List<string>();
            if (clients.ValueKind == JsonValueKind.Array)
            {
                foreach (var item in clients.EnumerateArray())
                {
                    if (item.TryGetProperty("address", out var a) && a.ValueKind == JsonValueKind.String)
                        addresses.Add(a.GetString() ?? "");
                }
            }
            ClientsText.Text = addresses.Count == 0
                ? "нікого"
                : string.Join(Environment.NewLine, addresses);

            var profile = root.TryGetProperty("profile_data", out var p) ? p : default;
            var name = profile.TryGetProperty("name", out var pn) ? pn.GetString() : "profile";
            var entries = profile.TryGetProperty("entries", out var pe) ? pe : default;
            var count = entries.ValueKind == JsonValueKind.Array ? entries.GetArrayLength() : 0;

            var lines = new List<string> { $"Профіль: {name}   точок: {count}", "" };
            if (entries.ValueKind == JsonValueKind.Array)
            {
                foreach (var entry in entries.EnumerateArray())
                {
                    var enabled = entry.TryGetProperty("enabled", out var en) && en.GetBoolean() ? "✓" : "✗";
                    var kind = entry.TryGetProperty("kind", out var k) ? k.GetString() : "freq";
                    var mode = entry.TryGetProperty("mode", out var m) ? m.GetString()?.ToUpperInvariant() : "NFM";
                    var label = entry.TryGetProperty("name", out var ln) && ln.ValueKind == JsonValueKind.String
                        ? ln.GetString()
                        : "";

                    string range;
                    if (kind == "range")
                    {
                        var start = entry.TryGetProperty("start", out var st) ? st.GetInt64() : 0;
                        var end = entry.TryGetProperty("end", out var ed) ? ed.GetInt64() : 0;
                        var step = entry.TryGetProperty("step", out var sp) ? sp.GetInt64() : 0;
                        range = $"{start / 1e6:0.0000}–{end / 1e6:0.0000} MHz, крок {step / 1000.0:0.0} кГц";
                    }
                    else
                    {
                        var freqEntry = entry.TryGetProperty("freq", out var fe) ? fe.GetInt64() : 0;
                        range = $"{freqEntry / 1e6:0.0000} MHz";
                    }

                    lines.Add($"{enabled}  {range}  {mode}  {label}");
                }
            }

            ProfileText.Text = string.Join(Environment.NewLine, lines);
        }
        catch
        {
            ClientsText.Text = "—";
            ScanStateText.Text = "—";
        }
    }'''

out = lines[:start] + new_method.splitlines() + [""] + lines[end:]
path.write_text("\n".join(out) + "\n", encoding="utf-8")
print(f"replaced lines {start + 1}..{end} ({end - start} lines)")
