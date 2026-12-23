// SPDX-License-Identifier: GPL-3.0-or-later
using System.Runtime.InteropServices;
using System.Windows;

namespace SdrScan.Wpf;

public partial class App : Application
{
    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    protected override void OnStartup(StartupEventArgs e)
    {
        // PER_MONITOR_AWARE_V2: without this Windows bitmap-scales the window
        // at 125/150% and part of it ends up off-screen.
        SetProcessDpiAwarenessContext(new IntPtr(-4));

        base.OnStartup(e);

        if (e.Args.Length > 0 && e.Args[0] == "--selftest")
        {
            ShutdownMode = ShutdownMode.OnExplicitShutdown;
            var url = e.Args.Length > 1 ? e.Args[1] : "http://127.0.0.1:8080";
            _ = SelfTest.RunAsync(url);
            return;
        }

        if (e.Args.Length > 0 && e.Args[0] == "--uicheck")
        {
            ShutdownMode = ShutdownMode.OnExplicitShutdown;
            _ = SelfTest.RunUiAsync();
            return;
        }

        if (e.Args.Length > 0 && e.Args[0] == "--audiocheck")
        {
            ShutdownMode = ShutdownMode.OnExplicitShutdown;
            var wav = e.Args.Length > 1 ? e.Args[1] : "";
            _ = SelfTest.RunAudioCheckAsync(wav);
            return;
        }

        var window = new MainWindow();
        MainWindow = window;
        window.Show();
    }
}
