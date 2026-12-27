// SPDX-License-Identifier: GPL-3.0-or-later
using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Shell;
using SdrScan.Shared;

namespace SdrScan.Wpf;

/// <summary>
/// Dark modal "Оновлення SDR Scan" dialog: pick what to update (this client
/// or the connected server) and the update channel (stable or beta), review
/// the release notes and run the update with progress feedback.
/// </summary>
public sealed class UpdateDialog : Window
{
    private const string ClientAsset = "SDRScan-Client-Setup.exe";
    private const string DialogTitle = "Оновлення SDR Scan";
    private const string InstallerArguments =
        "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /CLOSEAPPLICATIONS /FORCECLOSEAPPLICATIONS /UPDATE=1";

    private sealed class EntryView
    {
        public string Version { get; init; } = "";
        public bool Available { get; init; }
        public bool Reinstall { get; init; }
        public string Reason { get; init; } = "";
        public string Page { get; init; } = "";
        public string Notes { get; init; } = "";
        public string AssetName { get; init; } = "";
        public string Download { get; init; } = "";
        public string ChecksumUrl { get; init; } = "";
    }

    private enum ButtonKind
    {
        Neutral,
        Primary,
        Caption,
    }

    private enum ProgressKind
    {
        Normal,
        Success,
        Error,
    }

    // Same palette as App.xaml / IgnoredFreqsDialog / RecordFilterDialog.
    private static readonly Brush Bg = Freeze(Color.FromRgb(0x0B, 0x10, 0x16));
    private static readonly Brush Card = Freeze(Color.FromRgb(0x14, 0x1C, 0x26));
    private static readonly Brush Card2 = Freeze(Color.FromRgb(0x1B, 0x25, 0x32));
    private static readonly Brush Line = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush Fg = Freeze(Color.FromRgb(0xE6, 0xED, 0xF3));
    private static readonly Brush Muted = Freeze(Color.FromRgb(0x8B, 0x98, 0xA5));
    private static readonly Brush Accent = Freeze(Color.FromRgb(0x39, 0xD9, 0x8A));
    private static readonly Brush PrimaryBg = Freeze(Color.FromRgb(0x2A, 0xA7, 0x6B));
    private static readonly Brush PrimaryFg = Freeze(Color.FromRgb(0x04, 0x11, 0x0A));
    private static readonly Brush HoverBg = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush PressedBg = Freeze(Color.FromRgb(0x2B, 0x3B, 0x4E));
    private static readonly Brush Danger = Freeze(Color.FromRgb(0xFF, 0x5D, 0x5D));

    private readonly SdrClient _client;
    private readonly string _baseUrl;
    private readonly bool _serverConnected;
    private readonly string _clientCurrent;
    private readonly bool _selfUpdateOk;
    private readonly string _selfUpdateReason;
    private string _serverVersionHint;

    private UpdateCheckResult? _clientInfo;
    private string _clientError = "";
    private ServerUpdateCheck? _serverInfo;
    private string _serverError = "";
    private string _serverBlockedReason = "";
    private bool _clientLoading = true;
    private bool _serverLoading;
    private bool _updating;
    private string _doneState = "";
    private bool _syncingChoice;
    private bool _closed;
    private readonly CancellationTokenSource _cts = new();
    private CancellationTokenSource? _busyCts;

    private readonly TextBlock _introText = new();
    private readonly RadioButton _clientRadio = new();
    private readonly RadioButton _serverRadio = new();
    private readonly TextBlock _serverNote = new();
    private readonly RadioButton _stableRadio = new();
    private readonly RadioButton _betaRadio = new();
    private readonly TextBlock _stableLabel = new();
    private readonly TextBlock _betaLabel = new();
    private readonly TextBlock _detailsText = new();
    private readonly ProgressBar _progressBar = new();
    private readonly TextBlock _statusText = new();
    private readonly StackPanel _progressPanel = new();
    private readonly Button _pageButton = MakeButton("Сторінка релізу", ButtonKind.Neutral, 0);
    private readonly Button _closeButton = MakeButton("Скасувати", ButtonKind.Neutral, 0);
    private readonly Button _updateButton = MakeButton("Оновити", ButtonKind.Primary, 0);

    /// <summary>True after the connected server was successfully updated.</summary>
    public bool UpdateApplied { get; private set; }

    /// <summary>True when the client installer was launched (the app is shutting down).</summary>
    public bool ClientUpdateStarted { get; private set; }

    /// <summary>True when the client release check finished without a network/GitHub error.</summary>
    public bool ClientCheckSucceeded => !_clientLoading && _clientError.Length == 0 && _clientInfo != null;

    /// <summary>Latest client release version on the preferred channel, if a newer one exists.</summary>
    public string? ClientUpdateVersion
    {
        get
        {
            if (_clientInfo == null) return null;
            var preferred = UpdateChecker.ChannelForVersion(_clientCurrent);
            if (_clientInfo.Channels.TryGetValue(preferred, out var entry) && entry.Available)
                return entry.Version;
            foreach (var candidate in _clientInfo.Channels.Values)
                if (candidate.Available) return candidate.Version;
            return null;
        }
    }

