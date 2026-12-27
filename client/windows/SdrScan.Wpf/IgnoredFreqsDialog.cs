// SPDX-License-Identifier: GPL-3.0-or-later
using System.Collections.ObjectModel;
using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Data;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Shell;

namespace SdrScan.Wpf;

/// <summary>Dark, app-themed editor for frequencies scanned but never recorded.</summary>
public sealed class IgnoredFreqsDialog : Window
{
    private sealed class Entry
    {
        public long Freq { get; init; }
        public string Display => (Freq / 1e6).ToString("0.0000", CultureInfo.InvariantCulture) + " МГц";
        public ICommand? RemoveCommand { get; set; }
        public override string ToString() => Display;
    }

    private sealed class RelayCommand : ICommand
    {
        private readonly Action<object?> _execute;
        public RelayCommand(Action<object?> execute) => _execute = execute;
        public event EventHandler? CanExecuteChanged { add { } remove { } }
        public bool CanExecute(object? parameter) => true;
        public void Execute(object? parameter) => _execute(parameter);
    }

    // Same palette as App.xaml / MainWindow.xaml.
    private static readonly Brush Bg = Freeze(Color.FromRgb(0x0B, 0x10, 0x16));
    private static readonly Brush Card = Freeze(Color.FromRgb(0x14, 0x1C, 0x26));
    private static readonly Brush Card2 = Freeze(Color.FromRgb(0x1B, 0x25, 0x32));
    private static readonly Brush Line = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush Fg = Freeze(Color.FromRgb(0xE6, 0xED, 0xF3));
    private static readonly Brush Muted = Freeze(Color.FromRgb(0x8B, 0x98, 0xA5));
    private static readonly Brush Accent = Freeze(Color.FromRgb(0x39, 0xD9, 0x8A));
    private static readonly Brush PrimaryBg = Freeze(Color.FromRgb(0x2A, 0xA7, 0x6B));
    private static readonly Brush PrimaryFg = Freeze(Color.FromRgb(0x04, 0x11, 0x0A));
    private static readonly Brush SelectedBg = Freeze(Color.FromRgb(0x1F, 0x3A, 0x2C));
    private static readonly Brush SelectedLine = Freeze(Color.FromRgb(0x2F, 0x6F, 0x4E));
    private static readonly Brush HoverBg = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush PressedBg = Freeze(Color.FromRgb(0x2B, 0x3B, 0x4E));
    private static readonly Brush Danger = Freeze(Color.FromRgb(0xFF, 0x5D, 0x5D));
    private static readonly Brush DangerBg = Freeze(Color.FromRgb(0x2A, 0x14, 0x14));
    private static readonly Brush DangerLine = Freeze(Color.FromRgb(0x7A, 0x2E, 0x38));

    private readonly ObservableCollection<Entry> _entries = new();
    private readonly ListBox _list = new();
    private readonly TextBox _input = new();
    private readonly TextBlock _hint = new();
    private readonly TextBlock _emptyText = new();
    private readonly Button _clearButton;

    public IReadOnlyList<long> ResultFreqs { get; private set; } = Array.Empty<long>();

