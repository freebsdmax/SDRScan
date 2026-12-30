// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace SdrScan.Wpf;

/// <summary>Modal dark dialog: choose one or several receivers for raw IQ recording.</summary>
internal sealed class IqDeviceDialog : Window
{
    private readonly List<(IqRecordDevice Device, CheckBox Box)> _items = new();
    private readonly List<IqRecordDevice> _devices;

    public IReadOnlyList<IqRecordDevice> SelectedDevices { get; private set; } = Array.Empty<IqRecordDevice>();
    public IqRecordDevice? SelectedDevice => SelectedDevices.Count > 0 ? SelectedDevices[0] : null;

    public IqDeviceDialog(IReadOnlyList<IqRecordDevice> devices)
    {
        _devices = new List<IqRecordDevice>(devices);
        Title = "Вибір приймачів для запису IQ";
        Width = 620;
        SizeToContent = SizeToContent.Height;
        MinHeight = 280;
        MaxHeight = 600;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        WindowStyle = WindowStyle.None;
        ResizeMode = ResizeMode.NoResize;
        ShowInTaskbar = false;
        Background = new SolidColorBrush(Color.FromRgb(0x0B, 0x10, 0x16));
        Foreground = new SolidColorBrush(Color.FromRgb(0xE6, 0xED, 0xF3));
        FontFamily = new FontFamily("Segoe UI");
        FontSize = 13;

        var card = new SolidColorBrush(Color.FromRgb(0x14, 0x1C, 0x26));
        var card2 = new SolidColorBrush(Color.FromRgb(0x1B, 0x25, 0x32));
        var line = new SolidColorBrush(Color.FromRgb(0x24, 0x31, 0x3F));
        var muted = new SolidColorBrush(Color.FromRgb(0x8B, 0x98, 0xA5));
        var text = new SolidColorBrush(Color.FromRgb(0xE6, 0xED, 0xF3));
        var accent = new SolidColorBrush(Color.FromRgb(0x4C, 0x9A, 0xFF));

        var root = new Grid();
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(40) });
        root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        // title bar (draggable)
        var titleBar = new Border
        {
            Background = card,
            BorderBrush = line,
            BorderThickness = new Thickness(0, 0, 0, 1),
        };
        titleBar.MouseLeftButtonDown += (_, e) =>
        {
            if (e.ButtonState == MouseButtonState.Pressed) DragMove();
        };
        var titleText = new TextBlock
        {
            Text = "Вибір приймачів для запису IQ",
            FontSize = 12,
            FontWeight = FontWeights.SemiBold,
            Foreground = text,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(14, 0, 50, 0),
        };
        titleBar.Child = titleText;
        Grid.SetRow(titleBar, 0);
        root.Children.Add(titleBar);

        var hint = new TextBlock
        {
            Text = "Позначте один або кілька приймачів — кожен писатиме власний сирий IQ (cu8) у файл із діапазоном частот у назві:",
            Foreground = muted,
            FontSize = 11.5,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(16, 14, 16, 8),
        };
        Grid.SetRow(hint, 1);
        root.Children.Add(hint);

        var listPanel = new StackPanel
        {
            Background = card2,
            Margin = new Thickness(16, 0, 16, 12),
        };
        for (var i = 0; i < _devices.Count; i++)
        {
            var d = _devices[i];
            var label = FormatDevice(d);
            var box = new CheckBox
            {
                Content = label,
                Foreground = text,
                FontSize = 12.5,
                Padding = new Thickness(9, 8, 9, 8),
                Margin = new Thickness(0, 0, 0, i == _devices.Count - 1 ? 0 : 1),
                Background = Brushes.Transparent,
                ToolTip = label,
                IsChecked = i == 0,
            };
            _items.Add((d, box));
            listPanel.Children.Add(box);
        }
        var scroll = new ScrollViewer
        {
            Content = listPanel,
            BorderBrush = line,
            BorderThickness = new Thickness(1),
            Background = card2,
            MinHeight = 120,
            MaxHeight = 310,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            Margin = new Thickness(16, 0, 16, 12),
        };
        Grid.SetRow(scroll, 2);
        root.Children.Add(scroll);

        var buttons = new Grid
        {
            Margin = new Thickness(16, 0, 16, 14),
        };
        buttons.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        buttons.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        buttons.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

        var allBtn = new Button
        {
            Content = "Усі приймачі",
            MinWidth = 120,
            Height = 30,
            Background = card2,
            Foreground = text,
            BorderBrush = line,
            HorizontalAlignment = HorizontalAlignment.Left,
        };
        allBtn.Click += (_, _) =>
        {
            foreach (var item in _items) item.Box.IsChecked = true;
        };
        Grid.SetColumn(allBtn, 0);
        buttons.Children.Add(allBtn);

        var right = new StackPanel { Orientation = Orientation.Horizontal };
        var cancel = new Button
        {
            Content = "Скасувати",
            MinWidth = 100,
            Height = 30,
            Margin = new Thickness(0, 0, 8, 0),
            Background = card2,
            Foreground = text,
            BorderBrush = line,
        };
        cancel.Click += (_, _) =>
        {
            SelectedDevices = Array.Empty<IqRecordDevice>();
            DialogResult = false;
        };
        var ok = new Button
        {
            Content = "Почати запис IQ",
            MinWidth = 150,
            Height = 30,
            Background = accent,
            Foreground = Brushes.White,
            BorderBrush = accent,
            FontWeight = FontWeights.SemiBold,
        };
        ok.Click += (_, _) => Accept();
        right.Children.Add(cancel);
        right.Children.Add(ok);
        Grid.SetColumn(right, 2);
        buttons.Children.Add(right);

        Grid.SetRow(buttons, 3);
        root.Children.Add(buttons);

        Content = root;
        PreviewKeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape)
            {
                SelectedDevices = Array.Empty<IqRecordDevice>();
                DialogResult = false;
                e.Handled = true;
            }
            else if (e.Key == Key.Enter)
            {
                Accept();
                e.Handled = true;
            }
        };
    }

    private void Accept()
    {
        var selected = new List<IqRecordDevice>();
        foreach (var item in _items)
        {
            if (item.Box.IsChecked == true) selected.Add(item.Device);
        }
        if (selected.Count == 0) return;
        SelectedDevices = selected;
        DialogResult = true;
    }

    internal static string FormatRange(double centerHz, double rate)
    {
        if (centerHz > 0 && rate > 0)
        {
            var low = Math.Max(0.0, centerHz - rate / 2.0) / 1e6;
            var high = (centerHz + rate / 2.0) / 1e6;
            return $"{low:0.0000}–{high:0.0000} МГц";
        }
        return centerHz > 0 ? $"{centerHz / 1e6:0.0000} МГц" : "центр ?";
    }

    internal static string FormatDevice(IqRecordDevice d)
    {
        var rate = d.SampleRate >= 1_000_000
            ? $"{d.SampleRate / 1_000_000:0.###} MS/s"
            : d.SampleRate > 0 ? $"{d.SampleRate / 1000.0:0.#} кГц" : "?";
        var range = FormatRange(d.CenterHz, d.SampleRate);
        var parts = new List<string> { string.IsNullOrWhiteSpace(d.Name) ? d.Id : d.Name };
        if (!string.IsNullOrWhiteSpace(d.Driver)) parts.Add(d.Driver);
        parts.Add(rate);
        parts.Add(range);
        return string.Join(" · ", parts);
    }
}
