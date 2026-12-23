// SPDX-License-Identifier: GPL-3.0-or-later
using System.Globalization;
using System.Text.Json;
using System.Windows.Media;

namespace SdrScan.ServerGui;

public partial class MainWindow
{
    private long _uvdLastTotal = -1;
    private long _uvdTopId = -1;
    private int _uvdLastCount = -1;

    private void RefreshUvdStopped(string message = "Сервер зупинено — запустіть сервер, щоб побачити стан UVD-декодера.")
    {
        if (UvdStatusText != null)
        {
            UvdStatusText.Text = message;
            UvdStatusText.Foreground = Muted;
        }
        if (UvdList != null) UvdList.ItemsSource = null;
        _uvdLastTotal = -1;
        _uvdTopId = -1;
        _uvdLastCount = -1;
    }

    private static string UvdString(JsonElement obj, string key) =>
        obj.TryGetProperty(key, out var value) && value.ValueKind == JsonValueKind.String
            ? (value.GetString() ?? "")
            : "";

    private void RefreshUvdTab(JsonElement root)
    {
        if (UvdStatusText == null || UvdList == null) return;
        if (!root.TryGetProperty("uvd", out var uvd) || uvd.ValueKind != JsonValueKind.Object)
        {
            RefreshUvdStopped("UVD-декодер: сервер не повідомляє стан UVD (оновіть сервер).");
            return;
        }

        var selected = uvd.TryGetProperty("selected", out var sel) && sel.ValueKind == JsonValueKind.True;
        var running = uvd.TryGetProperty("running", out var run) && run.ValueKind == JsonValueKind.True;
        var status = UvdString(uvd, "status");
        var scannerName = UvdString(uvd, "scanner_name");
        var scannerId = UvdString(uvd, "scanner_id");
        long messagesTotal = uvd.TryGetProperty("messages_total", out var mt) && mt.TryGetInt64(out var mtv) ? mtv : 0;
        var freqHz = uvd.TryGetProperty("freq_hz", out var fh) && fh.TryGetDouble(out var fhv) && fhv > 0
            ? fhv : 740_000_000.0;
        var sampleRate = uvd.TryGetProperty("sample_rate", out var sr) && sr.TryGetInt32(out var srv) ? srv : 0;

        if (!selected)
        {
            UvdStatusText.Text =
                "Сканер не вибраний. Декодер не працює. У клієнті на вкладці «Пристрої» виберіть " +
                "роль «UVD-декодер (740 МГц)» для потрібного SDR.";
            UvdStatusText.Foreground = Muted;
        }
        else
        {
            var name = string.IsNullOrWhiteSpace(scannerName) ? (scannerId ?? "—") : scannerName;
            var rateText = sampleRate > 0
                ? string.Format(CultureInfo.InvariantCulture, " · Fs {0:0.###} MS/s", sampleRate / 1e6)
                : "";
            UvdStatusText.Text = string.Format(
                CultureInfo.InvariantCulture,
                "Приймач: {0} · {1:0.0000} МГц{2} · {3} · повідомлень: {4}",
                string.IsNullOrWhiteSpace(name) ? "—" : name,
                freqHz / 1e6, rateText,
                string.IsNullOrWhiteSpace(status) ? "—" : status,
                messagesTotal);
            UvdStatusText.Foreground = running ? Green : Muted;
        }

        var rows = new List<UvdRow>();
        if (uvd.TryGetProperty("messages", out var messages) && messages.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in messages.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.Object) continue;
                rows.Add(new UvdRow
                {
                    Time = UvdString(item, "time"),
                    Type = UvdString(item, "type"),
                    Details = UvdString(item, "details"),
                    Raw = UvdString(item, "raw"),
                });
            }
        }
        var topId = 0L;
        if (uvd.TryGetProperty("messages", out var msgs) && msgs.ValueKind == JsonValueKind.Array &&
            msgs.GetArrayLength() > 0 && msgs[0].ValueKind == JsonValueKind.Object &&
            msgs[0].TryGetProperty("id", out var idEl) && idEl.TryGetInt64(out var idValue))
        {
            topId = idValue;
        }
        if (messagesTotal != _uvdLastTotal || topId != _uvdTopId || rows.Count != _uvdLastCount)
        {
            UvdList.ItemsSource = rows;
            _uvdLastTotal = messagesTotal;
            _uvdTopId = topId;
            _uvdLastCount = rows.Count;
        }
    }
}
