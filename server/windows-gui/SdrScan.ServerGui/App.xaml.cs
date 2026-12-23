// SPDX-License-Identifier: GPL-3.0-or-later
using System.Runtime.InteropServices;
using System.Windows;

namespace SdrScan.ServerGui;

public partial class App : Application
{
    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    protected override void OnStartup(StartupEventArgs e)
    {
        SetProcessDpiAwarenessContext(new IntPtr(-4));
        base.OnStartup(e);
        var autoStart = e.Args.Length > 0 && e.Args[0] == "--start";
        var window = new MainWindow(autoStart);
        MainWindow = window;
        window.Show();
    }
}