    public IgnoredFreqsDialog(IEnumerable<long> freqs, Window owner)
    {
        Owner = owner;
        Title = "Пропущені частоти";
        Width = 470;
        Height = 540;
        MinWidth = 430;
        MinHeight = 480;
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

        WindowChrome.SetWindowChrome(this, new WindowChrome
        {
            CaptionHeight = 40,
            ResizeBorderThickness = new Thickness(6),
            GlassFrameThickness = new Thickness(0),
            CornerRadius = new CornerRadius(0),
            UseAeroCaptionButtons = false,
        });

        foreach (var freq in freqs.Distinct().OrderBy(v => v))
            _entries.Add(CreateEntry(freq));

        var root = new Grid();
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(40) });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });

        // Dark custom title bar, matching the main window and IQ manager.
        var titleBar = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(0, 0, 0, 1),
        };
        var titleGrid = new Grid();
        titleGrid.Children.Add(new TextBlock
        {
            Text = "Пропущені частоти",
            FontSize = 12,
            FontWeight = FontWeights.SemiBold,
            Foreground = Fg,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(14, 0, 50, 0),
        });
        var titleClose = MakeButton("\uE8BB", ButtonKind.Caption, 0);
        titleClose.Width = 46;
        titleClose.Height = 40;
        titleClose.HorizontalAlignment = HorizontalAlignment.Right;
        titleClose.VerticalAlignment = VerticalAlignment.Top;
        titleClose.Focusable = false;
        titleClose.ToolTip = "Закрити";
        WindowChrome.SetIsHitTestVisibleInChrome(titleClose, true);
        titleClose.Click += (_, _) => Close();
        titleGrid.Children.Add(titleClose);
        titleBar.Child = titleGrid;
        Grid.SetRow(titleBar, 0);
        root.Children.Add(titleBar);

        var content = new Grid { Margin = new Thickness(14) };
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        content.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        var intro = new TextBlock
        {
            Text = "Ці частоти сканер і далі бачить на спектрі та перевіряє, але не створює для них нових записів.",
            Foreground = Muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 0, 0, 10),
        };
        Grid.SetRow(intro, 0);
        content.Children.Add(intro);

        // List card
        var listCard = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(6),
        };
        var listGrid = new Grid();
        _list.ItemsSource = _entries;
        _list.Background = Brushes.Transparent;
        _list.BorderThickness = new Thickness(0);
        _list.Foreground = Fg;
        _list.Padding = new Thickness(0);
        _list.SelectionMode = SelectionMode.Extended;
        _list.ItemContainerStyle = MakeListRowStyle();
        _list.ItemTemplate = MakeListTemplate();
        var scrollStyle = MakeScrollBarStyle();
        Resources[typeof(ScrollBar)] = scrollStyle;
        _list.Resources[typeof(ScrollBar)] = scrollStyle;
        _list.KeyDown += (_, e) =>
        {
            if (e.Key == Key.Delete)
            {
                RemoveSelected();
                e.Handled = true;
            }
        };
        _list.MouseDoubleClick += (_, _) => RemoveSelected();
        listGrid.Children.Add(_list);

        _emptyText.Text = "Список порожній — жодна частота не пропускається.";
        _emptyText.Foreground = Muted;
        _emptyText.FontSize = 11;
        _emptyText.TextAlignment = TextAlignment.Center;
        _emptyText.TextWrapping = TextWrapping.Wrap;
        _emptyText.VerticalAlignment = VerticalAlignment.Center;
        _emptyText.HorizontalAlignment = HorizontalAlignment.Center;
        _emptyText.Margin = new Thickness(14);
        _emptyText.IsHitTestVisible = false;
        listGrid.Children.Add(_emptyText);
        listCard.Child = listGrid;
        Grid.SetRow(listCard, 1);
        content.Children.Add(listCard);

        // Add-frequency card
        var addCard = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(10),
            Margin = new Thickness(0, 10, 0, 0),
        };
        var addGrid = new Grid();
        addGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        addGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        addGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

        var inputLabel = new TextBlock
        {
            Text = "Частота, МГц",
            Foreground = Muted,
            FontSize = 11,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 8, 0),
        };
        Grid.SetColumn(inputLabel, 0);
        addGrid.Children.Add(inputLabel);

        _input.Height = 32;
        _input.Background = Card2;
        _input.Foreground = Fg;
        _input.CaretBrush = Fg;
        _input.SelectionBrush = SelectedLine;
        _input.BorderBrush = Line;
        _input.BorderThickness = new Thickness(1);
        _input.Padding = new Thickness(0);
        _input.FontSize = 13;
        _input.VerticalContentAlignment = VerticalAlignment.Center;
        _input.Template = MakeInputTemplate();
        _input.ToolTip = "Наприклад: 91.4 або 105.300";
        _input.KeyDown += (_, e) =>
        {
            if (e.Key == Key.Enter)
            {
                AddFromInput();
                e.Handled = true;
            }
        };
        Grid.SetColumn(_input, 1);
        addGrid.Children.Add(_input);

        var addBtn = MakeButton("Додати", ButtonKind.Primary, 0);
        addBtn.Margin = new Thickness(8, 0, 0, 0);
        addBtn.Height = 32;
        addBtn.MinWidth = 78;
        addBtn.Click += (_, _) => AddFromInput();
        Grid.SetColumn(addBtn, 2);
        addGrid.Children.Add(addBtn);
        addCard.Child = addGrid;
        Grid.SetRow(addCard, 2);
        content.Children.Add(addCard);

        _hint.Foreground = Muted;
        _hint.FontSize = 11;
        _hint.TextWrapping = TextWrapping.Wrap;
        _hint.Margin = new Thickness(2, 8, 2, 0);
        Grid.SetRow(_hint, 3);
        content.Children.Add(_hint);

        var footer = new Grid { Margin = new Thickness(0, 12, 0, 0) };
        footer.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        footer.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

        _clearButton = MakeButton("Очистити все", ButtonKind.Danger, 0);
        _clearButton.Height = 32;
        _clearButton.HorizontalAlignment = HorizontalAlignment.Left;
        _clearButton.Click += (_, _) =>
        {
            _entries.Clear();
            _list.SelectedItems.Clear();
            UpdateHint("Список очищено.");
        };
        footer.Children.Add(_clearButton);

        var actions = new StackPanel { Orientation = Orientation.Horizontal };
        var cancelBtn = MakeButton("Скасувати", ButtonKind.Neutral, 0);
        cancelBtn.Height = 32;
        cancelBtn.MinWidth = 88;
        cancelBtn.Margin = new Thickness(8, 0, 0, 0);
        cancelBtn.Click += (_, _) => { DialogResult = false; };
        var okBtn = MakeButton("Зберегти", ButtonKind.Primary, 0);
        okBtn.Height = 32;
        okBtn.MinWidth = 96;
        okBtn.Margin = new Thickness(8, 0, 0, 0);
        okBtn.IsDefault = true;
        okBtn.Click += (_, _) =>
        {
            ResultFreqs = _entries.Select(item => item.Freq).Distinct().OrderBy(v => v).ToList();
            DialogResult = true;
        };
        actions.Children.Add(cancelBtn);
        actions.Children.Add(okBtn);
        Grid.SetColumn(actions, 1);
        footer.Children.Add(actions);
        Grid.SetRow(footer, 4);
        content.Children.Add(footer);

        Grid.SetRow(content, 1);
        root.Children.Add(content);
        Content = root;

        PreviewKeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape)
            {
                DialogResult = false;
                e.Handled = true;
            }
        };

        RefreshState();
    }

    private static Brush Freeze(Color color)
    {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
    }

    private enum ButtonKind
    {
        Neutral,
        Primary,
        Danger,
        Caption,
    }

    private static Button MakeButton(string text, ButtonKind kind, double marginLeft)
    {
        Brush hoverBg = HoverBg;
        Brush pressedBg = PressedBg;
        Brush hoverBorder = Freeze(Color.FromRgb(0x3A, 0x50, 0x68));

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
            case ButtonKind.Danger:
                button.Background = DangerBg;
                button.BorderBrush = DangerLine;
                button.Foreground = Danger;
                hoverBg = Freeze(Color.FromRgb(0x34, 0x19, 0x1A));
                pressedBg = Freeze(Color.FromRgb(0x3F, 0x1D, 0x1F));
                hoverBorder = Danger;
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

    private static ControlTemplate MakeInputTemplate()
    {
        var border = new FrameworkElementFactory(typeof(Border), "Bd");
        border.SetValue(Border.BackgroundProperty, new TemplateBindingExtension(Control.BackgroundProperty));
        border.SetValue(Border.BorderBrushProperty, new TemplateBindingExtension(Control.BorderBrushProperty));
        border.SetValue(Border.BorderThicknessProperty, new TemplateBindingExtension(Control.BorderThicknessProperty));
        border.SetValue(Border.CornerRadiusProperty, new CornerRadius(8));
        border.SetValue(Border.SnapsToDevicePixelsProperty, true);

        var scroll = new FrameworkElementFactory(typeof(ScrollViewer), "PART_ContentHost");
        scroll.SetValue(FrameworkElement.MarginProperty, new Thickness(8, 0, 8, 0));
        scroll.SetValue(FrameworkElement.VerticalAlignmentProperty, VerticalAlignment.Center);
        scroll.SetValue(ScrollViewer.HorizontalScrollBarVisibilityProperty, ScrollBarVisibility.Hidden);
        scroll.SetValue(ScrollViewer.VerticalScrollBarVisibilityProperty, ScrollBarVisibility.Hidden);
        border.AppendChild(scroll);

        var template = new ControlTemplate(typeof(TextBox)) { VisualTree = border };
        var focus = new Trigger { Property = UIElement.IsFocusedProperty, Value = true };
        focus.Setters.Add(new Setter(Border.BorderBrushProperty, SelectedLine, "Bd"));
        template.Triggers.Add(focus);
        return template;
    }

    private static Style MakeListRowStyle()
    {
        var style = new Style(typeof(ListBoxItem));
        style.Setters.Add(new Setter(Control.ForegroundProperty, Fg));
        style.Setters.Add(new Setter(Control.BackgroundProperty, Brushes.Transparent));
        style.Setters.Add(new Setter(Control.BorderBrushProperty, Brushes.Transparent));
        style.Setters.Add(new Setter(Control.PaddingProperty, new Thickness(10, 7, 10, 7)));
        style.Setters.Add(new Setter(FrameworkElement.MarginProperty, new Thickness(0, 0, 0, 2)));
        style.Setters.Add(new Setter(Control.FocusVisualStyleProperty, null));
        style.Setters.Add(new Setter(Control.HorizontalContentAlignmentProperty, HorizontalAlignment.Stretch));

        var border = new FrameworkElementFactory(typeof(Border), "Bd");
        border.SetValue(Border.BackgroundProperty, Brushes.Transparent);
        border.SetValue(Border.BorderBrushProperty, Brushes.Transparent);
        border.SetValue(Border.BorderThicknessProperty, new Thickness(1));
        border.SetValue(Border.CornerRadiusProperty, new CornerRadius(7));
        border.SetValue(Border.PaddingProperty, new TemplateBindingExtension(Control.PaddingProperty));
        border.SetValue(Border.SnapsToDevicePixelsProperty, true);

        var presenter = new FrameworkElementFactory(typeof(ContentPresenter));
        presenter.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
        presenter.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Stretch);
        border.AppendChild(presenter);

        var template = new ControlTemplate(typeof(ListBoxItem)) { VisualTree = border };
        var hover = new Trigger { Property = UIElement.IsMouseOverProperty, Value = true };
        hover.Setters.Add(new Setter(Border.BackgroundProperty, Card2, "Bd"));
        template.Triggers.Add(hover);

        var selected = new Trigger { Property = ListBoxItem.IsSelectedProperty, Value = true };
        selected.Setters.Add(new Setter(Border.BackgroundProperty, SelectedBg, "Bd"));
        selected.Setters.Add(new Setter(Border.BorderBrushProperty, SelectedLine, "Bd"));
        template.Triggers.Add(selected);

        style.Setters.Add(new Setter(Control.TemplateProperty, template));
        return style;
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

    private static DataTemplate MakeListTemplate()
    {
        var panel = new FrameworkElementFactory(typeof(DockPanel));
        var remove = new FrameworkElementFactory(typeof(Button));
        remove.SetValue(DockPanel.DockProperty, Dock.Right);
        remove.SetValue(ContentControl.ContentProperty, "✕");
        remove.SetValue(FrameworkElement.WidthProperty, 26.0);
        remove.SetValue(FrameworkElement.HeightProperty, 24.0);
        remove.SetValue(Control.PaddingProperty, new Thickness(0));
        remove.SetValue(Control.BackgroundProperty, Brushes.Transparent);
        remove.SetValue(Control.ForegroundProperty, Muted);
        remove.SetValue(Control.BorderThicknessProperty, new Thickness(0));
        remove.SetValue(FrameworkElement.MarginProperty, new Thickness(6, 0, 0, 0));
        remove.SetValue(FrameworkElement.CursorProperty, Cursors.Hand);
        remove.SetValue(FrameworkElement.FocusableProperty, false);
        remove.SetValue(FrameworkElement.ToolTipProperty, "Видалити цю частоту");
        remove.SetValue(Control.TemplateProperty, MakeRowDeleteTemplate());
        remove.SetBinding(Button.CommandProperty, new Binding(nameof(Entry.RemoveCommand)));
        panel.AppendChild(remove);

        var text = new FrameworkElementFactory(typeof(TextBlock));
        text.SetBinding(TextBlock.TextProperty, new Binding(nameof(Entry.Display)));
        text.SetValue(TextBlock.ForegroundProperty, Fg);
        text.SetValue(TextBlock.FontSizeProperty, 13.0);
        text.SetValue(TextBlock.VerticalAlignmentProperty, VerticalAlignment.Center);
        panel.AppendChild(text);
        var template = new DataTemplate { VisualTree = panel };
        template.Seal();
        return template;
    }

    private static ControlTemplate MakeRowDeleteTemplate()
    {
        var border = new FrameworkElementFactory(typeof(Border), "Bd");
        border.SetValue(Border.BackgroundProperty, Brushes.Transparent);
        border.SetValue(Border.CornerRadiusProperty, new CornerRadius(6));
        var presenter = new FrameworkElementFactory(typeof(ContentPresenter));
        presenter.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Center);
        presenter.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
        border.AppendChild(presenter);
        var template = new ControlTemplate(typeof(Button)) { VisualTree = border };
        var hover = new Trigger { Property = UIElement.IsMouseOverProperty, Value = true };
        hover.Setters.Add(new Setter(Border.BackgroundProperty, DangerBg, "Bd"));
        hover.Setters.Add(new Setter(Control.ForegroundProperty, Danger));
        template.Triggers.Add(hover);
        return template;
    }

    private Entry CreateEntry(long freq)
    {
        var entry = new Entry { Freq = freq };
        entry.RemoveCommand = new RelayCommand(_ => RemoveEntry(entry));
        return entry;
    }

    private void RemoveEntry(Entry entry)
    {
        if (_entries.Remove(entry))
            UpdateHint($"Видалено {entry.Display}");
    }

    private void RefreshState()
    {
        _emptyText.Visibility = _entries.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        _list.Visibility = _entries.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
        _clearButton.IsEnabled = _entries.Count > 0;
        if (string.IsNullOrEmpty(_hint.Text) || _hint.Text.StartsWith("Пропущено", StringComparison.Ordinal))
        {
            _hint.Text = _entries.Count == 0
                ? string.Empty
                : $"Пропущено частот: {_entries.Count}";
        }
    }

    private void UpdateHint(string text)
    {
        _hint.Text = string.IsNullOrEmpty(text)
            ? (_entries.Count == 0 ? string.Empty : $"Пропущено частот: {_entries.Count}")
            : $"{text}  У списку: {_entries.Count}.";
        RefreshState();
    }

    private void AddFromInput()
    {
        var text = _input.Text.Trim().Replace(',', '.');
        if (!double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out var mhz)
            || !double.IsFinite(mhz) || mhz <= 0.0 || mhz > 9000.0)
        {
            UpdateHint("Введіть частоту в МГц, наприклад 91.4 або 105.300");
            _input.Focus();
            _input.SelectAll();
            return;
        }
        var freq = (long)Math.Round(mhz * 1_000_000.0);
        if (_entries.Any(item => item.Freq == freq))
        {
            UpdateHint("Така частота вже у списку");
            _input.SelectAll();
            return;
        }
        var entry = CreateEntry(freq);
        var index = 0;
        while (index < _entries.Count && _entries[index].Freq < freq) index++;
        _entries.Insert(index, entry);
        _list.SelectedItem = entry;
        _list.ScrollIntoView(entry);
        _input.Clear();
        UpdateHint($"Додано {entry.Display}");
    }

    private void RemoveSelected()
    {
        var selected = _list.SelectedItems.Cast<Entry>().ToList();
        if (selected.Count == 0 && _list.SelectedItem is Entry current)
            selected.Add(current);
        if (selected.Count == 0) return;
        foreach (var item in selected)
            _entries.Remove(item);
        UpdateHint($"Видалено частот: {selected.Count}");
    }
}
