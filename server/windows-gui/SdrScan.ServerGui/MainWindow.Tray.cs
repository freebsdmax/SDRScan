// SPDX-License-Identifier: GPL-3.0-or-later
using System.ComponentModel;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shell;

namespace SdrScan.ServerGui;

internal enum CloseChoice
{
    Cancel,
    Tray,
    Exit,
}

/// <summary>Minimise button hides the window to the notification area and the
/// close button asks whether to keep the server running in the tray.</summary>
public partial class MainWindow
{
    private System.Windows.Forms.NotifyIcon? _tray;
    private bool _reallyExiting;
    private bool _trayHintShown;

    private void InitTray()
    {
        if (_tray != null) return;

        var menu = new System.Windows.Forms.ContextMenuStrip();
        var openItem = new System.Windows.Forms.ToolStripMenuItem("Відкрити вікно");
        openItem.Font = new System.Drawing.Font(openItem.Font, System.Drawing.FontStyle.Bold);
        openItem.Click += (_, _) => Dispatcher.BeginInvoke(new Action(RestoreFromTray));
        var startItem = new System.Windows.Forms.ToolStripMenuItem("Запустити сервер");
        startItem.Click += (_, _) => Dispatcher.BeginInvoke(new Action(() =>
        {
            RestoreFromTray();
            StartServer();
        }));
        var stopItem = new System.Windows.Forms.ToolStripMenuItem("Зупинити сервер");
        stopItem.Click += (_, _) => Dispatcher.BeginInvoke(new Action(StopServer));
        var exitItem = new System.Windows.Forms.ToolStripMenuItem("Вийти");
        exitItem.Click += (_, _) => Dispatcher.BeginInvoke(new Action(ExitFromTray));
        menu.Items.Add(openItem);
        menu.Items.Add(new System.Windows.Forms.ToolStripSeparator());
        menu.Items.Add(startItem);
        menu.Items.Add(stopItem);
        menu.Items.Add(new System.Windows.Forms.ToolStripSeparator());
        menu.Items.Add(exitItem);

        System.Drawing.Icon? icon = null;
        try
        {
            var path = Environment.ProcessPath;
            if (!string.IsNullOrEmpty(path))
                icon = System.Drawing.Icon.ExtractAssociatedIcon(path);
        }
        catch
        {
            // fall back to the stock icon
        }

        _tray = new System.Windows.Forms.NotifyIcon
        {
            Icon = icon ?? System.Drawing.SystemIcons.Application,
            Text = "SDR Scan Server",
            ContextMenuStrip = menu,
            Visible = false,
        };
        _tray.DoubleClick += (_, _) => Dispatcher.BeginInvoke(new Action(RestoreFromTray));

        // Windows shutdown/logoff must not be blocked by the tray question.
        if (Application.Current != null)
            Application.Current.SessionEnding += (_, _) => _reallyExiting = true;
    }

    private void HideToTray()
    {
        InitTray();
        Hide();
        ShowInTaskbar = false;
        if (_tray == null) return;
        _tray.Visible = true;
        if (_trayHintShown) return;
        _trayHintShown = true;
        try
        {
            _tray.ShowBalloonTip(2500, "SDR Scan Server",
                "Сервер працює у фоні. Клік по значку — відкрити вікно.",
                System.Windows.Forms.ToolTipIcon.Info);
        }
        catch
        {
            // balloon tips may be disabled by the OS
        }
    }

    private void RestoreFromTray()
    {
        ShowInTaskbar = true;
        Show();
        if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal;
        Activate();
        // briefly toggle Topmost so the window really comes to the front
        Topmost = true;
        Topmost = false;
        Focus();
    }

    private void ExitFromTray()
    {
        _reallyExiting = true;
        if (!IsVisible) RestoreFromTray();
        Close();
    }

    protected override void OnStateChanged(EventArgs e)
    {
        base.OnStateChanged(e);
        if (WindowState == WindowState.Minimized && !_reallyExiting)
            Dispatcher.BeginInvoke(new Action(HideToTray));
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        if (!_reallyExiting)
        {
            var choice = ResolveCloseChoice();
            if (choice == CloseChoice.Cancel)
            {
                e.Cancel = true;
                return;
            }
            if (choice == CloseChoice.Tray)
            {
                e.Cancel = true;
                HideToTray();
                return;
            }
            _reallyExiting = true;
        }

        if (_tray != null)
        {
            _tray.Visible = false;
            _tray.Dispose();
            _tray = null;
        }
        base.OnClosing(e);
    }

    private CloseChoice ResolveCloseChoice()
    {
        if (_closeAction == "tray") return CloseChoice.Tray;
        if (_closeAction == "exit") return CloseChoice.Exit;

        var dialog = new CloseChoiceDialog { Owner = IsVisible ? this : null };
        dialog.ShowDialog();
        if (dialog.Remember && dialog.Choice != CloseChoice.Cancel)
        {
            _closeAction = dialog.Choice == CloseChoice.Tray ? "tray" : "exit";
            try { SaveGuiSettings(); } catch { /* ignore */ }
        }
        return dialog.Choice;
    }
}

