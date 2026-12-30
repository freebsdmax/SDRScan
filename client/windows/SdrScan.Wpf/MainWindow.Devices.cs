// SPDX-License-Identifier: GPL-3.0-or-later
using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Input;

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

    private sealed class DeviceFilterOption
    {
        public double? Hz { get; init; }
        public string Label { get; init; } = "";
        public override string ToString() => Label;
    }

    private sealed class DeviceTextOption
    {
        public string Value { get; init; } = "";
        public string Label { get; init; } = "";
        public override string ToString() => Label;
    }

    private sealed class DeviceIntOption
    {
        public int? Value { get; init; }
        public string Label { get; init; } = "";
        public override string ToString() => Label;
    }

    private sealed class DeviceChoiceOption
    {
        public int Value { get; init; }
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
            $"lna={d.LnaDb}:vga={d.VgaDb}:amp={d.Amp}:antenna={d.Antenna}:" +
            $"wire={d.WireFormat}:frames={d.NumRecvFrames}:frame_size={d.RecvFrameSize}:" +
            $"mclk={d.MasterClockRate}:clk={d.ClockSource}:time={d.TimeSource}:" +
            $"bias={d.BiasTee}:filter={d.BasebandFilterHz}:ppm={d.Ppm}:" +
            $"off={d.OffsetTuning}:ds={d.DirectSampling}:agc={d.DigitalAgc}"))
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
        var cardRoot = new Grid();
        cardRoot.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        cardRoot.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        var grid = new Grid();
        var hasGain = device.LnaChoices != null && device.LnaChoices.Count > 0;
        var hasOptions = device.AntennaSupported
            || device.WireFormatSupported || device.NumRecvFramesSupported
            || device.RecvFrameSizeSupported || device.MasterClockRateSupported
            || device.ClockSourceSupported || device.TimeSourceSupported
            || device.BiasTeeSupported || device.BasebandFilterSupported
            || device.PpmSupported || device.OffsetTuningSupported
            || device.DirectSamplingSupported || device.DigitalAgcSupported;
        var isUhd = string.Equals(device.Driver, "b200", StringComparison.OrdinalIgnoreCase)
            || string.Equals(device.Driver, "uhd", StringComparison.OrdinalIgnoreCase);
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(260) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(160) });
        Grid.SetRow(grid, 0);
        cardRoot.Children.Add(grid);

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

        // Receiver settings: one balanced equal-width grid across the full
        // width of this receiver's card, with a caption above every control.
        if (hasGain || hasOptions)
        {
            var extraCells = new List<FrameworkElement>();
            void AddExtra(UIElement control, string? caption = null)
            {
                var cell = new Grid
                {
                    Margin = new Thickness(0, 0, 14, 10),
                };
                cell.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(150) });
                cell.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                if (!string.IsNullOrWhiteSpace(caption))
                {
                    var label = new TextBlock
                    {
                        Text = caption,
                        FontSize = 10.5,
                        Foreground = Brush("Muted"),
                        VerticalAlignment = VerticalAlignment.Center,
                        TextWrapping = TextWrapping.Wrap,
                        Margin = new Thickness(0, 0, 8, 0),
                    };
                    Grid.SetColumn(label, 0);
                    cell.Children.Add(label);
                }
                if (control is FrameworkElement fe)
                {
                    fe.Margin = new Thickness(0);
                    fe.HorizontalAlignment = HorizontalAlignment.Stretch;
                    fe.VerticalAlignment = VerticalAlignment.Center;
                    Grid.SetColumn(fe, 1);
                    cell.Children.Add(fe);
                }
                else
                {
                    cell.Children.Add(control);
                }
                extraCells.Add(cell);
            }
            if (hasGain)
            {
                var lnaChoices = (device.LnaChoices ?? new List<double>())
                    .Select(db => new DeviceGainOption { Db = db, Label = $"{db:0.#} дБ" })
                    .ToList();
                var lnaCombo = new ComboBox
                {
                    ItemsSource = lnaChoices,
                    IsEnabled = device.Connected,
                    ToolTip = isUhd
                        ? "Підсилення приймача USRP B200mini (0–76 дБ, крок 1 дБ)."
                        : "LNA — підсилювач радіочастотного входу (чутливість до слабких сигналів).",
                };
                lnaCombo.SelectedItem = lnaChoices
                    .OrderBy(o => Math.Abs(o.Db - (device.LnaDb ?? 0)))
                    .FirstOrDefault();
                lnaCombo.SelectionChanged += async (_, _) =>
                {
                    if (_buildingDevicesUi ||
                        (!lnaCombo.IsKeyboardFocusWithin && !lnaCombo.IsDropDownOpen)) return;
                    if (lnaCombo.SelectedItem is DeviceGainOption opt &&
                        Math.Abs(opt.Db - (device.LnaDb ?? double.NaN)) > 0.05)
                    {
                        await SendDeviceConfigAsync(device.Id, lnaGain: opt.Db);
                    }
                };
                AddExtra(lnaCombo, isUhd ? "Підсилення RX" : "LNA");

                if (device.VgaSupported != false)
                {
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
                        if (_buildingDevicesUi ||
                            (!vgaCombo.IsKeyboardFocusWithin && !vgaCombo.IsDropDownOpen)) return;
                        if (vgaCombo.SelectedItem is DeviceGainOption opt &&
                            Math.Abs(opt.Db - (device.VgaDb ?? double.NaN)) > 0.05)
                        {
                            await SendDeviceConfigAsync(device.Id, vgaGain: opt.Db);
                        }
                    };
                    AddExtra(vgaCombo, "VGA");
                }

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
                    AddExtra(ampCheck, "Підсилювач");
                }
            }

            if (hasOptions)
            {
                if (device.AntennaSupported)
                {
                    var antennaChoices = (device.AntennaOptions ?? new List<string> { "TX/RX", "RX2" })
                        .Where(value => !string.IsNullOrWhiteSpace(value))
                        .Distinct(StringComparer.OrdinalIgnoreCase)
                        .Select(value => new DeviceTextOption { Value = value, Label = value })
                        .ToList();
                    var currentAntenna = device.Antenna ?? "";
                    if (antennaChoices.Count > 0 &&
                        !antennaChoices.Any(opt => string.Equals(opt.Value, currentAntenna, StringComparison.OrdinalIgnoreCase)))
                    {
                        antennaChoices.Insert(0, new DeviceTextOption
                        {
                            Value = currentAntenna,
                            Label = string.IsNullOrWhiteSpace(currentAntenna) ? "Авто" : currentAntenna,
                        });
                    }
                    var antennaCombo = new ComboBox
                    {
                        ItemsSource = antennaChoices,
                        IsEnabled = device.Connected,
                        ToolTip = "Вхід антени USRP B200mini: TX/RX (основний) або RX2 (тільки прийом).",
                    };
                    antennaCombo.SelectedItem = antennaChoices
                        .FirstOrDefault(opt => string.Equals(opt.Value, currentAntenna, StringComparison.OrdinalIgnoreCase))
                        ?? antennaChoices.FirstOrDefault();
                    antennaCombo.SelectionChanged += async (_, _) =>
                    {
                        // WPF can re-apply the first item while a card is being
                        // loaded; only user interaction should change hardware.
                        if (_buildingDevicesUi ||
                            (!antennaCombo.IsKeyboardFocusWithin && !antennaCombo.IsDropDownOpen)) return;
                        if (antennaCombo.SelectedItem is DeviceTextOption opt &&
                            !string.Equals(opt.Value, device.Antenna ?? "", StringComparison.OrdinalIgnoreCase))
                        {
                            await SendDeviceConfigAsync(device.Id, antenna: opt.Value);
                        }
                    };
                    AddExtra(antennaCombo, "Антена");
                }
                if (device.WireFormatSupported)
                {
                    var wireChoices = (device.WireFormatOptions ?? new List<string> { "sc16", "sc12", "sc8" })
                        .Where(value => !string.IsNullOrWhiteSpace(value))
                        .Distinct(StringComparer.OrdinalIgnoreCase)
                        .Select(value => new DeviceTextOption
                        {
                            Value = value,
                            Label = $"{value} ({(value.Equals("sc16", StringComparison.OrdinalIgnoreCase) ? "16" : value.Equals("sc12", StringComparison.OrdinalIgnoreCase) ? "12" : "8")} біт)",
                        })
                        .ToList();
                    var currentWire = device.WireFormat ?? "sc16";
                    var wireCombo = new ComboBox
                    {
                        ItemsSource = wireChoices,
                        IsEnabled = device.Connected,
                        ToolTip = "Формат IQ на USB (otw_format): sc16 — 16 біт, sc12 — 12 біт (-25% трафіку), sc8 — 8 біт (-50% трафіку).",
                    };
                    wireCombo.SelectedItem = wireChoices
                        .FirstOrDefault(opt => string.Equals(opt.Value, currentWire, StringComparison.OrdinalIgnoreCase))
                        ?? wireChoices.FirstOrDefault();
                    wireCombo.SelectionChanged += async (_, _) =>
                    {
                        if (_buildingDevicesUi ||
                            (!wireCombo.IsKeyboardFocusWithin && !wireCombo.IsDropDownOpen)) return;
                        if (wireCombo.SelectedItem is DeviceTextOption opt &&
                            !string.Equals(opt.Value, device.WireFormat ?? "sc16", StringComparison.OrdinalIgnoreCase))
                        {
                            await SendDeviceConfigAsync(device.Id, wireFormat: opt.Value);
                        }
                    };
                    AddExtra(wireCombo, "Формат IQ (USB)");
                }
                if (device.NumRecvFramesSupported)
                {
                    var frameChoices = new List<DeviceIntOption> { new() { Value = null, Label = "Авто" } };
                    frameChoices.AddRange((device.NumRecvFramesOptions ?? new List<int> { 16, 32, 64, 128, 256, 512, 1024 })
                        .Where(n => n > 0).Distinct().OrderBy(n => n)
                        .Select(n => new DeviceIntOption { Value = n, Label = n.ToString(CultureInfo.InvariantCulture) }));
                    var framesCombo = new ComboBox
                    {
                        ItemsSource = frameChoices,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 3, 0, 0),
                        ToolTip = "Кількість USB-буферів прийому (num_recv_frames). Авто: Windows 64, Linux 256. На Windows міст включає WinUSB RAW_IO; 64×12280 дозволяє 50 MS/s sc12 на Rust-ядрі (поодинокі пропуски ще можливі; Python-ядро на 50 MS/s не встигає). На Linux стабільність на високих Fs ще треба перевірити.",
                    };
                    framesCombo.SelectedItem = device.NumRecvFrames.HasValue
                        ? frameChoices.FirstOrDefault(opt => opt.Value == device.NumRecvFrames.Value) ?? frameChoices[0]
                        : frameChoices[0];
                    framesCombo.SelectionChanged += async (_, _) =>
                    {
                        if (_buildingDevicesUi ||
                            (!framesCombo.IsKeyboardFocusWithin && !framesCombo.IsDropDownOpen)) return;
                        if (framesCombo.SelectedItem is DeviceIntOption opt && opt.Value != device.NumRecvFrames)
                        {
                            await SendDeviceConfigAsync(device.Id, numRecvFrames: opt.Value, setNumRecvFrames: true);
                        }
                    };
                    AddExtra(framesCombo, "USB-буфери, кадрів");
                }
                if (device.RecvFrameSizeSupported)
                {
                    var sizeChoices = new List<DeviceIntOption> { new() { Value = null, Label = "Авто" } };
                    sizeChoices.AddRange((device.RecvFrameSizeOptions ?? new List<int> { 8176, 16360 })
                        .Where(n => n > 0).Distinct().OrderBy(n => n)
                        .Select(n => new DeviceIntOption { Value = n, Label = $"{n} Б" }));
                    var sizeCombo = new ComboBox
                    {
                        ItemsSource = sizeChoices,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 3, 0, 0),
                        ToolTip = "Розмір одного USB-буфера прийому (recv_frame_size). Авто: Windows 12280 Б (RAW_IO округлює до 12288 Б), Linux 16384 Б (UHD зводить до 16360 Б). На Windows понад 12280 Б ламає потік UHD.",
                    };
                    sizeCombo.SelectedItem = device.RecvFrameSize.HasValue
                        ? sizeChoices.FirstOrDefault(opt => opt.Value == device.RecvFrameSize.Value) ?? sizeChoices[0]
                        : sizeChoices[0];
                    sizeCombo.SelectionChanged += async (_, _) =>
                    {
                        if (_buildingDevicesUi ||
                            (!sizeCombo.IsKeyboardFocusWithin && !sizeCombo.IsDropDownOpen)) return;
                        if (sizeCombo.SelectedItem is DeviceIntOption opt && opt.Value != device.RecvFrameSize)
                        {
                            await SendDeviceConfigAsync(device.Id, recvFrameSize: opt.Value, setRecvFrameSize: true);
                        }
                    };
                    AddExtra(sizeCombo, "USB-буфер, байт");
                }
                if (device.MasterClockRateSupported)
                {
                    var mclkChoices = new List<DeviceIntOption> { new() { Value = null, Label = "Авто" } };
                    var mclkValues = (device.MasterClockRateChoices ?? new List<int>())
                        .Where(hz => hz > 0).Distinct().OrderBy(hz => hz).ToList();
                    if (device.MasterClockRate is int curMclk && curMclk > 0 && !mclkValues.Contains(curMclk))
                        mclkValues.Add(curMclk);
                    mclkValues.Sort();
                    mclkChoices.AddRange(mclkValues.Select(hz => new DeviceIntOption
                    {
                        Value = hz,
                        Label = string.Format(CultureInfo.InvariantCulture, "{0:0.###} МГц", hz / 1e6),
                    }));
                    var mclkCombo = new ComboBox
                    {
                        ItemsSource = mclkChoices,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 3, 0, 0),
                        ToolTip = "master_clock_rate — внутрішня частота АЦП/ЦАП B200mini (5–56 МГц); Auto — UHD підбирає під Fs.",
                    };
                    mclkCombo.SelectedItem = device.MasterClockRate.HasValue
                        ? mclkChoices.FirstOrDefault(opt => opt.Value == device.MasterClockRate.Value) ?? mclkChoices[0]
                        : mclkChoices[0];
                    mclkCombo.SelectionChanged += async (_, _) =>
                    {
                        if (_buildingDevicesUi ||
                            (!mclkCombo.IsKeyboardFocusWithin && !mclkCombo.IsDropDownOpen)) return;
                        if (mclkCombo.SelectedItem is DeviceIntOption opt && opt.Value != device.MasterClockRate)
                        {
                            await SendDeviceConfigAsync(device.Id, masterClockRate: opt.Value, setMasterClockRate: true);
                        }
                    };
                    AddExtra(mclkCombo, "Master clock");
                }
                if (device.ClockSourceSupported)
                {
                    var refChoices = (device.ClockSourceOptions ?? new List<string> { "internal", "external" })
                        .Where(v => !string.IsNullOrWhiteSpace(v)).Distinct(StringComparer.OrdinalIgnoreCase)
                        .Select(v => new DeviceTextOption { Value = v, Label = v }).ToList();
                    var refCombo = new ComboBox
                    {
                        ItemsSource = refChoices,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 3, 0, 0),
                        ToolTip = "clock_source: internal — внутрішній кварц; external — зовнішні 10 МГц на REF IN.",
                    };
                    refCombo.SelectedItem = refChoices.FirstOrDefault(opt =>
                        string.Equals(opt.Value, device.ClockSource ?? "internal", StringComparison.OrdinalIgnoreCase))
                        ?? refChoices.FirstOrDefault();
                    refCombo.SelectionChanged += async (_, _) =>
                    {
                        if (_buildingDevicesUi ||
                            (!refCombo.IsKeyboardFocusWithin && !refCombo.IsDropDownOpen)) return;
                        if (refCombo.SelectedItem is DeviceTextOption opt &&
                            !string.Equals(opt.Value, device.ClockSource ?? "internal", StringComparison.OrdinalIgnoreCase))
                        {
                            await SendDeviceConfigAsync(device.Id, clockSource: opt.Value);
                        }
                    };
                    AddExtra(refCombo, "Джерело такту (REF)");
                }
                if (device.TimeSourceSupported)
                {
                    var ppsChoices = (device.TimeSourceOptions ?? new List<string> { "internal", "external" })
                        .Where(v => !string.IsNullOrWhiteSpace(v)).Distinct(StringComparer.OrdinalIgnoreCase)
                        .Select(v => new DeviceTextOption { Value = v, Label = v }).ToList();
                    var ppsCombo = new ComboBox
                    {
                        ItemsSource = ppsChoices,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 3, 0, 0),
                        ToolTip = "time_source: internal або external (зовнішній 1 PPS).",
                    };
                    ppsCombo.SelectedItem = ppsChoices.FirstOrDefault(opt =>
                        string.Equals(opt.Value, device.TimeSource ?? "internal", StringComparison.OrdinalIgnoreCase))
                        ?? ppsChoices.FirstOrDefault();
                    ppsCombo.SelectionChanged += async (_, _) =>
                    {
                        if (_buildingDevicesUi ||
                            (!ppsCombo.IsKeyboardFocusWithin && !ppsCombo.IsDropDownOpen)) return;
                        if (ppsCombo.SelectedItem is DeviceTextOption opt &&
                            !string.Equals(opt.Value, device.TimeSource ?? "internal", StringComparison.OrdinalIgnoreCase))
                        {
                            await SendDeviceConfigAsync(device.Id, timeSource: opt.Value);
                        }
                    };
                    AddExtra(ppsCombo, "Джерело часу (PPS)");
                }
                if (device.BiasTeeSupported)
                {
                    var biasCheck = new CheckBox
                    {
                        Content = "Bias tee 3.3 В",
                        IsChecked = device.BiasTee == true,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 4, 0, 0),
                        ToolTip = "Живлення активної антени / LNA (3.3 В на антенному роз'ємі).",
                    };
                    biasCheck.Click += async (_, _) =>
                    {
                        if (_buildingDevicesUi) return;
                        await SendDeviceConfigAsync(device.Id, biasTee: biasCheck.IsChecked == true);
                    };
                    AddExtra(biasCheck, "Живлення антени");
                }
                if (device.BasebandFilterSupported)
                {
                    var filterChoices = new List<DeviceFilterOption>
                    {
                        new() { Hz = null, Label = "Авто" },
                    };
                    filterChoices.AddRange((device.BasebandFilterChoices ?? new List<double>())
                        .Where(hz => hz > 0)
                        .Distinct()
                        .OrderBy(hz => hz)
                        .Select(hz => new DeviceFilterOption
                        {
                            Hz = hz,
                            Label = string.Format(CultureInfo.InvariantCulture, "{0:0.##} МГц", hz / 1e6),
                        }));
                    var filterCombo = new ComboBox
                    {
                        ItemsSource = filterChoices,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 3, 0, 0),
                        ToolTip = "Апаратний фільтр НЧ baseband: Авто або фіксована смуга в МГц.",
                    };
                    filterCombo.SelectedItem = device.BasebandFilterHz is > 0
                        ? filterChoices.OrderBy(o => Math.Abs((o.Hz ?? 0) - device.BasebandFilterHz.Value)).First()
                        : filterChoices[0];
                    filterCombo.SelectionChanged += async (_, _) =>
                    {
                        if (_buildingDevicesUi ||
                            (!filterCombo.IsKeyboardFocusWithin && !filterCombo.IsDropDownOpen)) return;
                        if (filterCombo.SelectedItem is DeviceFilterOption opt)
                        {
                            var current = device.BasebandFilterHz ?? 0;
                            if ((opt.Hz ?? 0) == current) return;
                            await SendDeviceConfigAsync(device.Id, setBasebandFilter: true, basebandFilterHz: opt.Hz);
                        }
                    };
                    AddExtra(filterCombo, "Апаратний фільтр");
                }
                if (device.PpmSupported)
                {
                    var ppmBox = new TextBox
                    {
                        Text = ((int)Math.Round(device.Ppm ?? 0)).ToString(CultureInfo.InvariantCulture),
                        IsEnabled = device.Connected,
                        ToolTip = "Корекція частоти RTL-SDR у ppm (-1000…1000).",
                    };
                    void ApplyPpm()
                    {
                        if (_buildingDevicesUi) return;
                        if (int.TryParse(ppmBox.Text.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var value) &&
                            value >= -1000 && value <= 1000 &&
                            value != (int)Math.Round(device.Ppm ?? 0))
                        {
                            _ = SendDeviceConfigAsync(device.Id, ppm: value);
                        }
                    }
                    ppmBox.KeyDown += (_, e) =>
                    {
                        if (e.Key == Key.Enter)
                        {
                            ApplyPpm();
                            Keyboard.ClearFocus();
                        }
                    };
                    ppmBox.LostKeyboardFocus += (_, _) => ApplyPpm();
                    AddExtra(ppmBox, "PPM-корекція");
                }
                if (device.OffsetTuningSupported)
                {
                    var offsetCheck = new CheckBox
                    {
                        Content = "Offset tuning",
                        IsChecked = device.OffsetTuning == true,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 4, 0, 0),
                        ToolTip = "Зсув налаштування R820T (для низьких частот / DC-піку).",
                    };
                    offsetCheck.Click += async (_, _) =>
                    {
                        if (_buildingDevicesUi) return;
                        await SendDeviceConfigAsync(device.Id, offsetTuning: offsetCheck.IsChecked == true);
                    };
                    AddExtra(offsetCheck, "Налаштування R820T");
                }
                if (device.DirectSamplingSupported)
                {
                    var directChoices = new List<DeviceChoiceOption>
                    {
                        new() { Value = 0, Label = "Вимк" },
                        new() { Value = 1, Label = "I" },
                        new() { Value = 2, Label = "Q (HF)" },
                    };
                    var directCombo = new ComboBox
                    {
                        ItemsSource = directChoices,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 3, 0, 0),
                        ToolTip = "Direct sampling RTL-SDR: вимк, I-гілка або Q-гілка (HF вхід).",
                    };
                    directCombo.SelectedItem = directChoices.FirstOrDefault(o => o.Value == (device.DirectSampling ?? 0)) ?? directChoices[0];
                    directCombo.SelectionChanged += async (_, _) =>
                    {
                        if (_buildingDevicesUi) return;
                        if (directCombo.SelectedItem is DeviceChoiceOption opt && opt.Value != (device.DirectSampling ?? 0))
                            await SendDeviceConfigAsync(device.Id, directSampling: opt.Value);
                    };
                    AddExtra(directCombo, "Direct sampling");
                }
                if (device.DigitalAgcSupported)
                {
                    var agcCheck = new CheckBox
                    {
                        Content = "Цифровий AGC",
                        IsChecked = device.DigitalAgc == true,
                        IsEnabled = device.Connected,
                        Margin = new Thickness(0, 4, 0, 0),
                        ToolTip = "Цифровий AGC RTL2832U (окремо від tuner AGC).",
                    };
                    agcCheck.Click += async (_, _) =>
                    {
                        if (_buildingDevicesUi) return;
                        await SendDeviceConfigAsync(device.Id, digitalAgc: agcCheck.IsChecked == true);
                    };
                    AddExtra(agcCheck, "AGC RTL2832U");
                }
            }
            var count = extraCells.Count;
            var rows = Math.Max(1, (int)Math.Ceiling(count / 4.0));
            var cols = Math.Max(1, (int)Math.Ceiling(count / (double)rows));
            var extra = new UniformGrid
            {
                Columns = cols,
                Margin = new Thickness(0, 10, 0, 0),
            };
            foreach (var cell in extraCells) extra.Children.Add(cell);
            Grid.SetRow(extra, 1);
            cardRoot.Children.Add(extra);
        }

        card.Child = cardRoot;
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
        bool? amp = null,
        bool? biasTee = null,
        bool setBasebandFilter = false,
        double? basebandFilterHz = null,
        int? ppm = null,
        bool? offsetTuning = null,
        int? directSampling = null,
        bool? digitalAgc = null,
        string? antenna = null,
        string? wireFormat = null,
        int? numRecvFrames = null,
        bool setNumRecvFrames = false,
        int? recvFrameSize = null,
        bool setRecvFrameSize = false,
        int? masterClockRate = null,
        bool setMasterClockRate = false,
        string? clockSource = null,
        string? timeSource = null)
    {
        try
        {
            var payload = new Dictionary<string, object?> { ["type"] = "device_config", ["id"] = id };
            if (sampleRate.HasValue) payload["sample_rate"] = sampleRate.Value;
            else if (role != null) payload["role"] = role;
            if (lnaGain.HasValue) payload["lna_gain"] = lnaGain.Value;
            if (vgaGain.HasValue) payload["vga_gain"] = vgaGain.Value;
            if (amp.HasValue) payload["amp"] = amp.Value;
            if (biasTee.HasValue) payload["bias_tee"] = biasTee.Value;
            if (setBasebandFilter) payload["baseband_filter_hz"] = basebandFilterHz.HasValue ? (object)Math.Round(basebandFilterHz.Value) : null;
            if (ppm.HasValue) payload["ppm"] = ppm.Value;
            if (offsetTuning.HasValue) payload["offset_tuning"] = offsetTuning.Value;
            if (directSampling.HasValue) payload["direct_sampling"] = directSampling.Value;
            if (digitalAgc.HasValue) payload["digital_agc"] = digitalAgc.Value;
            if (antenna != null) payload["antenna"] = antenna;
            if (wireFormat != null) payload["wire_format"] = wireFormat;
            if (setNumRecvFrames) payload["num_recv_frames"] = numRecvFrames.HasValue ? (object)numRecvFrames.Value : null;
            if (setRecvFrameSize) payload["recv_frame_size"] = recvFrameSize.HasValue ? (object)recvFrameSize.Value : null;
            if (setMasterClockRate) payload["master_clock_rate"] = masterClockRate.HasValue ? (object)masterClockRate.Value : null;
            if (clockSource != null) payload["clock_source"] = clockSource;
            if (timeSource != null) payload["time_source"] = timeSource;
            await SendSafe(payload);
            if (lnaGain.HasValue || vgaGain.HasValue || amp.HasValue)
            {
                var parts = new List<string>();
                if (lnaGain.HasValue) parts.Add($"підсилення {lnaGain.Value:0.#} дБ");
                if (vgaGain.HasValue) parts.Add($"VGA {vgaGain.Value:0.#} дБ");
                if (amp.HasValue) parts.Add(amp.Value ? "AMP увімк." : "AMP вимк.");
                SetStatus("Підсилення: " + string.Join(", ", parts));
                return;
            }
            if (antenna != null || wireFormat != null || setNumRecvFrames || setRecvFrameSize ||
                setMasterClockRate || clockSource != null || timeSource != null ||
                biasTee.HasValue || setBasebandFilter || ppm.HasValue || offsetTuning.HasValue || directSampling.HasValue || digitalAgc.HasValue)
            {
                var parts = new List<string>();
                if (antenna != null) parts.Add($"антена {antenna}");
                if (wireFormat != null) parts.Add($"USB {wireFormat}");
                if (setNumRecvFrames) parts.Add(numRecvFrames.HasValue ? $"буфери {numRecvFrames.Value}" : "буфери Авто");
                if (setRecvFrameSize) parts.Add(recvFrameSize.HasValue ? $"кадр {recvFrameSize.Value} Б" : "кадр Авто");
                if (setMasterClockRate) parts.Add(masterClockRate.HasValue ? $"MCLK {masterClockRate.Value / 1e6:0.###} МГц" : "MCLK Авто");
                if (clockSource != null) parts.Add($"REF {clockSource}");
                if (timeSource != null) parts.Add($"PPS {timeSource}");
                if (biasTee.HasValue) parts.Add(biasTee.Value ? "Bias tee увімк." : "Bias tee вимк.");
                if (setBasebandFilter) parts.Add(basebandFilterHz.HasValue ? $"фільтр {basebandFilterHz.Value / 1e6:0.##} МГц" : "фільтр Авто");
                if (ppm.HasValue) parts.Add($"PPM {ppm.Value}");
                if (offsetTuning.HasValue) parts.Add(offsetTuning.Value ? "offset tuning увімк." : "offset tuning вимк.");
                if (directSampling.HasValue) parts.Add($"direct sampling {directSampling.Value}");
                if (digitalAgc.HasValue) parts.Add(digitalAgc.Value ? "цифровий AGC увімк." : "цифровий AGC вимк.");
                SetStatus("Налаштування: " + string.Join(", ", parts));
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
