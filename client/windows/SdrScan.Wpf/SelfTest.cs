// SPDX-License-Identifier: GPL-3.0-or-later
using System.IO;
using System.Reflection;
using System.Windows;
using System.Windows.Controls;

namespace SdrScan.Wpf;

/// <summary>Headless check used by CI / the developer: --selftest http://host:port</summary>
public static class SelfTest
{
    public static async Task RunAsync(string url)
    {
        var log = new List<string>();
        var exitCode = 1;

        try
        {
            await using var client = new SdrClient();

            var audioBytes = 0;
            var signalEnds = 0;

            client.AudioReceived += (_, pcm) => Interlocked.Add(ref audioBytes, pcm.Length);
            client.SignalEnded += _ => Interlocked.Increment(ref signalEnds);
            client.ErrorMessage += message => log.Add("event: " + message);

            await client.ConnectAsync(url);
            log.Add($"hello: server={client.Hello?.Version} device={client.Hello?.Device.Driver}");
            log.Add($"profile: {client.Hello?.Profile.Name} entries={client.Hello?.Profile.Entries.Count}");

            await client.SendAsync(new { type = "start" });
            await Task.Delay(TimeSpan.FromSeconds(9));

            var recordings = await client.GetRecordingsAsync(0);
            log.Add($"audio bytes: {audioBytes}");
            log.Add($"signal_end events: {signalEnds}");
            log.Add($"server recordings: {recordings.Count}");

            exitCode = audioBytes > 0 && recordings.Count > 0 ? 0 : 1;

            await client.SendAsync(new { type = "stop" });
        }
        catch (Exception ex)
        {
            log.Add("fatal: " + ex);
        }

        log.Add(exitCode == 0 ? "SELFTEST OK" : "SELFTEST FAILED");
        await File.WriteAllLinesAsync("selftest.log", log);
        Application.Current.Shutdown(exitCode);
    }

    public static async Task RunUiAsync()
    {
        var log = new List<string>();
        var exitCode = 0;

        try
        {
            var window = new MainWindow();
            window.Show();
            await Task.Delay(1500);
            log.Add("UI OK: " + window.Title);
            window.Close();
        }
        catch (Exception ex)
        {
            exitCode = 2;
            log.Add("UI FAILED: " + ex);
        }

        await File.WriteAllLinesAsync("uicheck.log", log);
        Application.Current.Shutdown(exitCode);
    }