/// <summary>Small dark dialog asking what the close button should do.</summary>
internal sealed class CloseChoiceDialog : Window
{
    public CloseChoice Choice { get; private set; } = CloseChoice.Cancel;
    public bool Remember { get; private set; }

    public CloseChoiceDialog()
    {
        Title = "SDR Scan Server";
        Width = 460;
        SizeToContent = SizeToContent.Height;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        WindowStyle = WindowStyle.None;
        ResizeMode = ResizeMode.NoResize;
        ShowInTaskbar = false;
        Background = new SolidColorBrush(Color.FromRgb(0x0B, 0x10, 0x16));
        Foreground = new SolidColorBrush(Color.FromRgb(0xE6, 0xED, 0xF3));
        FontFamily = new FontFamily("Segoe UI");
        FontSize = 13;

        // Dark custom title bar for the dialog, matching the server window.
        WindowChrome.SetWindowChrome(this, new WindowChrome
        {
            CaptionHeight = 38,
            ResizeBorderThickness = new Thickness(0),
            GlassFrameThickness = new Thickness(0),
            CornerRadius = new CornerRadius(0),
            UseAeroCaptionButtons = false,
        });

        var muted = new SolidColorBrush(Color.FromRgb(0x8B, 0x98, 0xA5));
        var titleBar = new Border
        {
            Height = 38,
            Background = new SolidColorBrush(Color.FromRgb(0x14, 0x1C, 0x26)),
            BorderBrush = new SolidColorBrush(Color.FromRgb(0x24, 0x31, 0x3F)),
            BorderThickness = new Thickness(0, 0, 0, 1),
        };
        var titleGrid = new Grid();
        titleGrid.Children.Add(new TextBlock
        {
            Text = "SDR Scan Server",
            FontSize = 12,
            FontWeight = FontWeights.SemiBold,
            Foreground = Foreground,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(14, 0, 50, 0),
        });
        var closeButton = new Button
        {
            Content = "\uE8BB",
            FontFamily = new FontFamily("Segoe MDL2 Assets"),
            FontSize = 10,
            Width = 30,
            Height = 26,
            Padding = new Thickness(0),
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Top,
            Margin = new Thickness(0, 6, 7, 0),
            Focusable = false,
            ToolTip = "Закрити",
        };
        WindowChrome.SetIsHitTestVisibleInChrome(closeButton, true);
        closeButton.Click += (_, _) => Close();
        titleGrid.Children.Add(closeButton);
        titleBar.Child = titleGrid;
        var accent = Color.FromRgb(0x2A, 0xA7, 0x6B);
        var danger = Color.FromRgb(0xFF, 0x5D, 0x5D);

        var root = new StackPanel { Margin = new Thickness(18) };
        root.Children.Add(new TextBlock
        {
            Text = "Закрити програму чи згорнути сервер у трей?",
            FontSize = 15,
            FontWeight = FontWeights.SemiBold,
            TextWrapping = TextWrapping.Wrap,
        });
        root.Children.Add(new TextBlock
        {
            Text = "Якщо згорнути в трей — сервер і надалі працюватиме у фоні, а вікно можна буде відкрити кліком по значку в треї.",
            Foreground = muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 6, 0, 12),
        });

        var remember = new CheckBox
        {
            Content = "Запам'ятати вибір",
            Foreground = Foreground,
            Margin = new Thickness(0, 0, 0, 14),
        };
        root.Children.Add(remember);

        Button MakeButton(string text, Color? background, Color? foreground, Color? border,
            CloseChoice choice, bool isDefault = false)
        {
            var button = new Button
            {
                Content = text,
                Margin = new Thickness(8, 0, 0, 0),
                Padding = new Thickness(12, 6, 12, 6),
            };
            if (background != null)
            {
                button.Background = new SolidColorBrush(background.Value);
                button.Foreground = new SolidColorBrush(foreground ?? Colors.Black);
                if (border != null) button.BorderBrush = new SolidColorBrush(border.Value);
            }
            button.Click += (_, _) =>
            {
                Choice = choice;
                Remember = remember.IsChecked == true;
                if (isDefault) DialogResult = true;
                Close();
            };
            return button;
        }

        var buttons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
        };
        buttons.Children.Add(MakeButton("Скасувати", null, null, null, CloseChoice.Cancel));
        buttons.Children.Add(MakeButton("Закрити програму", danger, Colors.White, danger, CloseChoice.Exit));
        buttons.Children.Add(MakeButton("Згорнути в трей", accent, Color.FromRgb(0x04, 0x11, 0x0A), accent,
            CloseChoice.Tray, isDefault: true));
        root.Children.Add(buttons);

        var shell = new DockPanel();
        DockPanel.SetDock(titleBar, Dock.Top);
        shell.Children.Add(titleBar);
        shell.Children.Add(root);
        Content = shell;
    }
}
