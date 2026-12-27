// SPDX-License-Identifier: GPL-3.0-or-later
using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace SdrScan.Wpf;

public partial class MainWindow
{
    private sealed class DeviceRoleOption
    {
        public string Value { get; init; } = "both";
        public string Label { get; init; } = "";
        public override string ToString() => Label;
    }

    private sealed class DeviceRateOption
    {
        public int Hz { get; init; }
        public string Label { get; init; } = "";
        public override string ToString() => Label;
    }

    private sealed class DeviceGainOption
    {
        public double Db { get; init; }
        public string Label { get; init; } = "";
        public override string ToString() => Label;
    }

    private static readonly DeviceRoleOption[] DeviceRoles =
    {
        new() { Value = "both", Label = "Універсальний (спектр + скан)" },
        new() { Value = "spectrum", Label = "Тільки спектр / панорама" },
        new() { Value = "scan", Label = "Тільки сканер частот" },
        new() { Value = "uvd", Label = "UVD-декодер (740 МГц)" },
    };

    private readonly Dictionary<string, TextBlock> _deviceActivityLabels = new();
    private readonly Dictionary<string, TextBlock> _deviceCenterLabels = new();
    private string _devicesUiKey = "";
    private bool _buildingDevicesUi;

    private void UpdateDevicesTab(StateMsg state)
    {
        if (DevicesList == null) return;
        var devices = state.Devices ?? new List<SdrDevice>();
        var multi = devices.Count > 1 || state.Multi == true;
        var key = string.Join("|", devices.Select(d =>
            $"{d.Id}:{d.Connected}:{d.WorkRole}:{d.DesiredRate}:{string.Join(',', d.RateChoices ?? new List<int>())}:{d.Driver}:{d.Name}:" +
            $"lna={d.LnaDb}:vga={d.VgaDb}:amp={d.Amp}"))
            + $"|multi={multi}";
        if (key != _devicesUiKey)
        {
            _devicesUiKey = key;
            RebuildDevicesList(devices, multi);
        }
        var connected = devices.Count(d => d.Connected);
        if (DevicesSummary != null)
        {
            DevicesSummary.Text = devices.Count == 0
                ? "Пристрої не знайдені. Підключіть SDR до сервера."
                : $"{connected} з {devices.Count} підключено · " +
                  (multi
                      ? "мульти-SDR: ролі та смуга налаштовуються окремо для кожного приймача."
                      : "один приймач: можна призначити роль «UVD-декодер (740 МГц)» або користуватись як універсальним.");
        }
        foreach (var d in devices)
        {
            if (_deviceActivityLabels.TryGetValue(d.Id, out var activity))
                activity.Text = DeviceActivityText(d);
            if (_deviceCenterLabels.TryGetValue(d.Id, out var center))
                center.Text = DeviceCenterText(d);
        }
    }

    private void RebuildDevicesList(List<SdrDevice> devices, bool multi)
    {
        if (DevicesList == null) return;
        _buildingDevicesUi = true;
        try
        {
            DevicesList.Children.Clear();
            _deviceActivityLabels.Clear();
            _deviceCenterLabels.Clear();
            if (devices.Count == 0)
            {
                DevicesList.Children.Add(new TextBlock
                {
                    Text = "Немає підключених пристроїв.",
                    Foreground = Brush("Muted"),
                    FontSize = 12,
                    Margin = new Thickness(4, 8, 4, 8),
                });
                return;
            }
            foreach (var device in devices)
                DevicesList.Children.Add(BuildDeviceCard(device, multi));
        }
        finally
        {
            _buildingDevicesUi = false;
        }
    }

    private Brush Brush(string key) => (Brush)FindResource(key);