    /// <summary>Developer check for the analysis playback filters: --audiocheck file.wav</summary>
    public static async Task RunAudioCheckAsync(string wavPath)
    {
        var log = new List<string>();
        var exitCode = 1;
        var flags = BindingFlags.NonPublic | BindingFlags.Instance;
        var type = typeof(MainWindow);
        try
        {
            if (string.IsNullOrWhiteSpace(wavPath) || !File.Exists(wavPath))
                throw new FileNotFoundException("wav not found", wavPath);
            var window = new MainWindow();
            window.Show();
            await Task.Delay(300);
            await (Task)type.GetMethod("LoadAnalysisFileAsync", flags)!.Invoke(window, new object[] { wavPath })!;
            await Task.Delay(300);

            // live Spectrum audio filter dropdown: default off, can be switched on
            var liveBox = (ComboBox)window.FindName("SpecAudioFilterBox");
            var liveModeField = type.GetField("_liveFilterMode", flags)!;
            var liveInitial = (string)liveModeField.GetValue(window)!;
            var liveOriginalIndex = liveBox.SelectedIndex;
            var speechIndex = Array.IndexOf(LiveAudioFilter.ModeKeys, "speech");
            liveBox.SelectedIndex = speechIndex;
            await Task.Delay(80);
            var liveSelected = (string)liveModeField.GetValue(window)!;
            var liveTone = new byte[1280];
            for (var i = 0; i < 640; i++)
            {
                var s = (short)Math.Round(12000.0 * Math.Sin(2.0 * Math.PI * 1000.0 * i / 16000.0));
                liveTone[2 * i] = (byte)(s & 0xff);
                liveTone[2 * i + 1] = (byte)((s >> 8) & 0xff);
            }
            var filteredLive = (byte[])type.GetMethod("FilterLivePcm", flags)!
                .Invoke(window, new object[] { liveTone })!;
            log.Add($"live filter default={liveInitial} selected={liveSelected} modes={liveBox.Items.Count} out={filteredLive.Length}");
            var oldCustom = (AudioFilterSettings)type.GetField("_liveCustomSettings", flags)!.GetValue(window)!;
            var customCfg = new AudioFilterSettings
            {
                Preset = "custom", HighpassHz = 180, LowpassHz = 3200, Notch50 = true,
                ToneNotch = true, ToneNotchHz = 2500, Declick = true, Denoise = true,
                DenoiseStrength = 0.7, Agc = true, AgcTargetDb = -18,
                Eq = new double[] { 4, -3, 0, 2, 0, 1, 0, -2, 0, 0 },
            };
            var liveChanges = 0;
            var customDialog = new LiveFilterDialog(customCfg, _ => liveChanges++) { Owner = window };
            customDialog.Resources.MergedDictionaries.Add(window.Resources);
            customDialog.Show();
            await Task.Delay(180);
            var dialogSliders = (Slider[])typeof(LiveFilterDialog)
                .GetField("_eqSliders", BindingFlags.NonPublic | BindingFlags.Instance)!
                .GetValue(customDialog)!;
            dialogSliders[3].Value = 5.0;
            await Task.Delay(90);
            log.Add($"custom dialog title={customDialog.Title} shown={customDialog.IsVisible} liveChanges={liveChanges}");
            customDialog.Close();
            await Task.Delay(80);
            type.GetMethod("ApplyLiveCustomSettings", flags)!.Invoke(window, new object[] { customCfg });
            type.GetMethod("ApplyLiveFilterMode", flags)!.Invoke(window, new object?[] { "custom" });
            var customMode = (string)liveModeField.GetValue(window)!;
            var filteredCustomLive = (byte[])type.GetMethod("FilterLivePcm", flags)!
                .Invoke(window, new object[] { liveTone })!;
            log.Add($"live custom mode={customMode} out={filteredCustomLive.Length}");
            type.GetMethod("ApplyLiveCustomSettings", flags)!.Invoke(window, new object[] { oldCustom });
            type.GetMethod("ApplyLiveFilterMode", flags)!.Invoke(window, new object?[] { liveInitial });
            liveBox.SelectedIndex = liveOriginalIndex;
            await Task.Delay(80);

            short[]? Filtered() => type.GetField("_analysisFilteredPcm", flags)!.GetValue(window) as short[];
            FilterMetrics? Metrics() => type.GetField("_analysisFilterMetrics", flags)!.GetValue(window) as FilterMetrics;

            var first = Filtered();
            var firstMetrics = Metrics();
            log.Add($"loaded samples={first?.Length ?? 0} active={firstMetrics?.Active} clicks={firstMetrics?.Clicks} rmsOut={firstMetrics?.RmsOutDb:F2}");
            if (first == null || first.Length == 0 || firstMetrics == null) throw new InvalidOperationException("filter buffer missing");

            ((CheckBox)window.FindName("AnalysisNotch50Check")).IsChecked = true;
            ((CheckBox)window.FindName("AnalysisDeclickCheck")).IsChecked = true;
            ((CheckBox)window.FindName("AnalysisToneNotchCheck")).IsChecked = true;
            ((CheckBox)window.FindName("AnalysisDenoiseCheck")).IsChecked = true;
            ((CheckBox)window.FindName("AnalysisAgcCheck")).IsChecked = true;
            ((CheckBox)window.FindName("AnalysisNormalizeCheck")).IsChecked = true;
            var eqPanel = (StackPanel)window.FindName("AnalysisEqPanel");
            var firstRow = (StackPanel)eqPanel.Children[0];
            ((Slider)firstRow.Children[1]).Value = 6.0;
            await Task.Delay(900);
            var processed = Metrics();
            log.Add($"filtered active={processed?.Active} clicks={processed?.Clicks} limited={processed?.Limited} rmsOut={processed?.RmsOutDb:F2} peakOut={processed?.PeakOutDb:F2}");

            var bypass = (CheckBox)window.FindName("AnalysisBypassCheck");
            bypass.IsChecked = true;
            await Task.Delay(500);
            var bypassed = Metrics();
            log.Add($"bypass active={bypassed?.Active} rmsOut={bypassed?.RmsOutDb:F2}");
            bypass.IsChecked = false;
            await Task.Delay(500);

            var playBtn = (Button)window.FindName("AnalysisPlayBtn");
            type.GetMethod("AnalysisPlay_Click", flags)!.Invoke(window, new object?[] { playBtn, new RoutedEventArgs() });
            await Task.Delay(450);
            var audioOut = type.GetField("_analysisOut", flags)!.GetValue(window);
            log.Add($"playing={audioOut != null}");

            var loopBtn = (Button)window.FindName("AnalysisLoopBtn");
            var loopField = type.GetField("_analysisLoop", flags)!;
            var loopWasEnabled = (bool)loopField.GetValue(window)!;
            if (!loopWasEnabled)
                type.GetMethod("AnalysisLoop_Click", flags)!.Invoke(window, new object?[] { loopBtn, new RoutedEventArgs() });
            var duration = (double)type.GetField("_analysisDuration", flags)!.GetValue(window)!;
            await Task.Delay((int)(duration * 1000) + 700);
            var loopOut = type.GetField("_analysisOut", flags)!.GetValue(window) as NAudio.Wave.WaveOutEvent;
            var loopPos = (double)type.GetField("_analysisPosSeconds", flags)!.GetValue(window)!;
            log.Add($"loop enabled={loopField.GetValue(window)} playing={loopOut?.PlaybackState == NAudio.Wave.PlaybackState.Playing} pos={loopPos:F2}");
            var loopStillPlaying = loopOut?.PlaybackState == NAudio.Wave.PlaybackState.Playing;
            if (!loopWasEnabled && (bool)loopField.GetValue(window)!)
                type.GetMethod("AnalysisLoop_Click", flags)!.Invoke(window, new object?[] { loopBtn, new RoutedEventArgs() });
            type.GetMethod("AnalysisStop_Click", flags)!.Invoke(window, new object?[] { playBtn, new RoutedEventArgs() });

            type.GetMethod("AnalysisNoiseCapture_Click", flags)!.Invoke(window,
                new object?[] { window.FindName("AnalysisNoiseCaptureBtn"), new RoutedEventArgs() });
            await Task.Delay(700);
            var profile = type.GetField("_capturedNoiseProfile", flags)!.GetValue(window) as double[];
            log.Add($"noise profile bins={profile?.Length ?? 0}");

            var exportPath = Path.Combine(Path.GetTempPath(), "sdrscan_audio_check.wav");
            type.GetMethod("WritePcm16Wav", BindingFlags.NonPublic | BindingFlags.Static)!
                .Invoke(null, new object[] { exportPath, 8000, Filtered()! });
            log.Add($"export exists={File.Exists(exportPath)} bytes={new FileInfo(exportPath).Length}");
            File.Delete(exportPath);

            type.GetMethod("AnalysisFilterReset_Click", flags)!.Invoke(window, new object?[] { null, new RoutedEventArgs() });
            await Task.Delay(600);
            var resetMetrics = Metrics();
            log.Add($"reset active={resetMetrics?.Active} clicks={resetMetrics?.Clicks}");

            exitCode = processed is { Active: true } && bypassed is { Active: false }
                       && profile is { Length: > 0 } && audioOut != null && loopStillPlaying
                       && liveInitial == "off" && liveSelected == "speech" && filteredLive.Length > 0
                       && customMode == "custom" && filteredCustomLive.Length > 0 && liveChanges > 0
                       ? 0 : 2;
            window.Close();
        }
        catch (Exception ex)
        {
            log.Add("fatal: " + ex);
        }

        log.Add(exitCode == 0 ? "AUDIOCHECK OK" : "AUDIOCHECK FAILED");
        await File.WriteAllLinesAsync("audiocheck.log", log);
        Application.Current.Shutdown(exitCode);
    }
}
