// SPDX-License-Identifier: GPL-3.0-or-later
using System.Windows;

namespace SdrScan.Wpf;

public partial class MainWindow
{
    private long _uvdLastTotal = -1;
    private long _uvdTopId = -1;
    private int _uvdLastCount = -1;

    private void OnUvd(UvdState uvd)
    {
        Dispatcher.BeginInvoke(new Action(() => UpdateUvdTab(uvd)));
    }

    private void UpdateUvdTab(UvdState? uvd)
    {
        if (UvdStatusText == null || UvdList == null) return;
        if (uvd == null)
        {
            UvdStatusText.Text = "UVD-декодер: немає даних від сервера — підключіться до сервера.";
            UvdStatusText.Foreground = Muted;
            UvdList.ItemsSource = null;
            _uvdLastTotal = -1;
            _uvdTopId = -1;
            _uvdLastCount = -1;
            return;
        }

        var freqHz = uvd.FreqHz > 0 ? uvd.FreqHz : 740_000_000;
        if (!uvd.Selected)
        {
            UvdStatusText.Text =
                "Сканер не вибраний. Декодер не працює. Виберіть роль «UVD-декодер (740 МГц)» " +
                "для потрібного SDR у вкладці «Пристрої».";
            UvdStatusText.Foreground = Muted;
        }
        else
        {
            var name = string.IsNullOrWhiteSpace(uvd.ScannerName)
                ? (uvd.ScannerId ?? "—")
                : uvd.ScannerName;
            var rate = uvd.SampleRate > 0
                ? string.Format(System.Globalization.CultureInfo.InvariantCulture,
                    " · Fs {0:0.###} MS/s", uvd.SampleRate / 1e6)
                : "";
            var status = string.IsNullOrWhiteSpace(uvd.Status) ? "—" : uvd.Status;
            UvdStatusText.Text = string.Format(
                System.Globalization.CultureInfo.InvariantCulture,
                "Приймач: {0} · {1:0.0000} МГц{2} · {3} · повідомлень: {4}",
                name, freqHz / 1e6, rate, status, uvd.MessagesTotal);
            UvdStatusText.Foreground = uvd.Running ? Green : Muted;
        }

        var messages = uvd.Messages ?? new List<UvdMessage>();
        var topId = messages.Count > 0 ? messages[0].Id : -1;
        if (uvd.MessagesTotal != _uvdLastTotal || topId != _uvdTopId ||
            messages.Count != _uvdLastCount)
        {
            UvdList.ItemsSource = messages;
            _uvdLastTotal = uvd.MessagesTotal;
            _uvdTopId = topId;
            _uvdLastCount = messages.Count;
        }
    }
}