    private Border BuildDeviceCard(SdrDevice device, bool multi)
    {
        var card = new Border
        {
            Background = Brush("Card"),
            BorderBrush = Brush("Line"),
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(12, 10, 12, 10),
            Margin = new Thickness(0, 0, 0, 8),
        };
        var grid = new Grid();
        var hasGain = device.LnaChoices != null && device.LnaChoices.Count > 0;
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(250) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(150) });
        if (hasGain)
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(200) });

        var info = new StackPanel { Margin = new Thickness(0, 0, 10, 0) };
        info.Children.Add(new TextBlock
        {
            Text = device.Name,
            FontSize = 13,
            FontWeight = FontWeights.SemiBold,
            Foreground = Brush("Text"),
            TextTrimming = TextTrimming.CharacterEllipsis,
        });
        info.Children.Add(new TextBlock
        {
            Text = $"{device.Driver} · {device.Id}" +
                   (device.Tuner is { Length: > 0 } tuner && tuner != device.Driver ? $" · {tuner}" : ""),
            FontSize = 10,
            Foreground = Brush("Muted"),
            Margin = new Thickness(0, 2, 0, 0),
            TextTrimming = TextTrimming.CharacterEllipsis,
        });
        var activity = new TextBlock
        {
            Text = DeviceActivityText(device),
            FontSize = 11,
            Foreground = device.Connected ? Brush("Accent") : Brush("Muted"),
            Margin = new Thickness(0, 5, 0, 0),
            TextWrapping = TextWrapping.Wrap,
        };
        info.Children.Add(activity);
        var center = new TextBlock
        {
            Text = DeviceCenterText(device),
            FontSize = 10,
            Foreground = Brush("Muted"),
            Margin = new Thickness(0, 2, 0, 0),
            TextWrapping = TextWrapping.Wrap,
        };
        info.Children.Add(center);
        Grid.SetColumn(info, 0);
        grid.Children.Add(info);

        // Role selector
        var rolePanel = new StackPanel { Margin = new Thickness(0, 0, 10, 0), VerticalAlignment = VerticalAlignment.Center };
        rolePanel.Children.Add(new TextBlock
        {
            Text = "Роль у мульти-SDR",
            FontSize = 10,
            Foreground = Brush("Muted"),
            Margin = new Thickness(0, 0, 0, 3),
        });
        var roleCombo = new ComboBox
        {
            ItemsSource = DeviceRoles,
            IsEnabled = device.Connected,
            ToolTip = "Чим займається цей приймач: панорама/спектр, сканер частот, універсальний або UVD-декодер 740 МГц.",
        };
        var selectedRole = DeviceRoles.FirstOrDefault(r =>
            string.Equals(r.Value, device.WorkRole, StringComparison.OrdinalIgnoreCase)) ?? DeviceRoles[0];
        roleCombo.SelectedItem = selectedRole;
        roleCombo.SelectionChanged += async (_, _) =>
        {
            if (_buildingDevicesUi) return;
            if (roleCombo.SelectedItem is DeviceRoleOption option &&
                !string.Equals(option.Value, device.WorkRole, StringComparison.OrdinalIgnoreCase))
            {
                await SendDeviceConfigAsync(device.Id, role: option.Value);
            }
        };
        rolePanel.Children.Add(roleCombo);
        Grid.SetColumn(rolePanel, 1);
        grid.Children.Add(rolePanel);

        // Sample rate / span selector
        var ratePanel = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        ratePanel.Children.Add(new TextBlock
        {
            Text = "Смуга (Fs), MS/s",
            FontSize = 10,
            Foreground = Brush("Muted"),
            Margin = new Thickness(0, 0, 0, 3),
        });
        var rates = (device.RateChoices ?? new List<int>())
            .Where(hz => hz > 0)
            .Distinct()
            .OrderBy(hz => hz)
            .Select(hz => new DeviceRateOption
            {
                Hz = hz,
                Label = string.Format(CultureInfo.InvariantCulture, "{0:0.###} MS/s", hz / 1e6),
            })
            .ToList();
        if (rates.Count == 0 && device.DesiredRate > 0)
        {
            rates.Add(new DeviceRateOption
            {
                Hz = device.DesiredRate,
                Label = string.Format(CultureInfo.InvariantCulture, "{0:0.###} MS/s", device.DesiredRate / 1e6),
            });
        }
        var isUvd = string.Equals(device.WorkRole, "uvd", StringComparison.OrdinalIgnoreCase);
        var rateCombo = new ComboBox
        {
            ItemsSource = rates,
            IsEnabled = rates.Count > 1 && device.Connected && !isUvd,
            ToolTip = isUvd
                ? "Для UVD-декодера смуга фіксована: 2 MS/s (Fobos — 8 MS/s із децимацією до 2 MS/s)."
                : "Ширина IQ-смуги (частота дискретизації) цього приймача в мульти-SDR.",
        };
        rateCombo.SelectedItem = rates.FirstOrDefault(r => r.Hz == device.DesiredRate) ?? rates.FirstOrDefault();
        rateCombo.SelectionChanged += async (_, _) =>
        {
            if (_buildingDevicesUi) return;
            if (rateCombo.SelectedItem is DeviceRateOption option && option.Hz != device.DesiredRate)
            {
                await SendDeviceConfigAsync(device.Id, sampleRate: option.Hz);
            }
        };
        ratePanel.Children.Add(rateCombo);
        Grid.SetColumn(ratePanel, 2);
        grid.Children.Add(ratePanel);

        if (hasGain)
        {
            var gainPanel = new StackPanel
            {
                Margin = new Thickness(10, 0, 0, 0),
                VerticalAlignment = VerticalAlignment.Center,
            };
            gainPanel.Children.Add(new TextBlock
            {
                Text = "LNA / VGA",
                FontSize = 10,
                Foreground = Brush("Muted"),
                Margin = new Thickness(0, 0, 0, 3),
            });
            var lnaChoices = (device.LnaChoices ?? new List<double>())
                .Select(db => new DeviceGainOption { Db = db, Label = $"{db:0.#} дБ" })
                .ToList();
            var lnaCombo = new ComboBox
            {
                ItemsSource = lnaChoices,
                IsEnabled = device.Connected,
                ToolTip = "LNA — підсилювач радіочастотного входу (чутливість до слабких сигналів).",
            };
            lnaCombo.SelectedItem = lnaChoices
                .OrderBy(o => Math.Abs(o.Db - (device.LnaDb ?? 0)))
                .FirstOrDefault();
            lnaCombo.SelectionChanged += async (_, _) =>
            {
                if (_buildingDevicesUi) return;
                if (lnaCombo.SelectedItem is DeviceGainOption opt &&
                    Math.Abs(opt.Db - (device.LnaDb ?? double.NaN)) > 0.05)
                {
                    await SendDeviceConfigAsync(device.Id, lnaGain: opt.Db);
                }
            };
            gainPanel.Children.Add(lnaCombo);

            var vgaChoices = new List<DeviceGainOption>();
            var vgaMin = device.VgaMin ?? 0;
            var vgaMax = device.VgaMax ?? 62;
            var vgaStep = device.VgaStep is > 0 ? device.VgaStep.Value : 2.0;
            for (var v = vgaMin; v <= vgaMax + 1e-6; v += vgaStep)
                vgaChoices.Add(new DeviceGainOption { Db = v, Label = $"VGA {v:0.#} дБ" });
            var vgaCombo = new ComboBox
            {
                ItemsSource = vgaChoices,
                IsEnabled = device.Connected,
                Margin = new Thickness(0, 3, 0, 0),
                ToolTip = "VGA — підсилення базової смуги перед АЦП (рівень без кліпінгу).",
            };
            vgaCombo.SelectedItem = vgaChoices
                .OrderBy(o => Math.Abs(o.Db - (device.VgaDb ?? 0)))
                .FirstOrDefault();
            vgaCombo.SelectionChanged += async (_, _) =>
            {
                if (_buildingDevicesUi) return;
                if (vgaCombo.SelectedItem is DeviceGainOption opt &&
                    Math.Abs(opt.Db - (device.VgaDb ?? double.NaN)) > 0.05)
                {
                    await SendDeviceConfigAsync(device.Id, vgaGain: opt.Db);
                }
            };
            gainPanel.Children.Add(vgaCombo);

            if (device.AmpSupported)
            {
                var ampCheck = new CheckBox
                {
                    Content = "AMP (+14 дБ)",
                    IsChecked = device.Amp == true,
                    IsEnabled = device.Connected,
                    Margin = new Thickness(0, 4, 0, 0),
                    ToolTip = "Додатковий підсилювач HackRF +14 дБ (для потужних станцій краще вимкнути).",
                };
                ampCheck.Click += async (_, _) =>
                {
                    if (_buildingDevicesUi) return;
                    await SendDeviceConfigAsync(device.Id, amp: ampCheck.IsChecked == true);
                };
                gainPanel.Children.Add(ampCheck);
            }
            Grid.SetColumn(gainPanel, 3);
            grid.Children.Add(gainPanel);
        }

        card.Child = grid;
        _deviceActivityLabels[device.Id] = activity;
        _deviceCenterLabels[device.Id] = center;
        return card;
    }

    private static string DeviceActivityText(SdrDevice d)
    {
        if (!d.Connected)
            return string.IsNullOrWhiteSpace(d.Error)
                ? "очікування підключення"
                : $"очікування: {d.Error}";
        return d.Activity switch
        {
            "scanning" => "сканерить частоти профілю",
            "recording" => "знайшов сигнал — записує",
            "listening" => "ручне прослуховування (VFO)",
            "spectrum" => "показує спектр / панораму",
            "uvd" => "UVD-декодер: приймає 740 МГц",
            "scan_ready" => "готовий сканувати частоти",
            "standby" => "у резерві",
            _ => "підключено",
        };
    }

    private static string DeviceCenterText(SdrDevice d)
    {
        var center = d.CenterHz ?? 0;
        var span = d.SpanHz ?? d.DesiredRate;
        var parts = new List<string>();
        if (center > 0)
            parts.Add(string.Format(CultureInfo.InvariantCulture, "центр {0:0.0000} МГц", center / 1e6));
        if (span > 0)
            parts.Add(string.Format(CultureInfo.InvariantCulture, "смуга {0:0.###} МГц", span / 1e6));
        if (d.DesiredRate > 0)
            parts.Add(string.Format(CultureInfo.InvariantCulture, "Fs {0:0.###} MS/s", d.DesiredRate / 1e6));
        return string.Join(" · ", parts);
    }

    private async Task SendDeviceConfigAsync(
        string id,
        string? role = null,
        int? sampleRate = null,
        double? lnaGain = null,
        double? vgaGain = null,
        bool? amp = null)
    {
        try
        {
            var payload = new Dictionary<string, object?> { ["type"] = "device_config", ["id"] = id };
            if (sampleRate.HasValue) payload["sample_rate"] = sampleRate.Value;
            else if (role != null) payload["role"] = role;
            if (lnaGain.HasValue) payload["lna_gain"] = lnaGain.Value;
            if (vgaGain.HasValue) payload["vga_gain"] = vgaGain.Value;
            if (amp.HasValue) payload["amp"] = amp.Value;
            await SendSafe(payload);
            if (lnaGain.HasValue || vgaGain.HasValue || amp.HasValue)
            {
                var parts = new List<string>();
                if (lnaGain.HasValue) parts.Add($"LNA {lnaGain.Value:0.#} дБ");
                if (vgaGain.HasValue) parts.Add($"VGA {vgaGain.Value:0.#} дБ");
                if (amp.HasValue) parts.Add(amp.Value ? "AMP увімк." : "AMP вимк.");
                SetStatus("Підсилення: " + string.Join(", ", parts));
                return;
            }
            var roleText = role switch
            {
                "uvd" => "UVD-декодер (740 МГц)",
                "spectrum" => "Тільки спектр / панорама",
                "scan" => "Тільки сканер частот",
                "both" => "Універсальний",
                _ => role ?? "both",
            };
            SetStatus(sampleRate.HasValue
                ? $"Смугу приймача змінено на {sampleRate.Value / 1e6:0.###} MS/s"
                : $"Роль приймача змінено: {roleText}");
        }
        catch (Exception ex)
        {
            SetStatus("! Не вдалося змінити налаштування приймача: " + ex.Message);
        }
    }
}
