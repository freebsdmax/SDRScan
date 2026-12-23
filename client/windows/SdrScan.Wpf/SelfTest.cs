// SPDX-License-Identifier: GPL-3.0-or-later
using System.IO;
using System.Windows;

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
}
