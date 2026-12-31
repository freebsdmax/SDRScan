// SPDX-License-Identifier: GPL-3.0-or-later
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;

namespace SdrScan.Wpf;

public partial class MainWindow
{
    /* ------------------------------------------------------------------ */
    /* custom title bar: main tabs + window caption buttons                */
    /* ------------------------------------------------------------------ */

    private void TitleTab_Checked(object sender, RoutedEventArgs e)
    {
        // The first radio button is checked while InitializeComponent is still
        // running, before MainTabs exists.
        if (MainTabs == null) return;
        if (ReferenceEquals(sender, TabScanner)) MainTabs.SelectedIndex = 0;
        else if (ReferenceEquals(sender, TabSpectrum)) MainTabs.SelectedIndex = 1;
        else if (ReferenceEquals(sender, TabDevices)) MainTabs.SelectedIndex = 2;
        else if (ReferenceEquals(sender, TabUvd)) MainTabs.SelectedIndex = 3;
        else if (ReferenceEquals(sender, TabAnalysis)) MainTabs.SelectedIndex = 5;
        else if (ReferenceEquals(sender, TabServer)) MainTabs.SelectedIndex = 4;
    }

    private void MainTabs_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        // Selector.SelectionChanged bubbles from nested lists/combos; handle only
        // the main tab control itself.
        if (!ReferenceEquals(e.OriginalSource, MainTabs)) return;
        if (TabScanner == null) return;

        TabScanner.IsChecked = MainTabs.SelectedIndex == 0;
        TabSpectrum.IsChecked = MainTabs.SelectedIndex == 1;
        TabDevices.IsChecked = MainTabs.SelectedIndex == 2;
        TabUvd.IsChecked = MainTabs.SelectedIndex == 3;
        TabAnalysis.IsChecked = MainTabs.SelectedIndex == 5;
        TabServer.IsChecked = MainTabs.SelectedIndex == 4;
        // Pause live spectrum frames while the Spectrum tab is not visible.
        UpdateSpectrumSubscription();
    }

    private void WindowMinimize_Click(object sender, RoutedEventArgs e) =>
        WindowState = WindowState.Minimized;

    private void WindowMaximize_Click(object sender, RoutedEventArgs e) =>
        WindowState = WindowState == WindowState.Maximized ? WindowState.Normal : WindowState.Maximized;

    private void WindowClose_Click(object sender, RoutedEventArgs e) => Close();

    private void Window_StateChanged(object? sender, EventArgs e) => UpdateMaximizeButton();

    private void UpdateMaximizeButton()
    {
        if (MaxBtn == null) return;
        var maximized = WindowState == WindowState.Maximized;
        MaxBtn.Content = maximized ? "\uE923" : "\uE922";
        MaxBtn.ToolTip = maximized ? "Відновити" : "Розгорнути";
    }

    /* ------------------------------------------------------------------ */
    /* keep a WindowStyle=None window inside the monitor work area when    */
    /* maximized (otherwise it covers the taskbar)                         */
    /* ------------------------------------------------------------------ */

    private const int WmGetMinMaxInfo = 0x0024;
    private const uint MonitorDefaultToNearest = 2;

    [StructLayout(LayoutKind.Sequential)]
    private struct NativePoint
    {
        public int X;
        public int Y;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MinMaxInfo
    {
        public NativePoint Reserved;
        public NativePoint MaxSize;
        public NativePoint MaxPosition;
        public NativePoint MinTrackSize;
        public NativePoint MaxTrackSize;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MonitorInfo
    {
        public int Size;
        public NativeRect Monitor;
        public NativeRect Work;
        public uint Flags;
    }

    [DllImport("user32.dll")]
    private static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint flags);

    [DllImport("user32.dll", CharSet = CharSet.Auto)]
    private static extern bool GetMonitorInfo(IntPtr monitor, ref MonitorInfo info);

    private IntPtr WindowChromeWndProc(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled)
    {
        if (msg != WmGetMinMaxInfo) return IntPtr.Zero;

        var monitor = MonitorFromWindow(hwnd, MonitorDefaultToNearest);
        if (monitor == IntPtr.Zero) return IntPtr.Zero;

        var info = new MonitorInfo { Size = Marshal.SizeOf<MonitorInfo>() };
        if (!GetMonitorInfo(monitor, ref info)) return IntPtr.Zero;

        var mmi = Marshal.PtrToStructure<MinMaxInfo>(lParam);
        mmi.MaxPosition.X = info.Work.Left - info.Monitor.Left;
        mmi.MaxPosition.Y = info.Work.Top - info.Monitor.Top;
        mmi.MaxSize.X = info.Work.Right - info.Work.Left;
        mmi.MaxSize.Y = info.Work.Bottom - info.Work.Top;
        Marshal.StructureToPtr(mmi, lParam, false);
        handled = true;
        return IntPtr.Zero;
    }
}