    public UpdateDialog(SdrClient client, Window owner)
    {
        _client = client;
        _baseUrl = client.BaseUrl ?? "";
        _serverConnected = client.Connected && _baseUrl.Trim().Length > 0;
        _serverVersionHint = client.Hello?.Version ?? "";
        _clientCurrent = UpdateChecker.CurrentVersion;
        _selfUpdateOk = OperatingSystem.IsWindows();
        _selfUpdateReason = _selfUpdateOk
            ? ""
            : "Автоматичне оновлення клієнта доступне лише у Windows-версії; відкрийте сторінку релізу";
        _serverLoading = _serverConnected;

        Owner = owner;
        Title = DialogTitle;
        Width = 620;
        Height = 600;
        MinWidth = 580;
        MinHeight = 540;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        WindowStyle = WindowStyle.None;
        ResizeMode = ResizeMode.CanResize;
        ShowInTaskbar = false;
        Background = Bg;
        Foreground = Fg;
        BorderBrush = Line;
        BorderThickness = new Thickness(1);
        FontFamily = new FontFamily("Segoe UI");
        FontSize = 13;
        UseLayoutRounding = true;
        SnapsToDevicePixels = true;
        try { Icon = BitmapFrame.Create(new Uri("pack://application:,,,/app.ico", UriKind.Absolute)); }
        catch { /* fall back to the glyph in the title bar */ }

        WindowChrome.SetWindowChrome(this, new WindowChrome
        {
            CaptionHeight = 40,
            ResizeBorderThickness = new Thickness(6),
            GlassFrameThickness = new Thickness(0),
            CornerRadius = new CornerRadius(0),
            UseAeroCaptionButtons = false,
        });

        var scrollBarStyle = MakeScrollBarStyle();
        Resources[typeof(ScrollBar)] = scrollBarStyle;
        var radioStyle = MakeRadioStyle();

        var root = new Grid();
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(40) });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        root.Children.Add(BuildTitleBar());

        var content = new Grid { Margin = new Thickness(14, 10, 14, 12) };
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        content.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        // ---- intro ----------------------------------------------------------
        _introText.Foreground = Muted;
        _introText.FontSize = 11;
        _introText.TextWrapping = TextWrapping.Wrap;
        _introText.Margin = new Thickness(0, 0, 0, 8);
        Grid.SetRow(_introText, 0);
        content.Children.Add(_introText);

        // ---- target card ----------------------------------------------------
        var targetPanel = new StackPanel();
        targetPanel.Children.Add(MakeSectionLabel("ЩО ОНОВИТИ"));
        _clientRadio.GroupName = "UpdateTarget";
        _serverRadio.GroupName = "UpdateTarget";
        _clientRadio.Style = radioStyle;
        _serverRadio.Style = radioStyle;
        _clientRadio.Content = $"Клієнт  ·  зараз {_clientCurrent}";
        _clientRadio.IsChecked = true;
        _serverRadio.Content = ServerRadioText();
        if (_baseUrl.Length > 0) _serverRadio.ToolTip = _baseUrl;
        _clientRadio.Checked += (_, _) => OnTargetChanged();
        _serverRadio.Checked += (_, _) => OnTargetChanged();
        targetPanel.Children.Add(_clientRadio);
        targetPanel.Children.Add(_serverRadio);

        _serverNote.Foreground = Muted;
        _serverNote.FontSize = 11;
        _serverNote.TextWrapping = TextWrapping.Wrap;
        _serverNote.Margin = new Thickness(24, 1, 0, 0);
        _serverNote.Visibility = Visibility.Collapsed;
        targetPanel.Children.Add(_serverNote);

        var targetCard = MakeCard(new Thickness(0, 0, 0, 8));
        targetCard.Child = targetPanel;
        Grid.SetRow(targetCard, 1);
        content.Children.Add(targetCard);

        // ---- channel card ---------------------------------------------------
        var channelPanel = new StackPanel();
        channelPanel.Children.Add(MakeSectionLabel("КАНАЛ ОНОВЛЕННЯ"));
        var channelGrid = new Grid();
        channelGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        channelGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        channelGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        channelGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        _stableRadio.GroupName = "UpdateChannel";
        _betaRadio.GroupName = "UpdateChannel";
        _stableRadio.Style = radioStyle;
        _betaRadio.Style = radioStyle;
        _stableRadio.Content = "Стабільний реліз";
        _betaRadio.Content = "Бета (пререліз)";
        _stableRadio.Checked += (_, _) => OnChannelChanged();
        _betaRadio.Checked += (_, _) => OnChannelChanged();
        foreach (var label in new[] { _stableLabel, _betaLabel })
        {
            label.Foreground = Muted;
            label.FontSize = 12;
            label.VerticalAlignment = VerticalAlignment.Center;
            label.HorizontalAlignment = HorizontalAlignment.Right;
            label.Margin = new Thickness(8, 0, 0, 0);
            label.Text = "Перевірка…";
        }
        Grid.SetRow(_stableRadio, 0);
        Grid.SetColumn(_stableRadio, 0);
        channelGrid.Children.Add(_stableRadio);
        Grid.SetRow(_stableLabel, 0);
        Grid.SetColumn(_stableLabel, 1);
        channelGrid.Children.Add(_stableLabel);
        Grid.SetRow(_betaRadio, 1);
        Grid.SetColumn(_betaRadio, 0);
        channelGrid.Children.Add(_betaRadio);
        Grid.SetRow(_betaLabel, 1);
        Grid.SetColumn(_betaLabel, 1);
        channelGrid.Children.Add(_betaLabel);
        channelPanel.Children.Add(channelGrid);

        var channelCard = MakeCard(new Thickness(0, 0, 0, 8));
        channelCard.Child = channelPanel;
        Grid.SetRow(channelCard, 2);
        content.Children.Add(channelCard);

        // ---- details card ---------------------------------------------------
        var detailsGrid = new Grid();
        detailsGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        detailsGrid.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        detailsGrid.Children.Add(MakeSectionLabel("ДЕТАЛІ"));

        _detailsText.Foreground = Muted;
        _detailsText.FontSize = 12;
        _detailsText.LineHeight = 18;
        _detailsText.TextWrapping = TextWrapping.Wrap;
        _detailsText.Text = "Перевірка оновлень…";
        _detailsText.Margin = new Thickness(0, 0, 4, 0);
        var detailsScroll = new ScrollViewer
        {
            Content = _detailsText,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
            Focusable = false,
            Padding = new Thickness(0),
            Margin = new Thickness(0, 4, 0, 0),
        };
        detailsScroll.Resources[typeof(ScrollBar)] = scrollBarStyle;
        Grid.SetRow(detailsScroll, 1);
        detailsGrid.Children.Add(detailsScroll);

        var detailsCard = MakeCard(new Thickness(0, 0, 0, 8));
        detailsCard.MinHeight = 110;
        detailsCard.Child = detailsGrid;
        Grid.SetRow(detailsCard, 3);
        content.Children.Add(detailsCard);

        // ---- progress / status ----------------------------------------------
        _progressPanel.Margin = new Thickness(0, 0, 0, 8);
        _progressPanel.Visibility = Visibility.Collapsed;
        _progressBar.Minimum = 0;
        _progressBar.Maximum = 100;
        _progressBar.Value = 0;
        _progressBar.Style = MakeProgressBarStyle();
        _progressBar.Margin = new Thickness(0, 0, 0, 6);
        _statusText.Foreground = Muted;
        _statusText.FontSize = 12;
        _statusText.TextWrapping = TextWrapping.Wrap;
        _statusText.Visibility = Visibility.Collapsed;
        _progressPanel.Children.Add(_progressBar);
        _progressPanel.Children.Add(_statusText);
        Grid.SetRow(_progressPanel, 4);
        content.Children.Add(_progressPanel);

        // ---- footer ---------------------------------------------------------
        var footer = new Grid();
        footer.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        footer.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

        _pageButton.Height = 32;
        _pageButton.HorizontalAlignment = HorizontalAlignment.Left;
        _pageButton.Visibility = Visibility.Collapsed;
        _pageButton.Click += (_, _) => OpenReleasePage();
        footer.Children.Add(_pageButton);

        var actions = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
        };
        _closeButton.Height = 32;
        _closeButton.MinWidth = 88;
        _closeButton.Click += (_, _) => Close();
        _updateButton.Height = 32;
        _updateButton.MinWidth = 140;
        _updateButton.Margin = new Thickness(8, 0, 0, 0);
        _updateButton.IsDefault = true;
        _updateButton.IsEnabled = false;
        _updateButton.Click += async (_, _) => await OnUpdateClickedAsync();
        actions.Children.Add(_closeButton);
        actions.Children.Add(_updateButton);
        Grid.SetColumn(actions, 1);
        footer.Children.Add(actions);
        Grid.SetRow(footer, 5);
        content.Children.Add(footer);

        Grid.SetRow(content, 1);
        root.Children.Add(content);
        Content = root;

        PreviewKeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape)
            {
                Close();
                e.Handled = true;
            }
        };

        if (!_serverConnected)
        {
            _serverBlockedReason = "Немає підключення до сервера";
            ShowServerNote("Немає підключення до сервера — оновлення сервера недоступне.");
        }

        UpdateIntro();
        RefreshView();

        Loaded += (_, _) =>
        {
            _ = LoadClientAsync();
            if (_serverConnected) _ = LoadServerAsync();
        };
    }

    protected override void OnClosed(EventArgs e)
    {
        _closed = true;
        try { _busyCts?.Cancel(); } catch { }
        try { _cts.Cancel(); } catch { }
        base.OnClosed(e);
    }

    /* ------------------------------------------------------------------ */
    /* layout helpers                                                      */
    /* ------------------------------------------------------------------ */

    private static Brush Freeze(Color color)
    {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
    }

    private static Border MakeCard(Thickness margin) => new()
    {
        Background = Card,
        BorderBrush = Line,
        BorderThickness = new Thickness(1),
        CornerRadius = new CornerRadius(10),
        Padding = new Thickness(12, 10, 12, 10),
        Margin = margin,
    };

    private static TextBlock MakeSectionLabel(string text) => new()
    {
        Text = text,
        Foreground = Muted,
        FontSize = 11,
        FontWeight = FontWeights.SemiBold,
        Margin = new Thickness(0, 0, 0, 4),
    };

    private Border BuildTitleBar()
    {
        var titleBar = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(0, 0, 0, 1),
        };
        var titleGrid = new Grid();
        titleGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        titleGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        titleGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(46) });

        FrameworkElement icon;
        try
        {
            icon = new Image
            {
                Source = BitmapFrame.Create(new Uri("pack://application:,,,/app.ico", UriKind.Absolute)),
                Width = 16,
                Height = 16,
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(12, 0, 8, 0),
            };
        }
        catch
        {
            icon = new TextBlock
            {
                Text = "⟳",
                FontSize = 15,
                FontWeight = FontWeights.Bold,
                Foreground = Accent,
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(12, 0, 8, 0),
            };
        }
        Grid.SetColumn(icon, 0);
        titleGrid.Children.Add(icon);

        var title = new TextBlock
        {
            Text = DialogTitle,
            FontSize = 12,
            FontWeight = FontWeights.SemiBold,
            Foreground = Fg,
            VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis,
            Margin = new Thickness(0, 0, 10, 0),
        };
        Grid.SetColumn(title, 1);
        titleGrid.Children.Add(title);

        var titleClose = MakeButton("\uE8BB", ButtonKind.Caption, 0);
        titleClose.Width = 46;
        titleClose.Height = 40;
        titleClose.HorizontalAlignment = HorizontalAlignment.Right;
        titleClose.VerticalAlignment = VerticalAlignment.Top;
        titleClose.Focusable = false;
        titleClose.ToolTip = "Закрити";
        WindowChrome.SetIsHitTestVisibleInChrome(titleClose, true);
        titleClose.Click += (_, _) => Close();
        Grid.SetColumn(titleClose, 2);
        titleGrid.Children.Add(titleClose);

        titleBar.Child = titleGrid;
        Grid.SetRow(titleBar, 0);
        return titleBar;
    }

    private static Button MakeButton(string text, ButtonKind kind, double marginLeft)
    {
        Brush hoverBg = HoverBg;
        Brush pressedBg = PressedBg;
        var hoverBorder = Freeze(Color.FromRgb(0x3A, 0x50, 0x68));

        var button = new Button
        {
            Content = text,
            FontFamily = new FontFamily("Segoe UI"),
            FontSize = 12,
            Height = 32,
            Padding = new Thickness(12, 0, 12, 0),
            Margin = new Thickness(marginLeft, 0, 0, 0),
            BorderThickness = new Thickness(1),
            FocusVisualStyle = null,
            VerticalContentAlignment = VerticalAlignment.Center,
            HorizontalContentAlignment = HorizontalAlignment.Center,
        };

        switch (kind)
        {
            case ButtonKind.Primary:
                button.Background = PrimaryBg;
                button.BorderBrush = PrimaryBg;
                button.Foreground = PrimaryFg;
                button.FontWeight = FontWeights.SemiBold;
                hoverBg = Freeze(Color.FromRgb(0x34, 0xB8, 0x7A));
                pressedBg = Freeze(Color.FromRgb(0x23, 0x8A, 0x59));
                hoverBorder = Freeze(Color.FromRgb(0x34, 0xB8, 0x7A));
                break;
            case ButtonKind.Caption:
                button.Background = Brushes.Transparent;
                button.BorderBrush = Brushes.Transparent;
                button.Foreground = Muted;
                button.FontFamily = new FontFamily("Segoe MDL2 Assets");
                button.FontSize = 10;
                button.Padding = new Thickness(0);
                button.BorderThickness = new Thickness(0);
                hoverBg = Freeze(Color.FromRgb(0xE8, 0x11, 0x23));
                pressedBg = Freeze(Color.FromRgb(0xB1, 0x0F, 0x1E));
                hoverBorder = Brushes.Transparent;
                break;
            default:
                button.Background = Card2;
                button.BorderBrush = Line;
                button.Foreground = Fg;
                break;
        }

        var border = new FrameworkElementFactory(typeof(Border), "Bd");
        border.SetValue(Border.BackgroundProperty, new TemplateBindingExtension(Control.BackgroundProperty));
        border.SetValue(Border.BorderBrushProperty, new TemplateBindingExtension(Control.BorderBrushProperty));
        border.SetValue(Border.BorderThicknessProperty, new TemplateBindingExtension(Control.BorderThicknessProperty));
        border.SetValue(Border.CornerRadiusProperty, new CornerRadius(kind == ButtonKind.Caption ? 0 : 8));
        border.SetValue(Border.PaddingProperty, new TemplateBindingExtension(Control.PaddingProperty));
        border.SetValue(Border.SnapsToDevicePixelsProperty, true);

        var presenter = new FrameworkElementFactory(typeof(ContentPresenter));
        presenter.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Center);
        presenter.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
        presenter.SetValue(ContentPresenter.RecognizesAccessKeyProperty, false);
        border.AppendChild(presenter);

        var template = new ControlTemplate(typeof(Button)) { VisualTree = border };
        var hover = new Trigger { Property = UIElement.IsMouseOverProperty, Value = true };
        hover.Setters.Add(new Setter(Border.BackgroundProperty, hoverBg, "Bd"));
        hover.Setters.Add(new Setter(Border.BorderBrushProperty, hoverBorder, "Bd"));
        if (kind == ButtonKind.Caption)
            hover.Setters.Add(new Setter(Control.ForegroundProperty, Brushes.White));
        template.Triggers.Add(hover);

        var pressed = new Trigger { Property = ButtonBase.IsPressedProperty, Value = true };
        pressed.Setters.Add(new Setter(Border.BackgroundProperty, pressedBg, "Bd"));
        template.Triggers.Add(pressed);

        var disabled = new Trigger { Property = UIElement.IsEnabledProperty, Value = false };
        disabled.Setters.Add(new Setter(UIElement.OpacityProperty, 0.45, "Bd"));
        template.Triggers.Add(disabled);

        button.Template = template;
        return button;
    }

    private static Style MakeRadioStyle()
    {
        const string xaml = """
        <Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
               xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
               TargetType="{x:Type RadioButton}">
            <Setter Property="Foreground" Value="#E6EDF3"/>
            <Setter Property="FontSize" Value="13"/>
            <Setter Property="FocusVisualStyle" Value="{x:Null}"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type RadioButton}">
                        <Border Background="Transparent" Padding="0,4">
                            <Grid>
                                <Grid.ColumnDefinitions>
                                    <ColumnDefinition Width="Auto"/>
                                    <ColumnDefinition Width="*"/>
                                </Grid.ColumnDefinitions>
                                <Border x:Name="Ring" Grid.Column="0" Width="16" Height="16" CornerRadius="8"
                                        Background="#1B2532" BorderBrush="#3A5068" BorderThickness="1.5"
                                        HorizontalAlignment="Left" VerticalAlignment="Center"/>
                                <Ellipse x:Name="Dot" Grid.Column="0" Width="8" Height="8" Fill="#39D98A"
                                         HorizontalAlignment="Center" VerticalAlignment="Center" Visibility="Collapsed"/>
                                <ContentPresenter Grid.Column="1" Margin="8,0,0,0" VerticalAlignment="Center"
                                                  RecognizesAccessKey="False"/>
                            </Grid>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsChecked" Value="True">
                                <Setter TargetName="Dot" Property="Visibility" Value="Visible"/>
                                <Setter TargetName="Ring" Property="BorderBrush" Value="#39D98A"/>
                            </Trigger>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="Ring" Property="BorderBrush" Value="#39D98A"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter Property="Opacity" Value="0.45"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        """;
        return (Style)XamlReader.Parse(xaml);
    }

    private static Style MakeProgressBarStyle()
    {
        const string xaml = """
        <Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
               xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
               TargetType="{x:Type ProgressBar}">
            <Setter Property="Height" Value="6"/>
            <Setter Property="Background" Value="#1B2532"/>
            <Setter Property="Foreground" Value="#39D98A"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type ProgressBar}">
                        <Grid>
                            <Border Background="#1B2532" CornerRadius="3"/>
                            <Border x:Name="PART_Track" Background="Transparent"/>
                            <Border x:Name="PART_Indicator" HorizontalAlignment="Left"
                                    Background="#39D98A" CornerRadius="3"/>
                        </Grid>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        """;
        return (Style)XamlReader.Parse(xaml);
    }

    private static Style MakeScrollBarStyle()
    {
        const string xaml = """
        <Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
               xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
               TargetType="{x:Type ScrollBar}">
            <Setter Property="Width" Value="11"/>
            <Setter Property="MinWidth" Value="11"/>
            <Setter Property="Background" Value="Transparent"/>
            <Setter Property="BorderThickness" Value="0"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type ScrollBar}">
                        <Grid Background="Transparent" Margin="2,0,0,0">
                            <Border Background="#1B2532" CornerRadius="3" Margin="3,0"/>
                            <Track x:Name="PART_Track" IsDirectionReversed="True" Margin="0,2">
                                <Track.DecreaseRepeatButton>
                                    <RepeatButton Command="{x:Static ScrollBar.PageUpCommand}"
                                                  Opacity="0" Focusable="False"/>
                                </Track.DecreaseRepeatButton>
                                <Track.Thumb>
                                    <Thumb>
                                        <Thumb.Template>
                                            <ControlTemplate TargetType="{x:Type Thumb}">
                                                <Border x:Name="ThumbBd" Background="#3A5068"
                                                        CornerRadius="3" Margin="1,0"/>
                                                <ControlTemplate.Triggers>
                                                    <Trigger Property="IsMouseOver" Value="True">
                                                        <Setter TargetName="ThumbBd" Property="Background" Value="#5B6B7C"/>
                                                    </Trigger>
                                                    <Trigger Property="IsDragging" Value="True">
                                                        <Setter TargetName="ThumbBd" Property="Background" Value="#7A97B5"/>
                                                    </Trigger>
                                                </ControlTemplate.Triggers>
                                            </ControlTemplate>
                                        </Thumb.Template>
                                    </Thumb>
                                </Track.Thumb>
                                <Track.IncreaseRepeatButton>
                                    <RepeatButton Command="{x:Static ScrollBar.PageDownCommand}"
                                                  Opacity="0" Focusable="False"/>
                                </Track.IncreaseRepeatButton>
                            </Track>
                        </Grid>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        """;
        return (Style)XamlReader.Parse(xaml);
    }

    /* ------------------------------------------------------------------ */
    /* loading                                                             */
    /* ------------------------------------------------------------------ */

    private async Task LoadClientAsync()
    {
        try
        {
            var info = await UpdateChecker.CheckChannelsAsync(ClientAsset, _clientCurrent, _cts.Token);
            if (_closed) return;
            _clientInfo = info;
            _clientError = "";
        }
        catch (OperationCanceledException)
        {
            return;
        }
        catch (Exception ex)
        {
            if (_closed) return;
            _clientError = ex is UpdateCheckException
                ? ex.Message
                : $"Не вдалося перевірити оновлення на GitHub: {ex.Message}";
        }
        _clientLoading = false;
        MaybeSwitchTarget();
        ApplyInitialChoice();
        RefreshView();
    }

    private async Task LoadServerAsync()
    {
        try
        {
            var info = await _client.GetUpdateCheckAsync(_cts.Token);
            if (_closed) return;
            info.Channels ??= new Dictionary<string, ServerUpdateChannel>();
            _serverInfo = info;
            _serverError = "";
            if (!string.IsNullOrWhiteSpace(info.Current))
            {
                _serverVersionHint = info.Current;
                _serverRadio.Content = ServerRadioText();
                UpdateIntro();
            }
            if (!info.CanUpdate)
            {
                _serverBlockedReason = string.IsNullOrWhiteSpace(info.Reason)
                    ? "Оновлення сервера недоступне"
                    : info.Reason;
                ShowServerNote(_serverBlockedReason);
            }
        }
        catch (OperationCanceledException)
        {
            return;
        }
        catch (ServerUpdateException ex)
        {
            if (_closed) return;
            _serverError = ex.Message;
            _serverBlockedReason = ex.Message;
            ShowServerNote(ex.Message);
        }
        catch (Exception ex)
        {
            if (_closed) return;
            _serverError = "Немає зв'язку із сервером: " + ex.Message;
            _serverBlockedReason = _serverError;
            ShowServerNote(_serverError);
        }
        _serverLoading = false;
        if (_serverInfo == null && _serverRadio.IsChecked == true)
        {
            _syncingChoice = true;
            try { _clientRadio.IsChecked = true; } finally { _syncingChoice = false; }
        }
        MaybeSwitchTarget();
        ApplyInitialChoice();
        RefreshView();
    }

    private void ShowServerNote(string text)
    {
        var trimmed = text.Trim();
        _serverNote.Text = trimmed.EndsWith(".", StringComparison.Ordinal) || trimmed.EndsWith("…", StringComparison.Ordinal)
            ? trimmed
            : trimmed + ".";
        _serverNote.Visibility = Visibility.Visible;
    }

    /* ------------------------------------------------------------------ */
    /* choice / view state                                                 */
    /* ------------------------------------------------------------------ */

    private bool ServerSelectable =>
        _serverConnected && !_serverLoading && _serverInfo != null && _serverInfo.CanUpdate &&
        _serverBlockedReason.Length == 0;

    private string Target() => _serverRadio.IsChecked == true ? "server" : "client";

    private string ServerRadioText()
    {
        var version = string.IsNullOrWhiteSpace(_serverVersionHint) ? "—" : _serverVersionHint;
        return $"Сервер  ·  зараз {version}";
    }

    private void UpdateIntro()
    {
        var text = $"У вас клієнт {_clientCurrent}";
        if (_serverConnected)
        {
            if (!string.IsNullOrWhiteSpace(_serverVersionHint)) text += $" · сервер {_serverVersionHint}";
        }
        else
        {
            text += " · сервер не підключено";
        }
        _introText.Text = text + ".";
    }

    private string CurrentTargetVersion()
    {
        if (Target() == "server")
            return !string.IsNullOrWhiteSpace(_serverInfo?.Current) ? _serverInfo!.Current : _serverVersionHint;
        return _clientCurrent;
    }

    private string SelectedChannel()
    {
        if (_betaRadio.IsChecked == true) return UpdateChecker.BetaChannel;
        if (_stableRadio.IsChecked == true) return UpdateChecker.StableChannel;
        return UpdateChecker.StableChannel;
    }

    private EntryView GetEntry(bool isServer, string channel)
    {
        if (isServer)
        {
            ServerUpdateChannel? entry = null;
            _serverInfo?.Channels?.TryGetValue(channel, out entry);
            if (entry == null) return new EntryView();
            return new EntryView
            {
                Version = entry.Version ?? "",
                Available = entry.Available,
                Reinstall = entry.Reinstall,
                Reason = entry.Reason ?? "",
                Page = entry.Page ?? "",
                Notes = entry.Notes ?? "",
                AssetName = entry.AssetName ?? "",
                Download = entry.Download ?? "",
                ChecksumUrl = entry.ChecksumUrl ?? "",
            };
        }

        UpdateChannelInfo? clientEntry = null;
        _clientInfo?.Channels?.TryGetValue(channel, out clientEntry);
        if (clientEntry == null) return new EntryView();
        return new EntryView
        {
            Version = clientEntry.Version ?? "",
            Available = clientEntry.Available,
            Reinstall = clientEntry.Reinstall,
            Reason = clientEntry.Reason ?? "",
            Page = clientEntry.PageUrl ?? "",
            Notes = clientEntry.Notes ?? "",
            AssetName = clientEntry.AssetName ?? "",
            Download = clientEntry.DownloadUrl ?? "",
            ChecksumUrl = clientEntry.ChecksumUrl ?? "",
        };
    }

    private static bool HasAvailable<T>(Dictionary<string, T>? channels, Func<T, bool> isAvailable)
        where T : class
    {
        if (channels == null) return false;
        foreach (var entry in channels.Values)
        {
            if (entry != null && isAvailable(entry)) return true;
        }
        return false;
    }

    private void MaybeSwitchTarget()
    {
        if (_updating || _doneState.Length > 0) return;
        if (_clientLoading || _serverLoading) return;
        if (Target() != "client") return;
        var serverHasUpdate = HasAvailable(_serverInfo?.Channels, entry => entry.Available);
        var clientHasUpdate = HasAvailable(_clientInfo?.Channels, entry => entry.Available);
        if (ServerSelectable && serverHasUpdate && !clientHasUpdate)
        {
            _syncingChoice = true;
            try { _serverRadio.IsChecked = true; } finally { _syncingChoice = false; }
            ApplyInitialChoice();
        }
    }

    private void ApplyInitialChoice()
    {
        if (_updating || _doneState.Length > 0) return;
        _syncingChoice = true;
        try
        {
            if (Target() == "server" && !ServerSelectable)
                _clientRadio.IsChecked = true;
            var isServer = Target() == "server";
            var preferred = UpdateChecker.ChannelForVersion(CurrentTargetVersion());
            var channel = preferred;
            if (!GetEntry(isServer, preferred).Available)
            {
                foreach (var candidate in new[] { UpdateChecker.StableChannel, UpdateChecker.BetaChannel })
                {
                    if (GetEntry(isServer, candidate).Available)
                    {
                        channel = candidate;
                        break;
                    }
                }
            }
            if (channel == UpdateChecker.BetaChannel) _betaRadio.IsChecked = true;
            else _stableRadio.IsChecked = true;
        }
        finally
        {
            _syncingChoice = false;
        }
    }

    private void OnTargetChanged()
    {
        if (_syncingChoice || _updating || _doneState.Length > 0) return;
        ApplyInitialChoice();
        RefreshView();
    }

    private void OnChannelChanged()
    {
        if (_syncingChoice || _updating || _doneState.Length > 0) return;
        RefreshView();
    }

    private static void SetChannelLabel(TextBlock label, string text, Brush brush, bool semibold)
    {
        label.Text = text;
        label.Foreground = brush;
        label.FontWeight = semibold ? FontWeights.SemiBold : FontWeights.Normal;
    }

    private bool AnyChannels(bool isServer) => isServer
        ? _serverInfo?.Channels is { Count: > 0 }
        : _clientInfo?.Channels is { Count: > 0 };

    private void RefreshView()
    {
        if (_updating || _doneState.Length > 0) return;
        var isServer = Target() == "server";
        var loading = isServer ? _serverLoading : _clientLoading;
        var error = isServer ? _serverError : _clientError;

        _clientRadio.IsEnabled = true;
        _serverRadio.IsEnabled = ServerSelectable;

        foreach (var channel in new[] { UpdateChecker.StableChannel, UpdateChecker.BetaChannel })
        {
            var radio = channel == UpdateChecker.BetaChannel ? _betaRadio : _stableRadio;
            var label = channel == UpdateChecker.BetaChannel ? _betaLabel : _stableLabel;
            if (loading)
            {
                radio.IsEnabled = false;
                SetChannelLabel(label, "Перевірка…", Muted, false);
                continue;
            }
            var channelEntry = GetEntry(isServer, channel);
            if (channelEntry.Version.Length == 0)
            {
                radio.IsEnabled = false;
                SetChannelLabel(label, "немає релізів", Muted, false);
            }
            else if (channelEntry.Available)
            {
                radio.IsEnabled = true;
                SetChannelLabel(label, channelEntry.Version, Accent, true);
            }
            else if (channelEntry.Reinstall)
            {
                radio.IsEnabled = true;
                SetChannelLabel(label, $"{channelEntry.Version}  ·  встановлено", Accent, false);
            }
            else
            {
                radio.IsEnabled = true;
                var older = UpdateChecker.CompareVersions(channelEntry.Version, CurrentTargetVersion()) < 0;
                SetChannelLabel(label, $"{channelEntry.Version}  ·  {(older ? "старіше" : "актуально")}", Muted, false);
            }
        }

        var selected = GetEntry(isServer, SelectedChannel());
        var current = CurrentTargetVersion();
        if (current.Length == 0) current = "—";
        var available = selected.Available;
        var reinstall = selected.Reinstall && !available;

        _pageButton.Visibility = !loading && error.Length == 0 && selected.Page.Length > 0
            ? Visibility.Visible
            : Visibility.Collapsed;
        _pageButton.IsEnabled = true;

        string details;
        var showNotes = false;
        if (loading)
        {
            details = "Перевірка оновлень…";
        }
        else if (error.Length > 0)
        {
            details = error;
        }
        else if (selected.Version.Length == 0)
        {
            details = selected.Reason == "no_releases" || !AnyChannels(isServer)
                ? "У цьому каналі ще немає релізів."
                : $"У вас остання версія ({current}).";
        }
        else if (!available && reinstall)
        {
            showNotes = true;
            var bits = new List<string>
            {
                $"У вас остання версія ({current}). Версію {selected.Version} можна перевстановити поверх поточної установки.",
            };
            if (isServer && _serverInfo != null && !_serverInfo.CanUpdate)
            {
                bits.Add(string.IsNullOrWhiteSpace(_serverInfo.Reason)
                    ? "Оновлення сервера недоступне."
                    : _serverInfo.Reason);
            }
            if (!isServer && !_selfUpdateOk)
                bits.Add(_selfUpdateReason);
            var notes = selected.Notes.Trim();
            if (notes.Length > 700) notes = notes[..700].TrimEnd() + "…";
            bits.Add(notes.Length > 0 ? notes : "Опис змін не вказано.");
            details = string.Join("\n\n", bits);
        }
        else if (!available)
        {
            if (selected.Reason == "up_to_date")
            {
                details = $"Оновлень немає: у вас остання версія ({current}).\n" +
                          $"Останній реліз у каналі: {selected.Version}.";
            }
            else if (selected.Reason == "no_asset")
            {
                details = $"Реліз {selected.Version} не містить потрібного файлу " +
                          $"({(selected.AssetName.Length > 0 ? selected.AssetName : "—")}).";
            }
            else
            {
                details = $"Оновлення недоступне (у вас {current}).";
            }
        }
        else
        {
            showNotes = true;
            var bits = new List<string> { $"Доступна версія {selected.Version} (у вас {current})." };
            if (isServer && _serverInfo != null && !_serverInfo.CanUpdate)
            {
                bits.Add(string.IsNullOrWhiteSpace(_serverInfo.Reason)
                    ? "Оновлення сервера недоступне."
                    : _serverInfo.Reason);
            }
            if (!isServer && !_selfUpdateOk)
                bits.Add(_selfUpdateReason);
            var notes = selected.Notes.Trim();
            if (notes.Length > 700) notes = notes[..700].TrimEnd() + "…";
            bits.Add(notes.Length > 0 ? notes : "Опис змін не вказано.");
            details = string.Join("\n\n", bits);
        }

        _detailsText.Text = details;
        _detailsText.Foreground = showNotes && !loading && error.Length == 0 ? Fg : Muted;

        var canApply = false;
        var tip = "";
        if (!loading && error.Length == 0 && (available || reinstall))
        {
            if (isServer)
            {
                if (_serverInfo == null || !_serverInfo.CanUpdate)
                {
                    tip = string.IsNullOrWhiteSpace(_serverInfo?.Reason)
                        ? "Оновлення сервера недоступне"
                        : _serverInfo!.Reason;
                }
                else
                {
                    canApply = true;
                }
            }
            else if (!_selfUpdateOk)
            {
                tip = _selfUpdateReason;
            }
            else
            {
                canApply = true;
            }
        }
        _updateButton.Content = reinstall ? "Перевстановити" : "Оновити";
        _updateButton.IsEnabled = canApply;
        _updateButton.ToolTip = tip.Length > 0 ? tip : null;
        _closeButton.Content = "Скасувати";
        _closeButton.IsEnabled = true;
    }

    /* ------------------------------------------------------------------ */
    /* progress / actions                                                  */
    /* ------------------------------------------------------------------ */

    private void SetBusy(bool busy)
    {
        _updating = busy;
        _clientRadio.IsEnabled = !busy;
        _serverRadio.IsEnabled = !busy && ServerSelectable;
        if (busy)
        {
            _stableRadio.IsEnabled = false;
            _betaRadio.IsEnabled = false;
            _updateButton.IsEnabled = false;
            _pageButton.IsEnabled = false;
            _progressPanel.Visibility = Visibility.Visible;
            _progressBar.Value = 0;
            _statusText.Visibility = Visibility.Visible;
        }
        _closeButton.Content = busy ? "Закрити" : "Скасувати";
        _closeButton.IsEnabled = true;
    }

    private void SetProgress(double value, string text, ProgressKind kind)
    {
        _progressPanel.Visibility = Visibility.Visible;
        _statusText.Visibility = Visibility.Visible;
        _progressBar.Value = Math.Clamp(value, 0, 100);
        _statusText.Text = text;
        _statusText.Foreground = kind switch
        {
            ProgressKind.Success => Accent,
            ProgressKind.Error => Danger,
            _ => Muted,
        };
    }

    private void OpenReleasePage()
    {
        if (_updating || _doneState.Length > 0) return;
        var entry = GetEntry(Target() == "server", SelectedChannel());
        if (string.IsNullOrWhiteSpace(entry.Page)) return;
        try
        {
            Process.Start(new ProcessStartInfo(entry.Page) { UseShellExecute = true });
        }
        catch
        {
            // no browser available
        }
    }

    private async Task OnUpdateClickedAsync()
    {
        if (_updating || _doneState.Length > 0) return;
        var isServer = Target() == "server";
        var channel = SelectedChannel();
        var entry = GetEntry(isServer, channel);
        var reinstall = entry.Reinstall && !entry.Available;
        if (!entry.Available && !reinstall) return;
        var version = entry.Version;
        if (isServer)
        {
            if (_serverInfo == null || !_serverInfo.CanUpdate) return;
            await RunServerUpdateAsync(channel, version, reinstall);
        }
        else
        {
            if (!_selfUpdateOk) return;
            await RunClientUpdateAsync(version, entry, reinstall);
        }
    }

    private CancellationToken BeginBusy()
    {
        _busyCts?.Cancel();
        _busyCts?.Dispose();
        _busyCts = CancellationTokenSource.CreateLinkedTokenSource(_cts.Token);
        return _busyCts.Token;
    }

    private static string FirstNonEmpty(params string?[] values)
    {
        foreach (var value in values)
            if (!string.IsNullOrWhiteSpace(value)) return value!.Trim();
        return "";
    }

    private static bool VersionMatches(string target, string? actual)
    {
        if (string.IsNullOrWhiteSpace(target) || string.IsNullOrWhiteSpace(actual)) return false;
        return UpdateChecker.CompareVersions(actual!, target) == 0;
    }

    private static string ServerStatusText(ServerUpdateStatus status)
    {
        var message = (status.Message ?? "").Trim();
        return status.State switch
        {
            "checking" => "Перевірка оновлень на сервері…",
            "downloading" => message.Length > 0 ? message : "Завантаження оновлення…",
            "verifying" => "Перевірка цілісності файлу…",
            "applying" => message.Length > 0 ? message : "Встановлення оновлення…",
            "restarting" => message.Length > 0 ? message : "Перезапуск сервера…",
            "done" => message.Length > 0 ? message : "Сервер оновлено",
            "error" => message.Length > 0 ? message : "Помилка оновлення",
            _ => message.Length > 0 ? message : "Оновлення…",
        };
    }

    /* ------------------------------------------------------------------ */
    /* server update (remote over HTTP)                                    */
    /* ------------------------------------------------------------------ */

    private async Task RunServerUpdateAsync(string channel, string version, bool reinstall)
    {
        SetBusy(true);
        SetProgress(0, reinstall
            ? $"Запуск перевстановлення сервера ({version})…"
            : $"Запуск оновлення сервера до {version}…", ProgressKind.Normal);
        var ct = BeginBusy();
        try
        {
            var status = await _client.StartServerUpdateAsync(channel, version, ct);
            var target = !string.IsNullOrWhiteSpace(version) ? version : (status.Version ?? "");
            var deadline = DateTime.UtcNow + TimeSpan.FromSeconds(240);
            var restarted = false;
            var sawGap = false;
            var lastError = "";
            ServerUpdateStatus? current = status;

            while (DateTime.UtcNow < deadline)
            {
                ct.ThrowIfCancellationRequested();
                if (current != null)
                {
                    if (current.State != "error")
                        SetProgress(current.Progress, ServerStatusText(current), ProgressKind.Normal);
                    if (current.State == "error")
                    {
                        ShowServerError(FirstNonEmpty(current.Error, current.Message, "Помилка оновлення сервера"));
                        return;
                    }
                    if (current.State == "restarting")
                    {
                        restarted = true;
                        // On a same-version reinstall the old server still
                        // reports the target version until it exits, so wait
                        // for the restarted process ("done"/"idle" after a
                        // gap) instead of trusting the first health response.
                        if (!reinstall)
                        {
                            var health = await _client.GetHealthAsync(ct);
                            if (health != null && VersionMatches(target, health.Version))
                            {
                                FinishServerUpdate(reinstall, target, health.Version);
                                return;
                            }
                        }
                    }
                    else if (current.State == "done")
                    {
                        var health = await _client.GetHealthAsync(ct);
                        if (target.Length == 0 ||
                            VersionMatches(target, current.Version) ||
                            (health != null && VersionMatches(target, health.Version)))
                        {
                            FinishServerUpdate(reinstall, target, health?.Version, current.Version);
                            return;
                        }
                    }
                }

                await Task.Delay(350, ct);
                try
                {
                    current = await _client.GetUpdateStatusAsync(ct);
                }
                catch (ServerUpdateException ex)
                {
                    lastError = ex.Message;
                    current = null;
                    var health = await _client.GetHealthAsync(ct);
                    if (health == null) sawGap = true;
                    if (health != null && VersionMatches(target, health.Version) && (!reinstall || sawGap))
                    {
                        FinishServerUpdate(reinstall, target, health.Version);
                        return;
                    }
                    SetProgress(100, "Очікування перезапуску сервера…", ProgressKind.Normal);
                }
            }

            var detail = lastError.Length > 0 ? $" ({lastError})" : "";
            var action = reinstall ? "перевстановлення" : "оновлення";
            ShowServerError(restarted
                ? $"Сервер не повернувся після {action}{detail}"
                : $"Оновлення сервера не завершилося вчасно{detail}");
        }
        catch (OperationCanceledException)
        {
            // dialog closed
        }
        catch (Exception ex)
        {
            if (_closed) return;
            ShowServerError(ex.Message);
        }
    }

    private void FinishServerUpdate(bool reinstall, params string?[] versionCandidates)
    {
        var version = FirstNonEmpty(versionCandidates);
        _updating = false;
        _doneState = "server";
        UpdateApplied = true;
        if (version.Length > 0) _serverVersionHint = version;
        _serverRadio.Content = ServerRadioText();
        _introText.Text = $"Клієнт {_clientCurrent} · сервер {(version.Length > 0 ? version : "—")} ({(reinstall ? "перевстановлено" : "оновлено")}).";
        SetProgress(100, reinstall
            ? $"Сервер перевстановлено (версія {(version.Length > 0 ? version : "—")}). Сервер перезапущено."
            : $"Сервер оновлено до {(version.Length > 0 ? version : "—")}. Сервер перезапущено.", ProgressKind.Success);
        _updateButton.IsEnabled = false;
        _pageButton.IsEnabled = false;
        _closeButton.Content = "Закрити";
        _closeButton.IsEnabled = true;
    }

    private void ShowServerError(string message)
    {
        if (_closed) return;
        _doneState = "";
        SetBusy(false);
        RefreshView();
        SetProgress(0, $"Помилка оновлення сервера: {message}", ProgressKind.Error);
        _closeButton.Content = "Закрити";
        _closeButton.IsEnabled = true;
    }

    /* ------------------------------------------------------------------ */
    /* client update (silent Windows installer)                            */
    /* ------------------------------------------------------------------ */

    private async Task RunClientUpdateAsync(string version, EntryView entry, bool reinstall)
    {
        if (!_selfUpdateOk)
        {
            ShowClientError(_selfUpdateReason);
            return;
        }

        SetBusy(true);
        SetProgress(0, reinstall
            ? $"Підготовка перевстановлення клієнта ({version})…"
            : $"Підготовка оновлення клієнта до {version}…", ProgressKind.Normal);
        var ct = BeginBusy();
        string? tempDir = null;
        var launched = false;
        try
        {
            var assetName = Path.GetFileName(
                string.IsNullOrWhiteSpace(entry.AssetName) ? ClientAsset : entry.AssetName);
            if (string.IsNullOrWhiteSpace(assetName)) assetName = ClientAsset;

            tempDir = Path.Combine(Path.GetTempPath(), "SdrScanUpdate-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(tempDir);
            var installerPath = Path.Combine(tempDir, assetName);

            var downloadProgress = new Progress<double>(pct =>
            {
                if (_closed) return;
                var mapped = Math.Clamp(2 + pct * 0.78, 2, 80);
                SetProgress(mapped,
                    $"Завантаження {assetName}… {Math.Clamp(pct, 0, 100):0}%", ProgressKind.Normal);
            });
            await UpdateChecker.DownloadFileAsync(entry.Download, installerPath, downloadProgress, ct);
            ct.ThrowIfCancellationRequested();

            SetProgress(82, "Перевірка цілісності…", ProgressKind.Normal);
            if (!string.IsNullOrWhiteSpace(entry.ChecksumUrl))
            {
                var expected = await UpdateChecker.GetExpectedChecksumAsync(entry.ChecksumUrl, assetName, ct);
                if (!string.IsNullOrWhiteSpace(expected))
                {
                    var actual = await UpdateChecker.ComputeSha256Async(installerPath, ct);
                    if (!string.Equals(actual, expected, StringComparison.OrdinalIgnoreCase))
                        throw new UpdateCheckException("Контрольна сума завантаженого файлу не збігається");
                }
            }
            ct.ThrowIfCancellationRequested();

            SetProgress(88, "Запуск інсталятора оновлення…", ProgressKind.Normal);
            try
            {
                Process.Start(new ProcessStartInfo
                {
                    UseShellExecute = true,
                    Verb = "runas",
                    FileName = installerPath,
                    Arguments = InstallerArguments,
                });
            }
            catch (System.ComponentModel.Win32Exception ex) when (ex.NativeErrorCode == 1223)
            {
                throw new UpdateCheckException(
                    "Оновлення скасовано: запит прав адміністратора відхилено. Спробуйте ще раз.");
            }
            catch (Exception ex)
            {
                throw new UpdateCheckException("Не вдалося запустити інсталятор оновлення: " + ex.Message);
            }

            launched = true;
            ClientUpdateStarted = true;
            _updating = false;
            _doneState = "client";
            SetProgress(100, reinstall
                ? $"Інсталятор перевстановлення версії {version} запущено. Клієнт перезапуститься…"
                : $"Інсталятор оновлення до {version} запущено. Клієнт перезапуститься…",
                ProgressKind.Success);
            _closeButton.Content = "Закрити";
            _closeButton.IsEnabled = true;
            await Task.Delay(350);
            Application.Current?.Shutdown();
        }
        catch (OperationCanceledException)
        {
            if (!launched && tempDir != null) TryDeleteDirectory(tempDir);
        }
        catch (Exception ex)
        {
            if (!launched && tempDir != null) TryDeleteDirectory(tempDir);
            if (_closed) return;
            ShowClientError(ex.Message);
        }
    }

    private void ShowClientError(string message)
    {
        if (_closed) return;
        _doneState = "";
        SetBusy(false);
        RefreshView();
        SetProgress(0, $"Помилка оновлення клієнта: {message}", ProgressKind.Error);
        _closeButton.Content = "Закрити";
        _closeButton.IsEnabled = true;
    }

    private static void TryDeleteDirectory(string path)
    {
        try
        {
            if (Directory.Exists(path)) Directory.Delete(path, recursive: true);
        }
        catch
        {
            // best effort: the installer may still hold a file handle
        }
    }
}
