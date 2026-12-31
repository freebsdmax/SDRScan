// SPDX-License-Identifier: GPL-3.0-or-later
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Win32;
using NAudio.Wave;
using SdrScan.Shared;

namespace SdrScan.Wpf;

public partial class MainWindow : Window
{
    private static readonly Brush Green = new SolidColorBrush(Color.FromRgb(0x39, 0xD9, 0x8A));
    private static readonly Brush Orange = new SolidColorBrush(Color.FromRgb(0xFF, 0xB0, 0x20));
    private static readonly Brush Blue = new SolidColorBrush(Color.FromRgb(0x7C, 0xC4, 0xFF));
    private static readonly Brush Red = new SolidColorBrush(Color.FromRgb(0xFF, 0x5D, 0x5D));
    private static readonly Brush Muted = new SolidColorBrush(Color.FromRgb(0x8B, 0x98, 0xA5));

    private readonly SdrClient _client = new();
    private readonly AudioOut _audio = new();
    private LocalStore _store = null!;
    private string? _recordingsDir;
    private string _iqClientDir = "";

    private static readonly string SettingsPath = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "SdrScan", "settings.json");

    private readonly ObservableCollection<SignalRow> _signals = new();
    private readonly ObservableCollection<LocalRow> _local = new();
    private HashSet<long> _ignoredFreqs = new();
    private RecordFilter _recordFilter = new();
    private Dictionary<string, RecordFilter> _recordFilterBuiltins = new();
    private Dictionary<string, RecordFilter> _recordFilterPresets = new();

    private readonly object _recLock = new();
    private readonly HashSet<string> _autoDownloading = new();
    private WaveFileWriter? _writer;
    private string? _recId;
    private string? _recPath;
    private RecordingInfo? _recInfo;

    private bool _live;
    private bool _manualRecording;
    private bool _syncing;
    private bool _manualDisconnect;
    private bool _reconnecting;
    private bool _serverErrorStatus;
    private bool _syncingStep;
    private bool _settingsLoaded;
    private bool _serverWasListening;
    private volatile string _serverState = "idle";
    private int _preferredSpanHz = 2_400_000;
    private List<SdrDevice> _stateDevices = new();
    private List<SpanChoice> _stateSpanChoices = new();
    private double _multiOverlapPercent = 25;
    private int _connectedDevices;
    // Last wideband tile width text mirrored from the server (or applied) to the
    // settings box; differs from WidebandTileBox.Text while the user has edits.
    private string _widebandTileSyncedText = "0";
    // Checkbox has unapplied edits (kept across state pushes until «Застосувати»).
    private bool _widebandNearestDirty;
    private string _spanTopologyKey = "";
    private bool _checkingUpdate;
    private readonly DispatcherTimer _recordingTicker = new() { Interval = TimeSpan.FromMilliseconds(500) };

    public ObservableCollection<ScanEntryVm> Entries { get; } = new();

    public MainWindow()
    {
        InitializeComponent();
        UpdateMaximizeButton();
        UpdateTopBarDensity();
        DataContext = this;

        SignalsList.ItemsSource = _signals;
        LocalList.ItemsSource = _local;
        InitSpectrum();
        InitAnalysis();
        InitServerAgent();

        _client.StateChanged += OnState;
        _client.ProfileChanged += OnProfile;
        _client.SignalStarted += OnSignalStarted;
        _client.SignalEnded += OnSignalEnded;
        _client.SignalDiscarded += OnSignalDiscarded;
        _client.RecordFilterUpdated += OnRecordFilter;
        _client.AudioReceived += OnAudio;
        _client.UvdReceived += OnUvd;
        _client.ConnectionChanged += OnConnectionChanged;
        _client.ErrorMessage += message =>
        {
            _serverErrorStatus = true;
            SetStatus("! " + message);
        };
        _audio.FilePlaybackStopped += () => Dispatcher.BeginInvoke(new Action(UpdatePauseButtons));
        _recordingTicker.Tick += (_, _) => UpdateActiveSignalRows();
        _recordingTicker.Start();

        Entries.Add(new ScanEntryVm { Kind = "freq", FreqMhz = 145.5, Mode = "nfm", Name = "VHF" });
        Entries.Add(new ScanEntryVm
        {
            Kind = "range", StartMhz = 433.05, EndMhz = 433.55, StepKhz = 25, Mode = "nfm", Name = "PMR446",
        });

        LoadSettings();
        _store = new LocalStore(_recordingsDir);
        RefreshLocal();
        UpdateFolderLabel();

        Activated += (_, _) => RefreshLocal();
        Loaded += (_, _) => UpdateMaximizeButton();
        Loaded += (_, _) => UpdatePauseButtons();
        Loaded += async (_, _) => await ToggleConnectionAsync(interactive: false);
        Loaded += async (_, _) => await CheckUpdatesAsync();
    }

    /* ------------------------------------------------------------------ */
    /* updates                                                             */
    /* ------------------------------------------------------------------ */

    private void Update_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new UpdateDialog(_client, this);
        dialog.ShowDialog();
        if (dialog.ClientUpdateStarted) return;

        // Reflect the client release found by the dialog in the update button.
        if (dialog.ClientUpdateVersion is { } version)
        {
            UpdateBtn.Content = $"⬇ Доступна версія {version}";
            UpdateBtn.Foreground = Green;
            UpdateBtn.BorderBrush = Green;
        }
        else if (dialog.ClientCheckSucceeded)
        {
            UpdateBtn.Content = "⟳ Оновлення";
            UpdateBtn.ClearValue(Control.ForegroundProperty);
            UpdateBtn.ClearValue(Control.BorderBrushProperty);
        }
    }

    private async Task CheckUpdatesAsync()
    {
        if (_checkingUpdate) return;
        _checkingUpdate = true;
        UpdateBtn.IsEnabled = false;
        try
        {
            var info = await Task.Run(() => UpdateChecker.CheckAsync("SDRScan-Client-Setup.exe"));
            if (info != null)
            {
                UpdateBtn.Content = $"⬇ Доступна версія {info.Version}";
                UpdateBtn.Foreground = Green;
                UpdateBtn.BorderBrush = Green;
            }
        }
        finally
        {
            _checkingUpdate = false;
            UpdateBtn.IsEnabled = true;
        }
    }

    private void FitToScreen()
    {
        if (WindowState == WindowState.Maximized) return;

        var area = SystemParameters.WorkArea;
        MaxWidth = area.Width;
        MaxHeight = area.Height;

        if (Width > area.Width - 40) Width = area.Width - 40;
        if (Height > area.Height - 40) Height = area.Height - 40;

        Left = area.Left + (area.Width - Width) / 2;
        Top = area.Top + (area.Height - Height) / 2;
    }

    /* ------------------------------------------------------------------ */
    /* settings                                                            */
    /* ------------------------------------------------------------------ */
    private void LoadSettings()
    {
        try
        {
            if (!File.Exists(SettingsPath)) return;
            var settings = JsonSerializer.Deserialize<Settings>(
                File.ReadAllText(SettingsPath), Json.Options);
            if (settings == null) return;

            _recordingsDir = settings.RecordingsDir;
            _iqClientDir = string.IsNullOrWhiteSpace(settings.IqDir) ? "" : settings.IqDir.Trim();
            if (settings.SpectrumHeight >= 70) ApplySpectrumHeight(settings.SpectrumHeight);
            if (settings.AnalysisWaveHeight >= 70) ApplyAnalysisWaveHeight(settings.AnalysisWaveHeight);
            ApplyDisplayValues(settings.DisplayZoom, settings.DisplayContrast, settings.DisplayOffset);
            _spectrumFps = NormalizeSpectrumFps(settings.SpectrumFps);
            _channelFilterWindow = NormalizeFilterWindow(settings.ChannelFilterWindow);
            _channelFilterOrder = NormalizeFilterOrder(settings.ChannelFilterOrder);
            _filterAudio = settings.FilterAudio;
            ApplySpectrumFps();
            ApplyChannelFilter();

            // spectrum/step/mode/bandwidth/FFT and audio analysis parameters
            if (settings.SpectrumSpanHz >= 240_000) _preferredSpanHz = settings.SpectrumSpanHz;
            _syncingStep = true;
            try
            {
                var stepText = (settings.StepKhz > 0 ? settings.StepKhz : 5.0)
                    .ToString("0.###", CultureInfo.InvariantCulture);
                StepBox.Text = stepText;
                if (SpecStepBox != null) SpecStepBox.Text = stepText;
            }
            finally
            {
                _syncingStep = false;
            }

            if (settings.BandwidthByMode != null)
            {
                _bandwidthByMode.Clear();
                foreach (var pair in settings.BandwidthByMode)
                    if (pair.Value > 0) _bandwidthByMode[pair.Key] = pair.Value;
            }
            var savedMode = (settings.SpectrumMode ?? "nfm").ToLowerInvariant();
            if (!IsKnownMode(savedMode)) savedMode = "nfm";
            if (settings.SpectrumBandwidthKhz > 0)
                _bandwidthByMode[savedMode] = settings.SpectrumBandwidthKhz;

            _syncingMode = true;
            try
            {
                TuneMode.SelectedItem = savedMode;
                SpecModeBox.SelectedItem = savedMode;
            }
            finally
            {
                _syncingMode = false;
            }
            ApplyModeBandwidth(savedMode);
            SyncBandwidthFields();

            if (SpecFftBox != null)
            {
                var fftText = (settings.SpectrumFft > 0 ? settings.SpectrumFft : 1024).ToString();
                if (SpecFftBox.Items.Contains(fftText)) SpecFftBox.SelectedItem = fftText;
            }
            _waterfallAvg = settings.WaterfallAvg is >= 1 and <= 12 ? settings.WaterfallAvg : 2;
            _waterfallFlatten = settings.WaterfallFlatten;
            _iqWfAvg = Math.Clamp(settings.AnalysisIqAvg is >= 1 and <= 12
                ? settings.AnalysisIqAvg.Value
                : _waterfallAvg, 1, 12);
            _iqWfFlatten = settings.AnalysisIqFlatten ?? _waterfallFlatten;
            SyncIqWfControls();
            _syncingWaterfall = true;
            try
            {
                SetSpecAvgChoices(_waterfallAvg);
                if (SpecFlattenCheck != null)
                    SpecFlattenCheck.IsChecked = _waterfallFlatten;
            }
            finally
            {
                _syncingWaterfall = false;
            }
            ApplyAnalysisSettings(settings.AnalysisZoom, settings.AnalysisContrast,
                settings.AnalysisOffset, settings.AnalysisVolume, settings.AnalysisFft);
            _analysisFps = Math.Clamp(settings.AnalysisFps is >= 5 and <= 30 ? settings.AnalysisFps : 30, 5, 30);
            ApplyAnalysisFps();
            SyncAnalysisFpsBox();
            var savedFilter = settings.AudioFilter;
            _audioFilter = savedFilter != null && !savedFilter.IsLegacyDefaultFilter()
                ? savedFilter.Sanitized()
                : new AudioFilterSettings();
            _analysisLoop = settings.AnalysisLoop;
            _liveCustomSettings = LiveAudioFilter.NormalizeCustomSettings(settings.LiveFilterCustom);
            lock (_liveFilterLock)
            {
                _liveFilter.SetCustomSettings(_liveCustomSettings);
            }
            ApplyLiveFilterMode(settings.LiveFilter);
            ApplyFilterSettingsToControls();
            UpdateFilterLabels();
            UpdateAnalysisLoopButton();
            var lastFreq = settings.LastFreqMhz > 0 ? settings.LastFreqMhz : 103.8856;
            var lastFreqText = lastFreq.ToString("0.0000", CultureInfo.InvariantCulture);
            TuneFreq.Text = lastFreqText;
            if (SpecFreqBox != null) SpecFreqBox.Text = lastFreqText;

            // migrate the old single "server_url" setting
            if (!string.IsNullOrWhiteSpace(settings.ServerUrl))
            {
                var raw = settings.ServerUrl.Contains("://")
                    ? settings.ServerUrl
                    : "http://" + settings.ServerUrl;
                if (Uri.TryCreate(raw, UriKind.Absolute, out var uri))
                {
                    HostBox.Text = uri.Host;
                    PortBox.Text = (uri.Port > 0 ? uri.Port : Settings.DefaultPort).ToString();
                    return;
                }
            }

            HostBox.Text = settings.Host;
            PortBox.Text = settings.Port.ToString();
        }
        catch { /* first run */ }
        finally
        {
            _settingsLoaded = true;
        }
    }

    private void SaveSettings()
    {
        if (!_settingsLoaded) return;
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(SettingsPath)!);
            var step = StepBox != null && TryParseDouble(StepBox.Text, out var parsedStep) && parsedStep > 0
                ? parsedStep
                : 5.0;
            var analysisFft = AnalysisFftBox?.SelectedItem is string fftText &&
                              int.TryParse(fftText, out var parsedFft)
                ? parsedFft
                : 1024;
            File.WriteAllText(
                SettingsPath,
                JsonSerializer.Serialize(new Settings
                {
                    Host = HostBox.Text.Trim(),
                    Port = TryParsePort() ?? Settings.DefaultPort,
                    RecordingsDir = _recordingsDir,
                    IqDir = _iqClientDir,
                    SpectrumHeight = _savedSpectrumHeight,
                    DisplayZoom = _displayZoom,
                    DisplayContrast = _displayContrast,
                    DisplayOffset = _displayOffset,
                    SpectrumSpanHz = _preferredSpanHz,
                    SpectrumFft = SelectedSpecFft(),
                    SpectrumMode = SpecModeBox?.SelectedItem as string ?? "nfm",
                    SpectrumBandwidthKhz = _bandwidthHz / 1000.0,
                    BandwidthByMode = new Dictionary<string, double>(_bandwidthByMode),
                    StepKhz = step,
                    LastFreqMhz = TryParseDouble(SpecFreqBox?.Text ?? "", out var lastFreq) && lastFreq > 0
                        ? lastFreq
                        : 145.5,
                    AnalysisZoom = _analysisZoom,
                    AnalysisWaveHeight = _analysisWaveHeight,
                    AnalysisContrast = _analysisContrast,
                    AnalysisOffset = _analysisOffset,
                    AnalysisVolume = _analysisVolume,
                    AnalysisFft = analysisFft,
                    AnalysisFps = _analysisFps,
                    AnalysisIqAvg = _iqWfAvg,
                    AnalysisIqFlatten = _iqWfFlatten,
                    WaterfallAvg = _waterfallAvg,
                    WaterfallFlatten = _waterfallFlatten,
                    SpectrumFps = _spectrumFps,
                    ChannelFilterWindow = _channelFilterWindow,
                    ChannelFilterOrder = _channelFilterOrder,
                    FilterAudio = _filterAudio,
                    AnalysisLoop = _analysisLoop,
                    LiveFilter = _liveFilterMode,
                    LiveFilterCustom = LiveAudioFilter.NormalizeCustomSettings(_liveCustomSettings),
                    AudioFilter = _audioFilter.Sanitized(),
                }, Json.Options));
        }
        catch { /* read-only profile */ }
    }

    private int? TryParsePort()
    {
        return int.TryParse(PortBox.Text.Trim(), out var port) && port is > 0 and < 65536
            ? port
            : null;
    }

    /* ------------------------------------------------------------------ */
    /* connection                                                          */
    /* ------------------------------------------------------------------ */
    private async void Connect_Click(object sender, RoutedEventArgs e) =>
        await ToggleConnectionAsync(interactive: true);

    private async Task ToggleConnectionAsync(bool interactive)
    {
        // Only an explicit user click on the "Disconnect" button may set
        // _manualDisconnect.  Auto-reconnect attempts must never toggle an
        // apparently connected/stale socket back into "disconnected" state,
        // otherwise one failed retry permanently disables reconnects.
        if (interactive && _client.Connected)
        {
            _manualDisconnect = true;
            await _client.DisconnectAsync();
            return;
        }

        _manualDisconnect = false;
        await ConnectAttemptAsync(interactive);
    }

    private async Task<bool> ConnectAttemptAsync(bool interactive)
    {
        var host = HostBox.Text.Trim();
        if (host.Length == 0)
        {
            SetStatus("Вкажіть IP або ім'я сервера");
            return false;
        }

        var port = TryParsePort();
        if (port == null)
        {
            SetStatus("Некоректний порт (1–65535)");
            return false;
        }

        ConnectBtn.IsEnabled = false;
        SetStatus("підключення…");
        try
        {
            using var connectCts = new CancellationTokenSource(TimeSpan.FromSeconds(5));
            await _client.ConnectAsync($"http://{host}:{port}", connectCts.Token);
            HostBox.Text = host;
            PortBox.Text = port.Value.ToString();
            var initialState = _client.Hello?.State;
            if (initialState != null)
                ApplySpanTopology(initialState);
            var appliedServerSettings = initialState != null &&
                                        ApplyServerReceiverSettings(initialState);
            if (initialState != null && (initialState.State == "listening" || initialState.State == "recording"))
                SyncTuningFromState(initialState, force: true, sendBandwidth: false);
            _serverWasListening = initialState?.State == "listening";
            SaveSettings();
            var device = _client.Hello?.Device;
            var tunerInfo = device != null && !string.IsNullOrWhiteSpace(device.Tuner)
                ? string.Format(CultureInfo.InvariantCulture, ", {0}, до {1:0.#} MS/s", device.Tuner,
                    Math.Max(device.MaxSampleRate, device.SampleRate) / 1e6)
                : "";
            SetStatus($"Підключено до {device?.Name} ({device?.Driver}{tunerInfo})");
            UpdateSpanChoices(_preferredSpanHz);
            ApplyServerGain(device?.GainDb);
            if (!appliedServerSettings)
                await SendSpectrumSettingsAsync();
            // A fresh WebSocket defaults to streaming; re-apply our tab state.
            _spectrumSubscribed = null;
            UpdateSpectrumSubscription();
            await LoadSignalsAsync();
            _ = SyncAsync(silent: true);
            return true;
        }
        catch (Exception ex)
        {
            SetStatus("Сервер недоступний: " + ex.Message);
            if (interactive)
            {
                MessageBox.Show(this, ex.Message, "Не вдалось підключитись",
                    MessageBoxButton.OK, MessageBoxImage.Warning);
            }
            else
            {
                _ = AutoReconnectAsync();
            }
            return false;
        }
        finally
        {
            ConnectBtn.IsEnabled = true;
        }
    }

    private void OnConnectionChanged(bool online)
    {
        // May be raised from the WebSocket receive thread or from a
        // disconnect attempt.  Marshal everything to the UI thread so
        // AutoReconnectAsync is always started and UI controls are only
        // touched by their owning thread.
        Dispatcher.BeginInvoke(new Action(() =>
        {
            ConnDot.Fill = online ? Green : Red;
            ConnText.Text = online ? "online" : "offline";
            ConnectBtn.Content = online ? "Відключитись" : "Підключитись";

            OnIqConnectionChanged(online);
            OnSystemConnectionChanged(online);
            if (!online)
                UpdateUvdTab(null);

            if (!online)
            {
                FinishRecording(null, partial: true);
                if (!_manualDisconnect)
                {
                    SetStatus("Зв'язок із сервером втрачено — перепідключення через 5 с…");
                    _ = AutoReconnectAsync();
                }
            }
        }));
    }

    private async Task AutoReconnectAsync()
    {
        if (_reconnecting) return;
        _reconnecting = true;

        try
        {
            while (!_client.Connected && !_manualDisconnect)
            {
                await Task.Delay(TimeSpan.FromSeconds(5));
                if (_client.Connected || _manualDisconnect) break;

                try
                {
                    SetStatus("Сервер недоступний — спроба перепідключення…");
                    // InvokeAsync returns Task<Task<bool>> because the lambda
                    // returns the async Task<bool>. Await the inner task too,
                    // otherwise reconnect attempts overlap and can stall
                    // after the server comes back.
                    var attempt = await Dispatcher.InvokeAsync(
                        () => ConnectAttemptAsync(false));
                    if (attempt != null) await attempt;
                }
                catch { /* keep trying */ }
            }
        }
        finally
        {
            _reconnecting = false;
        }
    }

    private async Task LoadSignalsAsync()
    {
        try
        {
            var items = await _client.GetRecordingsAsync(0);
            _ = Dispatcher.BeginInvoke(new Action(() =>
            {
                _signals.Clear();
                foreach (var rec in items.Take(50))
                    _signals.Add(new SignalRow { Rec = rec });
            }));
        }
        catch (Exception ex)
        {
            SetStatus("Не вдалось завантажити список: " + ex.Message);
        }
    }

    /* ------------------------------------------------------------------ */
    /* live state                                                          */
    /* ------------------------------------------------------------------ */
    private void OnState(StateMsg state)
    {
        Dispatcher.BeginInvoke(new Action(() =>
        {
            _serverState = state.State;
            StateBadge.Text = state.State;
            StateBadge.Foreground = state.State switch
            {
                "scanning" => Green,
                "recording" => Orange,
                "listening" => Blue,
                "error" => Red,
                _ => Muted,
            };

            // Scan tile + active wideband channels (candidates / recordings):
            // repaint overlays and the info strip right away — they can change
            // between spectrum frames (new candidate, recording started, idle).
            _scanTile = state.ScanTile;
            _activeChannels = state.ActiveChannels ?? new List<ActiveChannel>();
            UpdateScanOverlay();

            // Multi-SDR panorama changes shape when receivers are plugged or
            // unplugged, when the user picks a span/overlap, or when overlap
            // is changed from another client. Remember the latest topology
            // (devices, overlap, span choices) and rebuild the "Огляд" menu
            // only when it actually changed.
            if (string.Equals(_client.Hello?.Device.Driver, "multi", StringComparison.OrdinalIgnoreCase))
            {
                var topologyChanged = ApplySpanTopology(state);
                if (topologyChanged && state.SampleRate is int newSr && newSr >= 240_000)
                {
                    _preferredSpanHz = newSr;
                    UpdateSpanChoices(newSr);
                    _spectrumSpan = _spanHz;
                }
            }

            UpdateDevicesTab(state);
            if (state.Uvd != null)
                UpdateUvdTab(state.Uvd);
            ApplyRfGainRange(state);
            if (state.Device != null)
                SyncServerGain(state.Device.GainDb);
            FreqText.Text = state.Freq > 0 ? $"{state.Freq / 1e6:0.0000} MHz" : "—";
            ModeText.Text = state.Mode.ToUpperInvariant();

            var idleState = state.State is "idle" or "error";
            var snr = idleState ? 0.0 : state.Snr;
            RssiText.Text = idleState ? "—" : $"{state.Rssi:0.0} dBFS";
            RssiBar.Value = idleState ? RssiBar.Minimum
                : Math.Clamp(state.Rssi, RssiBar.Minimum, RssiBar.Maximum);
            SnrBar.Value = Math.Clamp(snr, SnrBar.Minimum, SnrBar.Maximum);
            SnrText.Text = idleState ? "—" : $"{snr:0.0} dB";
            DecoderText.Text = FormatDecoderStatus(state);
            UpdateSpectrumSignal(state.Rssi, snr, state.State);
            if (state.SquelchDb is double stateSquelch && stateSquelch > 0)
                ApplySquelchFromState(stateSquelch);
            else
                UpdateThresholdOverlay();
            if (state.WidebandScanChannels is int stateWbChannels && WidebandChannelsBox != null &&
                !WidebandChannelsBox.IsKeyboardFocusWithin)
            {
                WidebandChannelsBox.Text = Math.Clamp(stateWbChannels, 1, 32)
                    .ToString(CultureInfo.InvariantCulture);
            }
            if (state.WidebandTilePercent is double stateWbTile && WidebandTileBox != null)
            {
                var tileText = FormatWidebandTilePercent(stateWbTile);
                if (WidebandTileBox.Text == tileText)
                {
                    // The box already matches the server (applied or untouched).
                    _widebandTileSyncedText = tileText;
                }
                else if (!WidebandTileBox.IsKeyboardFocusWithin &&
                         WidebandTileBox.Text == _widebandTileSyncedText)
                {
                    // No unapplied edits in the box: mirror the server value.
                    _widebandTileSyncedText = tileText;
                    WidebandTileBox.Text = tileText;
                }
                // Otherwise the box holds edits the user has not applied yet; keep
                // them so a state push that arrives while the «Застосувати» button
                // takes keyboard focus cannot silently discard the typed value.
            }
            if (state.WidebandNearestPeak is bool stateNearest &&
                WidebandNearestPeakBox != null && !_widebandNearestDirty)
            {
                WidebandNearestPeakBox.IsChecked = stateNearest;
            }

            if (state.ManualRecord != _manualRecording)
            {
                _manualRecording = state.ManualRecord;
                ApplyRecordButton();
            }

            // The server sent an error (e.g. "no receivers connected" while
            // both dongles were out), then recovered. Once a normal state
            // arrives again, replace the stale bottom-line error instead of
            // leaving it there while audio/waterfall already work.
            if (_serverErrorStatus && state.State != "error")
            {
                _serverErrorStatus = false;
                var freqText = state.Freq > 0
                    ? string.Format(CultureInfo.InvariantCulture, " · {0:0.0000} МГц", state.Freq / 1e6)
                    : "";
                SetStatus($"Стан: {state.State}{freqText}");
            }

            if (state.State == "listening")
            {
                if (!_serverWasListening)
                    SyncTuningFromState(state);
                _serverWasListening = true;
            }
            else
            {
                _serverWasListening = false;
            }
        }));
    }

    private static string FormatDecoderStatus(StateMsg state)
    {
        if (state.Mode is not ("p25" or "dmr" or "nxdn" or "nxdn96"))
            return "";
        var d = state.Decoder;
        if (d is null)
            return "Декодер: немає даних від сервера (потрібен оновлений сервер)";
        var mode = state.Mode.ToUpperInvariant();
        if (!d.Available)
            return $"Декодер {mode}: DSD-FME не знайдено на сервері — цифровий звук недоступний";
        if (!d.Running)
            return $"Декодер {mode}: запуск…";
        var parts = new List<string>
        {
            $"Декодер {mode}",
            d.Sync ? "синхронізація ✓" : "очікування сигналу",
        };
        if (d.Trunking) parts.Add("транкинг");
        if (!string.IsNullOrEmpty(d.Nac)) parts.Add($"NAC {d.Nac}");
        if (d.Ran is int ran) parts.Add($"RAN {ran}");
        if (d.Cc is int cc) parts.Add($"CC {cc}");
        if (d.Tg is int tg) parts.Add($"TG {tg}");
        if (d.Src is int src) parts.Add($"SRC {src}");
        return string.Join(" · ", parts);
    }

    private void OnProfile(ScanProfile profile)
    {
        Dispatcher.BeginInvoke(new Action(() =>
        {
            _ignoredFreqs = new HashSet<long>(profile.IgnoredFreqs ?? new List<long>());
            Entries.Clear();
            foreach (var entry in profile.Entries)
                Entries.Add(ScanEntryVm.FromDto(entry));

            SquelchBox.Text = profile.SquelchDb.ToString(CultureInfo.InvariantCulture);
            _squelchDb = Math.Clamp(profile.SquelchDb, 0.0, 60.0);
            UpdateThresholdOverlay();
            MinBox.Text = profile.MinSignalMs.ToString(CultureInfo.InvariantCulture);
            HangBox.Text = profile.HangMs.ToString(CultureInfo.InvariantCulture);
            MaxRecordBox.Text = profile.MaxRecordSeconds.ToString(CultureInfo.InvariantCulture);
            ProfileStatus.Text = $"профіль «{profile.Name}», точок: {profile.Entries.Count}";
            UpdateIgnoredFreqsButton();
            UpdateIgnoreFreqButton();
        }));
    }

    private void UpdateIgnoredFreqsButton()
    {
        if (IgnoredFreqsTopBtn != null)
        {
            IgnoredFreqsTopBtn.Content = _ignoredFreqs.Count > 0
                ? $"Пропущені частоти ({_ignoredFreqs.Count})…"
                : "Пропущені частоти…";
        }
    }

    private void OnRecordFilter(
        RecordFilter filter,
        Dictionary<string, RecordFilter> builtins,
        Dictionary<string, RecordFilter> presets)
    {
        Dispatcher.BeginInvoke(new Action(() =>
        {
            _recordFilter = filter ?? new RecordFilter();
            _recordFilterBuiltins = builtins ?? new Dictionary<string, RecordFilter>();
            _recordFilterPresets = presets ?? new Dictionary<string, RecordFilter>();
        }));
    }

    private void RecordFilter_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new RecordFilterDialog(
            _recordFilter,
            _recordFilterBuiltins,
            _recordFilterPresets,
            payload => SendSafe(payload),
            this);
        dialog.ShowDialog();
        if (dialog.AppliedFilter != null)
        {
            _recordFilter = dialog.AppliedFilter;
            SetStatus("Фільтр запису застосовано");
        }
        if (dialog.LatestPresets != null)
            _recordFilterPresets = dialog.LatestPresets;
    }

    private async void IgnoredFreqs_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new IgnoredFreqsDialog(_ignoredFreqs, this);
        if (dialog.ShowDialog() != true) return;
        var after = new HashSet<long>(dialog.ResultFreqs);
        var toAdd = after.Where(freq => !_ignoredFreqs.Contains(freq)).OrderBy(freq => freq).ToList();
        var toRemove = _ignoredFreqs.Where(freq => !after.Contains(freq)).OrderBy(freq => freq).ToList();
        foreach (var freq in toAdd)
            await SendSafe(new { type = "ignore_freq", freq, ignored = true });
        foreach (var freq in toRemove)
            await SendSafe(new { type = "ignore_freq", freq, ignored = false });
        _ignoredFreqs = after;
        UpdateIgnoredFreqsButton();
        UpdateIgnoreFreqButton();
        if (_client.Connected)
            SetStatus($"Пропущені частоти для запису: {_ignoredFreqs.Count}");
    }

    private void SignalsList_SelectionChanged(object sender, SelectionChangedEventArgs e) =>
        UpdateIgnoreFreqButton();

    private void UpdateIgnoreFreqButton()
    {
        if (IgnoreFreqBtn == null) return;
        if (SignalsList?.SelectedItem is SignalRow row)
        {
            var ignored = _ignoredFreqs.Contains(row.Rec.Freq);
            IgnoreFreqBtn.IsEnabled = true;
            IgnoreFreqBtn.Content = ignored ? "Знову записувати" : "Не записувати частоту";
        }
        else
        {
            IgnoreFreqBtn.IsEnabled = false;
            IgnoreFreqBtn.Content = "Не записувати частоту";
        }
    }

    private async void IgnoreSignalFreq_Click(object sender, RoutedEventArgs e)
    {
        if (SignalsList.SelectedItem is not SignalRow row)
        {
            SetStatus("Виберіть запис у списку сервера");
            return;
        }
        var freq = row.Rec.Freq;
        var ignored = !_ignoredFreqs.Contains(freq);
        await SendSafe(new { type = "ignore_freq", freq, ignored });
        if (ignored) _ignoredFreqs.Add(freq);
        else _ignoredFreqs.Remove(freq);
        UpdateIgnoredFreqsButton();
        UpdateIgnoreFreqButton();
        SetStatus(ignored
            ? $"Частоту {freq / 1e6:0.0000} МГц пропущено для запису (сканування лишається)"
            : $"Частоту {freq / 1e6:0.0000} МГц знову записуємо");
    }

    /// <summary>Stores the latest multi-SDR topology; returns true if the
    /// span menu has to be rebuilt.</summary>
    private bool ApplySpanTopology(StateMsg state)
    {
        var devices = state.Devices ?? new List<SdrDevice>();
        var connected = devices
            .Where(d => d.Connected)
            .OrderBy(d => d.Id, StringComparer.Ordinal)
            .Select(d => $"{d.Id}:{d.Driver}:{d.WorkRole}:{d.SampleRate}:{d.MaxSampleRate}");
        var choices = (state.SpanChoices ?? new List<SpanChoice>())
            .OrderBy(c => c.Percent)
            .Select(c => $"{c.Percent:0.##}:{c.SpanHz}");
        var key = $"{state.SampleRate}|{state.MultiOverlapPercent}|{string.Join(",", connected)}|{string.Join(",", choices)}";
        var changed = key != _spanTopologyKey;
        _spanTopologyKey = key;
        _stateDevices = devices;
        _stateSpanChoices = state.SpanChoices ?? new List<SpanChoice>();
        _panoramaSlices = state.PanoramaSlices ?? new List<PanoramaSlice>();
        _multiOverlapPercent = state.MultiOverlapPercent ?? _multiOverlapPercent;
        _connectedDevices = state.ConnectedDevices ?? devices.Count(d => d.Connected);
        UpdatePanoramaSliceBar();
        return changed;
    }

    private void SetStatus(string text)
    {
        // A normal status replaces a previous server error/warning; only
        // "! ..." messages keep the error marker active.
        if (!text.StartsWith("!", StringComparison.Ordinal))
            _serverErrorStatus = false;
        if (Dispatcher.CheckAccess())
            StatusText.Text = text;
        else
            Dispatcher.BeginInvoke(new Action(() => StatusText.Text = text));
    }

    /* ------------------------------------------------------------------ */
    /* audio + recording                                                   */
    /* ------------------------------------------------------------------ */
    private void OnAudio(AudioMeta meta, byte[] pcm)
    {
        lock (_recLock)
        {
            if (_writer != null && _recId == meta.RecId)
                _writer.Write(pcm, 0, pcm.Length);
        }

        // During frequency scanning only the dedicated VFO stream ("live")
        // belongs on the speakers; scanner recordings must not leak into it.
        if (_live && (meta.RecId == "live" || _serverState == "listening"))
        {
            var livePcm = FilterLivePcm(pcm);
            if (livePcm.Length > 0) _audio.AddLive(livePcm);
        }
    }

    private void OnSignalStarted(RecordingInfo rec)
    {
        Dispatcher.BeginInvoke(new Action(() =>
        {
            var row = _signals.FirstOrDefault(item => item.Rec.Id == rec.Id);
            if (row != null)
            {
                row.Rec = rec;
            }
            else
            {
                _signals.Insert(0, new SignalRow { Rec = rec });
                while (_signals.Count > 100)
                    _signals.RemoveAt(_signals.Count - 1);
            }
            UpdateActiveSignalRows();
        }));

        // Wideband channels have no per-channel live audio stream: the server
        // records them itself, so never create an empty local mirror file.
        if (rec.Wideband) return;

        lock (_recLock)
        {
            if (_writer != null)
            {
                try { _writer.Dispose(); } catch { }
                _writer = null;
            }

            try
            {
                var path = _store.NewPath(rec.StartedAt, rec.Freq, rec.Name);
                Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                _writer = new WaveFileWriter(path, new WaveFormat(16000, 16, 1));
                _recId = rec.Id;
                _recPath = path;
                _recInfo = rec;
            }
            catch (Exception ex)
            {
                SetStatus("Запис не стартував: " + ex.Message);
            }
        }
    }

    private void OnSignalEnded(RecordingInfo rec)
    {
        FinishRecording(rec, partial: false);
        _ = AutoDownloadAsync(rec);
        Dispatcher.BeginInvoke(new Action(() =>
        {
            var row = _signals.FirstOrDefault(item => item.Rec.Id == rec.Id);
            if (row != null)
            {
                row.Rec = rec;
            }
            else
            {
                _signals.Insert(0, new SignalRow { Rec = rec });
                while (_signals.Count > 100)
                    _signals.RemoveAt(_signals.Count - 1);
            }
            UpdateActiveSignalRows();
        }));
    }

    private void UpdateActiveSignalRows()
    {
        var now = DateTime.UtcNow;
        foreach (var row in _signals)
        {
            var rec = row.Rec;
            if (rec.EndedAt != null) continue;
            var elapsed = (now - rec.StartedAt.ToUniversalTime()).TotalMilliseconds;
            if (!double.IsFinite(elapsed) || elapsed < 0) elapsed = 0;
            var duration = (int)Math.Min(int.MaxValue, Math.Round(elapsed));
            if (duration == rec.DurationMs) continue;
            rec.DurationMs = duration;
            row.RefreshDisplay();
        }
    }

    private void OnSignalDiscarded(string id)
    {
        Dispatcher.BeginInvoke(new Action(() =>
        {
            var row = _signals.FirstOrDefault(item => item.Rec.Id == id);
            if (row != null) _signals.Remove(row);
        }));

        lock (_recLock)
        {
            string? path = null;
            if (_writer != null && _recId == id)
            {
                try { _writer.Dispose(); } catch { }
                _writer = null;
                _recId = null;
                _recInfo = null;
                path = _recPath;
                _recPath = null;
            }

            if (path != null)
            {
                try { File.Delete(path); } catch { }
            }
        }
    }

    private void FinishRecording(RecordingInfo? rec, bool partial)
    {
        LocalRecording? entry = null;

        lock (_recLock)
        {
            if (_writer == null) return;
            if (rec != null && _recId != rec.Id) return;

            try { _writer.Dispose(); } catch { }
            _writer = null;

            var info = rec ?? _recInfo;
            var id = _recId ?? info?.Id;
            var path = _recPath;
            _recId = null;
            _recPath = null;
            _recInfo = null;

            if (info == null || id == null) return;

            if (path == null || !File.Exists(path))
                path = _store.Find(id)?.Path;
            if (path == null || !File.Exists(path)) return;

            var size = new FileInfo(path).Length;
            if (size <= 1024)
            {
                // Header-only file: the audio did not match this recording id
                // (or the client joined too late).  Drop it so that sync can
                // download the complete copy from the server.
                try { File.Delete(path); } catch { }
                return;
            }

            entry = new LocalRecording
            {
                Id = id,
                Freq = info.Freq,
                Mode = info.Mode,
                Name = info.Name,
                StartedAt = info.StartedAt,
                DurationMs = partial ? (int)((size - 44) / 32) : info.DurationMs,
                Path = path,
                Source = partial ? "local-partial" : "local",
            };
        }

        if (entry != null)
        {
            _store.Add(entry);
            Dispatcher.BeginInvoke(new Action(RefreshLocal));
        }
    }

    // A finished server-side recording (wideband channels never stream live
    // audio, and a client may have joined late) is pulled into the local
    // archive automatically instead of waiting for the manual Sync button.
    private async Task AutoDownloadAsync(RecordingInfo rec)
    {
        if (string.IsNullOrWhiteSpace(rec.Id) || !_client.Connected) return;
        lock (_recLock)
        {
            if (_store.Has(rec.Id) || !_autoDownloading.Add(rec.Id)) return;
        }
        try
        {
            var data = await _client.DownloadAsync(rec.Id);
            if (data == null || data.Length <= 1024) return;
            lock (_recLock)
            {
                if (_store.Has(rec.Id)) return;
                var path = _store.NewPath(rec.StartedAt, rec.Freq, rec.Name);
                Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                File.WriteAllBytes(path, data);
                _store.Add(new LocalRecording
                {
                    Id = rec.Id,
                    Freq = rec.Freq,
                    Mode = rec.Mode,
                    Name = rec.Name,
                    StartedAt = rec.StartedAt,
                    DurationMs = rec.DurationMs,
                    Path = path,
                    Source = "server",
                });
            }
            _ = Dispatcher.BeginInvoke(new Action(RefreshLocal));
        }
        catch
        {
            // The manual Sync button remains available as a fallback.
        }
        finally
        {
            lock (_recLock)
                _autoDownloading.Remove(rec.Id);
        }
    }

    private void RefreshLocal()
    {
        _store.Reconcile();
        var items = _store.All();
        // Keep the user's selection on the same recording.  New server
        // recordings arrive every few seconds and used to trigger
        // _local.Clear(), which dropped the highlight (and focus) while the
        // mouse was already on the way to the "Відтворити" button.
        var selectedId = (LocalList.SelectedItem as LocalRow)?.Rec.Id;
        var rowsById = new Dictionary<string, LocalRow>(StringComparer.Ordinal);
        foreach (var row in _local)
            rowsById[row.Rec.Id] = row;
        var keep = new HashSet<string>(items.Select(r => r.Id), StringComparer.Ordinal);
        for (var i = _local.Count - 1; i >= 0; i--)
        {
            if (!keep.Contains(_local[i].Rec.Id))
            {
                rowsById.Remove(_local[i].Rec.Id);
                _local.RemoveAt(i);
            }
        }
        for (var i = 0; i < items.Count; i++)
        {
            var rec = items[i];
            if (!rowsById.TryGetValue(rec.Id, out var row))
            {
                row = new LocalRow { Rec = rec };
                rowsById[rec.Id] = row;
                _local.Insert(i, row);
                continue;
            }
            var at = _local.IndexOf(row);
            if (at != i) _local.Move(at, i);
        }
        while (_local.Count > items.Count)
            _local.RemoveAt(_local.Count - 1);

        if (selectedId != null &&
            (LocalList.SelectedItem as LocalRow)?.Rec.Id != selectedId)
        {
            var row = _local.FirstOrDefault(r => r.Rec.Id == selectedId);
            if (row != null) LocalList.SelectedItem = row;
        }
    }

    /* ------------------------------------------------------------------ */
    /* scanner buttons                                                     */
    /* ------------------------------------------------------------------ */
    private async void Start_Click(object sender, RoutedEventArgs e) => await SendSafe(new { type = "start" });

    private async void Stop_Click(object sender, RoutedEventArgs e)
    {
        // Only stop the frequency scanner.  The server keeps the receiver open
        // and continues streaming spectrum frames, so the waterfall keeps
        // scrolling; manual Live/listening audio is left untouched as well.
        await SendSafe(new { type = "stop_scan" });
    }

    private void SetLive(bool live)
    {
        _live = live;
        if (_live) _audio.StartLive();
        else _audio.StopLive();
        UpdatePauseButtons();

        var content = _live ? "🔊  Live" : "🔇  Live";
        var background = _live ? Green : (Brush)FindResource("Card2");
        if (LiveBtn != null)
        {
            LiveBtn.Content = content;
            LiveBtn.Background = background;
        }
        if (SpecLiveBtn != null)
        {
            SpecLiveBtn.Content = content;
            SpecLiveBtn.Background = background;
        }
    }

    private void Live_Click(object sender, RoutedEventArgs e) => SetLive(!_live);

    private async void Tune_Click(object sender, RoutedEventArgs e)
    {
        if (!TryParseDouble(TuneFreq.Text, out var mhz) || mhz <= 0)
        {
            SetStatus("Некоректна частота");
            return;
        }

        var mode = TuneMode.SelectedItem as string ?? "nfm";
        await TuneManualAsync(mhz, mode);
    }

    private async void Record_Click(object sender, RoutedEventArgs e)
    {
        _manualRecording = !_manualRecording;
        ApplyRecordButton();
        await SendSafe(new { type = "record", on = _manualRecording });
    }

    private async void TuneDown_Click(object sender, RoutedEventArgs e) => await StepTune(-1);

    private async void TuneUp_Click(object sender, RoutedEventArgs e) => await StepTune(+1);

    private async void Window_PreviewKeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Left && e.Key != Key.Right && e.Key != Key.Up && e.Key != Key.Down) return;
        if (e.KeyboardDevice.Modifiers != ModifierKeys.None) return;

        // Let text fields, the mode combo, lists and sliders keep their normal
        // arrow behaviour; anywhere else the arrows tune the receiver.
        var focused = Keyboard.FocusedElement;
        if (focused is TextBox box)
        {
            // Up/Down inside the frequency fields is handled by their own
            // KeyDown handler (it knows which tab's frequency box has focus).
            if (e.Key is Key.Up or Key.Down) return;
            if (!ReferenceEquals(box, TuneFreq)) return;
        }
        if (focused is ComboBox or ListBox or ListView or DataGrid or Slider) return;

        e.Handled = true;
        await StepTune(e.Key is Key.Right or Key.Up ? +1 : -1);
    }

    private async Task StepTune(int direction) => await StepTuneBoxAsync(TuneFreq, direction);

    private double CurrentStepKhz()
    {
        if (StepBox != null && TryParseDouble(StepBox.Text, out var step) && step > 0) return step;
        if (SpecStepBox != null && TryParseDouble(SpecStepBox.Text, out step) && step > 0) return step;
        return 5.0;
    }

    private async Task StepTuneBoxAsync(TextBox box, int direction)
    {
        if (!TryParseDouble(box.Text, out var mhz) || mhz <= 0)
        {
            var other = ReferenceEquals(box, TuneFreq) ? SpecFreqBox : TuneFreq;
            if (other == null || !TryParseDouble(other.Text, out mhz) || mhz <= 0)
            {
                SetStatus("Некоректна частота");
                return;
            }
        }

        var stepKhz = CurrentStepKhz();
        mhz += direction * stepKhz / 1000.0;
        if (mhz < 0.1) mhz = 0.1;
        if (mhz > 9000.0) mhz = 9000.0;

        var onSpectrum = ReferenceEquals(box, SpecFreqBox);
        var mode = onSpectrum
            ? (SpecModeBox.SelectedItem as string ?? TuneMode.SelectedItem as string ?? "nfm")
            : (TuneMode.SelectedItem as string ?? "nfm");
        await TuneManualAsync(mhz, mode);
    }

    private void StepBox_TextChanged(object sender, TextChangedEventArgs e)
    {
        if (_syncingStep || StepBox == null || SpecStepBox == null) return;
        if (sender is not TextBox source) return;
        var target = ReferenceEquals(source, StepBox) ? SpecStepBox : StepBox;
        if (ReferenceEquals(target, source) || target.Text == source.Text) return;
        _syncingStep = true;
        try
        {
            target.Text = source.Text;
        }
        finally
        {
            _syncingStep = false;
        }
        if (TryParseDouble(source.Text, out var step) && step > 0) SaveSettings();
    }

    private void ApplyRecordButton()
    {
        RecordBtn.Content = _manualRecording ? "■  Стоп запису" : "●  Запис";
        RecordBtn.Background = _manualRecording ? Red : (Brush)FindResource("Card2");
    }

    private async Task SendSafe(object payload)
    {
        try
        {
            await _client.SendAsync(payload);
        }
        catch (Exception ex)
        {
            SetStatus("Не надіслано: " + ex.Message);
        }
    }

    /* ------------------------------------------------------------------ */
    /* profile                                                             */
    /* ------------------------------------------------------------------ */
    private void AddFreq_Click(object sender, RoutedEventArgs e) =>
        Entries.Add(new ScanEntryVm { Kind = "freq", FreqMhz = 145.5, Mode = "nfm" });

    private void AddRange_Click(object sender, RoutedEventArgs e) =>
        Entries.Add(new ScanEntryVm
        {
            Kind = "range", StartMhz = 144.0, EndMhz = 146.0, StepKhz = 12.5, Mode = "nfm",
        });

    private void DeleteEntry_Click(object sender, RoutedEventArgs e)
    {
        if (sender is FrameworkElement { Tag: ScanEntryVm vm })
            Entries.Remove(vm);
    }

    private void ImportProScan_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog
        {
            Title = "Імпорт списку ProScan",
            Filter = ProScanList.ImportFilter,
        };
        if (dialog.ShowDialog(this) != true) return;

        try
        {
            var channels = ProScanList.Import(dialog.FileName);

            var added = 0;
            var duplicate = 0;
            foreach (var channel in channels)
            {
                if (CoversFrequency(channel.FrequencyHz))
                {
                    duplicate++;
                    continue;
                }

                Entries.Add(new ScanEntryVm
                {
                    Kind = "freq",
                    FreqMhz = channel.FrequencyHz / 1e6,
                    Mode = ProScanList.GuessMode(channel.FrequencyHz),
                    Name = channel.Name,
                    Enabled = !channel.Avoid,
                });
                added++;
            }

            ProScanStatus.Text = duplicate > 0
                ? $"додано {added}, уже є {duplicate}"
                : $"додано {added}";
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, ex.Message, "Імпорт ProScan",
                MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    /// <summary>True when the frequency is already covered by the editor list.</summary>
    private bool CoversFrequency(long hz) =>
        ProScanList.Covers(Entries.Select(entry => new ProScanSourceEntry
        {
            Kind = entry.Kind,
            Freq = entry.Kind == "freq" && entry.FreqMhz.HasValue
                ? (long)Math.Round(entry.FreqMhz.Value * 1e6)
                : null,
            Start = entry.Kind == "range" && entry.StartMhz.HasValue
                ? (long)Math.Round(entry.StartMhz.Value * 1e6)
                : null,
            End = entry.Kind == "range" && entry.EndMhz.HasValue
                ? (long)Math.Round(entry.EndMhz.Value * 1e6)
                : null,
            Step = Math.Max(1000, (long)Math.Round(entry.StepKhz * 1000)),
            Name = entry.Name,
            Enabled = entry.Enabled,
        }), hz);

    private void ClearProfile_Click(object sender, RoutedEventArgs e)
    {
        if (Entries.Count == 0)
        {
            ProScanStatus.Text = "список уже порожній";
            return;
        }

        var answer = MessageBox.Show(
            this,
            $"Видалити всі точки зі списку ({Entries.Count})?",
            "Очистити список",
            MessageBoxButton.YesNo,
            MessageBoxImage.Warning);
        if (answer != MessageBoxResult.Yes) return;

        Entries.Clear();
        ProScanStatus.Text = "список очищено — натисніть «Застосувати»";
    }

    private void ExportProScan_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new SaveFileDialog
        {
            Title = "Експорт списку ProScan",
            Filter = ProScanList.ExportFilter,
            FileName = "sdrscan-proscan.csv",
            DefaultExt = "csv",
            AddExtension = true,
        };
        if (dialog.ShowDialog(this) != true) return;

        try
        {
            var sources = Entries.Select(entry => new ProScanSourceEntry
            {
                Kind = entry.Kind,
                Freq = entry.Kind == "freq" && entry.FreqMhz.HasValue
                    ? (long)Math.Round(entry.FreqMhz.Value * 1e6)
                    : null,
                Start = entry.Kind == "range" && entry.StartMhz.HasValue
                    ? (long)Math.Round(entry.StartMhz.Value * 1e6)
                    : null,
                End = entry.Kind == "range" && entry.EndMhz.HasValue
                    ? (long)Math.Round(entry.EndMhz.Value * 1e6)
                    : null,
                Step = Math.Max(1000, (long)Math.Round(entry.StepKhz * 1000)),
                Name = entry.Name,
                Enabled = entry.Enabled,
            }).ToList();

            var channels = ProScanList.Expand(sources, out var skipped);
            ProScanList.Export(dialog.FileName, "sdrscan", channels, DateTime.Now);

            ProScanStatus.Text = skipped > 0
                ? $"експортовано {channels.Count}, діапазонів пропущено: {skipped}"
                : $"експортовано {channels.Count}";
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, ex.Message, "Експорт ProScan",
                MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private IEnumerable<(string Mode, TextBox Box)> BandwidthFieldBoxes()
    {
        yield return ("nfm", BwNfmBox);
        yield return ("wfm", BwWfmBox);
        yield return ("am", BwAmBox);
        yield return ("usb", BwUsbBox);
        yield return ("lsb", BwLsbBox);
        yield return ("p25", BwP25Box);
        yield return ("dmr", BwDmrBox);
        yield return ("nxdn", BwNxdnBox);
        yield return ("nxdn96", BwNxdn96Box);
    }

    private double DefaultModeBandwidthKhz(string mode) =>
        DefaultBandwidth.TryGetValue(mode, out var khz) && khz > 0 ? khz : 12.5;

    /// <summary>Mirror the per-mode bandwidth map into the Scanner settings fields.</summary>
    private void SyncBandwidthFields()
    {
        if (BwNfmBox == null) return;
        foreach (var (mode, box) in BandwidthFieldBoxes())
        {
            if (box == null || box.IsKeyboardFocusWithin) continue;
            var khz = _bandwidthByMode.TryGetValue(mode, out var saved) && saved > 0
                ? saved
                : DefaultModeBandwidthKhz(mode);
            var text = khz.ToString("0.##", CultureInfo.InvariantCulture);
            if (box.Text != text) box.Text = text;
        }
    }

    private bool ApplyBandwidthFieldsFromEditor()
    {
        if (BwNfmBox == null) return true;
        foreach (var (mode, box) in BandwidthFieldBoxes())
        {
            if (box == null) continue;
            if (!TryParseDouble(box.Text, out var khz) || !double.IsFinite(khz)
                || khz < 0.5 || khz > 250.0)
            {
                var label = mode.ToUpperInvariant();
                ProfileStatus.Text = $"некоректна смуга {label}: 0.5…250 кГц";
                SetStatus($"Некоректна смуга для {label} (0.5…250 кГц)");
                box.Focus();
                box.SelectAll();
                return false;
            }
            _bandwidthByMode[mode] = khz;
        }

        var activeMode = (SpecModeBox?.SelectedItem as string)
                         ?? (TuneMode?.SelectedItem as string) ?? "nfm";
        if (!IsKnownMode(activeMode)) activeMode = "nfm";
        if (_bandwidthByMode.TryGetValue(activeMode, out var activeKhz) && activeKhz > 0)
            _bandwidthHz = (int)Math.Round(activeKhz * 1000.0);
        ApplyModeBandwidth(activeMode);
        SyncBandwidthFields();
        SaveSettings();
        return true;
    }

    private async Task SendAllBandwidthsAsync()
    {
        if (!_client.Connected) return;
        var activeMode = (SpecModeBox?.SelectedItem as string) ?? "nfm";
        var modes = BandwidthFieldBoxes().Select(item => item.Mode)
            .Where(mode => mode != activeMode).ToList();
        if (IsKnownMode(activeMode)) modes.Add(activeMode);
        foreach (var mode in modes)
        {
            if (!_bandwidthByMode.TryGetValue(mode, out var khz) || khz <= 0) continue;
            var hz = Math.Clamp((int)Math.Round(khz * 1000.0), 500, 250_000);
            await SendSafe(new { type = "bandwidth", hz, mode });
        }
    }

    private ScanProfile BuildProfileFromEditor()
    {
        return new ScanProfile
        {
            Name = "default",
            Entries = Entries.Select(entry => entry.ToDto()).ToList(),
            IgnoredFreqs = _ignoredFreqs.OrderBy(freq => freq).ToList(),
            SquelchDb = TryParseDouble(SquelchBox.Text, out var squelch) ? squelch : 8.5,
            MinSignalMs = TryParseDouble(MinBox.Text, out var min) ? (int)min : 400,
            HangMs = TryParseDouble(HangBox.Text, out var hang) ? (int)hang : 1200,
            MaxRecordSeconds = TryParseDouble(MaxRecordBox.Text, out var maxRec) ? (int)maxRec : 0,
        };
    }

    private async Task SendProfileFromEditorAsync(string? status = null)
    {
        var profile = BuildProfileFromEditor();
        if (status != null) ProfileStatus.Text = status;
        await SendSafe(new { type = "profile", profile });
    }

    /// <summary>Same rule as the server: 0 = auto, 5..100 = % of span, rounded to 0.1.</summary>
    private static double NormalizeWidebandTilePercent(double raw)
    {
        if (!double.IsFinite(raw) || raw < 5.0) return 0.0;
        return Math.Round(Math.Min(raw, 100.0), 1, MidpointRounding.AwayFromZero);
    }

    private static string FormatWidebandTilePercent(double value) =>
        NormalizeWidebandTilePercent(value).ToString("0.#", CultureInfo.InvariantCulture);

    private void WidebandNearestPeak_Click(object sender, RoutedEventArgs e)
    {
        _widebandNearestDirty = true;
    }

    private async void ApplyProfile_Click(object sender, RoutedEventArgs e)
    {
        if (!ApplyBandwidthFieldsFromEditor()) return;
        double? tilePercent = null;
        if (WidebandTileBox != null)
        {
            if (!TryParseDouble(WidebandTileBox.Text, out var rawTile) || !double.IsFinite(rawTile))
            {
                ProfileStatus.Text = "некоректна ширина плитки: 0 (авто) або 5…100 %";
                SetStatus("Некоректна ширина плитки ШС (0 — авто або 5…100 %)");
                WidebandTileBox.Focus();
                WidebandTileBox.SelectAll();
                return;
            }
            tilePercent = NormalizeWidebandTilePercent(rawTile);
            WidebandTileBox.Text = FormatWidebandTilePercent(tilePercent.Value);
        }
        await SendProfileFromEditorAsync("надсилаю…");
        await SendAllBandwidthsAsync();
        bool? nearestPeak = WidebandNearestPeakBox != null
            ? WidebandNearestPeakBox.IsChecked == true
            : null;
        if (WidebandChannelsBox != null && TryParseDouble(WidebandChannelsBox.Text, out var wbChannels))
        {
            var value = Math.Clamp((int)Math.Round(wbChannels), 1, 32);
            WidebandChannelsBox.Text = value.ToString(CultureInfo.InvariantCulture);
            if (tilePercent is double tile)
                await SendSafe(new { type = "wideband_config", channels = value, tile_percent = tile, nearest_peak = nearestPeak });
            else
                await SendSafe(new { type = "wideband_config", channels = value, nearest_peak = nearestPeak });
        }
        else if (tilePercent is double tileOnly)
        {
            await SendSafe(new { type = "wideband_config", tile_percent = tileOnly, nearest_peak = nearestPeak });
        }
        else if (nearestPeak is bool nearestOnly && WidebandNearestPeakBox != null)
        {
            await SendSafe(new { type = "wideband_config", nearest_peak = nearestOnly });
        }
        _widebandNearestDirty = false;
        ProfileStatus.Text = "налаштування застосовано";
    }

    private void SettingsToggle_Click(object sender, RoutedEventArgs e)
    {
        var show = SettingsPanel.Visibility != Visibility.Visible;
        SettingsPanel.Visibility = show ? Visibility.Visible : Visibility.Collapsed;
        if (RecordingsPanel != null)
            RecordingsPanel.Visibility = show ? Visibility.Collapsed : Visibility.Visible;
        SettingsToggle.Content = show ? "▾  Налаштування частот" : "▸  Налаштування частот";
    }

    /* ------------------------------------------------------------------ */
    /* recordings                                                          */
    /* ------------------------------------------------------------------ */
    private async void Sync_Click(object sender, RoutedEventArgs e) => await SyncAsync(silent: false);

    private async Task SyncAsync(bool silent)
    {
        if (_syncing || !_client.Connected) return;
        _syncing = true;

        try
        {
            SyncStatus.Text = "синхронізація…";
            var items = await _client.GetRecordingsAsync(0);
            // Deleting server copies is destructive: only do it when the user
            // explicitly clicks "Синхронізувати".  The silent sync that runs
            // on every reconnect (including after a server restart) must only
            // download missing recordings and leave the server copies in place;
            // otherwise every server restart looked like it wiped the list.
            var deleteAfter = !silent && DeleteAfterSyncCheck.IsChecked == true;
            var added = 0;
            var removed = 0;

            foreach (var rec in items)
            {
                var existing = _store.Find(rec.Id);
                var needsDownload = existing == null;
                if (!needsDownload)
                {
                    if (string.IsNullOrWhiteSpace(existing!.Path) || !File.Exists(existing.Path))
                    {
                        needsDownload = true;
                    }
                    else
                    {
                        try
                        {
                            // Files created by the live mirror used to stay at
                            // ~1 KB when the audio id did not match.  Repair
                            // those instead of treating them as synced.
                            if (new FileInfo(existing.Path).Length <= 1024)
                                needsDownload = true;
                        }
                        catch
                        {
                            needsDownload = true;
                        }
                    }
                }

                if (needsDownload)
                {
                    var data = await _client.DownloadAsync(rec.Id);
                    var path = existing != null && !string.IsNullOrWhiteSpace(existing.Path)
                        ? existing.Path
                        : _store.NewPath(rec.StartedAt, rec.Freq, rec.Name);
                    Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                    await File.WriteAllBytesAsync(path, data);

                    _store.Add(new LocalRecording
                    {
                        Id = rec.Id,
                        Freq = rec.Freq,
                        Mode = rec.Mode,
                        Name = rec.Name,
                        StartedAt = rec.StartedAt,
                        DurationMs = rec.DurationMs,
                        Path = path,
                        Source = "server",
                    });
                    added++;
                }

                if (!deleteAfter) continue;

                try
                {
                    await _client.DeleteRecordingAsync(rec.Id);
                    removed++;

                    var row = _signals.FirstOrDefault(item => item.Rec.Id == rec.Id);
                    if (row != null) _signals.Remove(row);
                }
                catch (Exception ex)
                {
                    SetStatus("не видалено з сервера: " + ex.Message);
                }
            }

            SyncStatus.Text = deleteAfter
                ? $"додано: {added}, видалено з сервера: {removed}"
                : $"додано: {added}";
            RefreshLocal();

            if (!silent)
            {
                MessageBox.Show(this,
                    $"Додано записів: {added}\nВидалено з сервера: {removed}",
                    "Синхронізація", MessageBoxButton.OK, MessageBoxImage.Information);
            }
        }
        catch (Exception ex)
        {
            SyncStatus.Text = "помилка: " + ex.Message;
        }
        finally
        {
            _syncing = false;
        }
    }

    private async void PlaySignal_Click(object sender, RoutedEventArgs e)
    {
        if (SignalsList.SelectedItem is not SignalRow row) return;

        try
        {
            var directory = Path.Combine(Path.GetTempPath(), "sdrscan");
            Directory.CreateDirectory(directory);
            var path = Path.Combine(directory, row.Rec.Id + ".wav");

            if (!File.Exists(path))
                await File.WriteAllBytesAsync(path, await _client.DownloadAsync(row.Rec.Id));

            _audio.PlayFile(path);
            UpdatePauseButtons();
            SetStatus("Відтворення: " + row.Rec.Display);
        }
        catch (Exception ex)
        {
            SetStatus("Відтворення не вдалось: " + ex.Message);
        }
    }

    private async void SaveSignal_Click(object sender, RoutedEventArgs e)
    {
        if (SignalsList.SelectedItem is not SignalRow row) return;

        var dialog = new SaveFileDialog
        {
            Filter = "WAV (*.wav)|*.wav",
            FileName = Names.FileLabel(row.Rec.StartedAt, row.Rec.Freq, row.Rec.Name) + ".wav",
        };
        if (dialog.ShowDialog(this) != true) return;

        try
        {
            await File.WriteAllBytesAsync(dialog.FileName, await _client.DownloadAsync(row.Rec.Id));
            SetStatus("Збережено: " + dialog.FileName);
        }
        catch (Exception ex)
        {
            SetStatus("Збереження не вдалось: " + ex.Message);
        }
    }

    private void PlayLocal_Click(object sender, RoutedEventArgs e)
    {
        if (LocalList.SelectedItem is not LocalRow row) return;
        if (!File.Exists(row.Rec.Path))
        {
            SetStatus("Файл відсутній");
            return;
        }
        try
        {
            _audio.PlayFile(row.Rec.Path);
            UpdatePauseButtons();
            SetStatus("Відтворення: " + row.Rec.Display);
        }
        catch (Exception ex)
        {
            UpdatePauseButtons();
            SetStatus("Відтворення не вдалось: " + ex.Message);
        }
    }

    private void PausePlayback_Click(object sender, RoutedEventArgs e)
    {
        if (!_audio.HasFile) return;
        var paused = _audio.TogglePauseFile();
        UpdatePauseButtons();
        SetStatus(paused ? "Відтворення призупинено" : "Відтворення продовжено");
    }

    private void UpdatePauseButtons()
    {
        var hasFile = _audio.HasFile;
        var paused = _audio.IsFilePaused;
        var content = paused ? "▶  Продовжити" : "⏸  Пауза";
        if (PauseSignalBtn != null)
        {
            PauseSignalBtn.Content = content;
            PauseSignalBtn.IsEnabled = hasFile;
        }
        if (PauseLocalBtn != null)
        {
            PauseLocalBtn.Content = content;
            PauseLocalBtn.IsEnabled = hasFile;
        }
    }

    private void ChooseFolder_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFolderDialog
        {
            Title = "Тека для записів",
            InitialDirectory = _store.DirectoryPath,
        };
        if (dialog.ShowDialog(this) != true) return;

        var dir = dialog.FolderName;
        try
        {
            Directory.CreateDirectory(dir);
            var probe = Path.Combine(dir, ".sdrscan-write-test");
            File.WriteAllText(probe, "ok");
            File.Delete(probe);
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, "Немає доступу до цієї теки:\n" + ex.Message, "SDR Scan",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }

        _store.ChangeDirectory(dir);
        _recordingsDir = dir;
        SaveSettings();
        UpdateFolderLabel();
        SetStatus("Тека записів: " + dir);
    }

    private void UpdateFolderLabel()
    {
        FolderLabel.Text = _store.DirectoryPath;
        FolderLabel.ToolTip = _store.DirectoryPath;
    }

    private void OpenFolder_Click(object sender, RoutedEventArgs e)
    {
        Process.Start(new ProcessStartInfo
        {
            FileName = _store.DirectoryPath,
            UseShellExecute = true,
        });
    }

    private void DeleteLocal_Click(object sender, RoutedEventArgs e)
    {
        if (LocalList.SelectedItem is not LocalRow row) return;

        var answer = MessageBox.Show(this, "Видалити цей запис?", "SDR Scan",
            MessageBoxButton.YesNo, MessageBoxImage.Question);
        if (answer != MessageBoxResult.Yes) return;

        _store.Delete(row.Rec.Id);
        RefreshLocal();
    }

    private void ClearLocal_Click(object sender, RoutedEventArgs e)
    {
        var count = _local.Count;
        if (count == 0)
        {
            SetStatus("Локальних записів немає");
            return;
        }

        var answer = MessageBox.Show(
            this,
            $"Видалити всі локальні записи ({count})?\nФайли буде стерто з диска.",
            "SDR Scan",
            MessageBoxButton.YesNo,
            MessageBoxImage.Warning);
        if (answer != MessageBoxResult.Yes) return;

        _store.ClearAll();
        RefreshLocal();
        SetStatus("Локальні записи очищено");
    }

    /* ------------------------------------------------------------------ */
    /* helpers                                                             */
    /* ------------------------------------------------------------------ */
    private static bool TryParseDouble(string text, out double value)
    {
        text = (text ?? "").Trim().Replace(',', '.');
        return double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out value);
    }

    protected override void OnSourceInitialized(EventArgs e)
    {
        base.OnSourceInitialized(e);
        var handle = new System.Windows.Interop.WindowInteropHelper(this).Handle;
        System.Windows.Interop.HwndSource.FromHwnd(handle)?.AddHook(WindowChromeWndProc);
        var enabled = 1;
        DwmSetWindowAttribute(handle, 20, ref enabled, sizeof(int)); // Win10 1809+
        DwmSetWindowAttribute(handle, 19, ref enabled, sizeof(int)); // older builds
        FitToScreen();
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

    protected override void OnClosed(EventArgs e)
    {
        StopSystemPolling();
        CloseTaskManagerWindow();
        CleanupAnalysis();
        _audio.Dispose();
        _ = _client.DisposeAsync().AsTask();
        base.OnClosed(e);
    }
}
