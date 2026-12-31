// SPDX-License-Identifier: GPL-3.0-or-later
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shell;

namespace SdrScan.Wpf;

internal enum IqManageAction
{
    Cancel,
    SyncSelected,
    DeleteServerSelected,
    DeleteClientSelected,
}

/// <summary>Dark dialog for deleting selected (or all) saved IQ recordings.</summary>
internal sealed class IqManageDialog : Window
{
    public IqManageAction Action { get; private set; } = IqManageAction.Cancel;
    public List<string> SelectedIds { get; } = new();

    private IReadOnlyList<IqRecordingRow> _items;
    private readonly List<CheckBox> _checks = new();
    private readonly StackPanel _listStack;
    private readonly Button _syncSelected;
    private readonly Button _deleteServerSelected;
    private readonly Button _deleteClientSelected;
    private readonly TextBlock _countText;
    private readonly TextBlock _statusText;
    private readonly Border _confirmOverlay;
    private readonly TextBlock _confirmTitle;
    private readonly TextBlock _confirmMessage;
    private readonly Func<IReadOnlyList<IqRecordingRow>, IReadOnlyList<string>, Action<string>,
        Task<IReadOnlyList<IqRecordingRow>>>? _syncAction;
    private List<string> _pendingIds = new();
    private IqManageAction _pendingAction = IqManageAction.Cancel;
    private bool _syncingChecks;
    private bool _busy;

    public IqManageDialog(IReadOnlyList<IqRecordingRow> items,
        string serverDir = "", string clientDir = "",
        Func<IReadOnlyList<IqRecordingRow>, IReadOnlyList<string>, Action<string>,
            Task<IReadOnlyList<IqRecordingRow>>>? syncAction = null)
    {
        _items = items;
        _syncAction = syncAction;

        Title = "Керування IQ-записами";
        Width = 820;
        Height = 520;
        MinWidth = 700;
        MinHeight = 380;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        WindowStyle = WindowStyle.None;
        ResizeMode = ResizeMode.CanResize;
        ShowInTaskbar = false;
        Background = new SolidColorBrush(Color.FromRgb(0x0B, 0x10, 0x16));
        Foreground = new SolidColorBrush(Color.FromRgb(0xE6, 0xED, 0xF3));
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

        var card = new SolidColorBrush(Color.FromRgb(0x14, 0x1C, 0x26));
        var card2 = new SolidColorBrush(Color.FromRgb(0x1B, 0x25, 0x32));
        var line = new SolidColorBrush(Color.FromRgb(0x24, 0x31, 0x3F));
        var text = new SolidColorBrush(Color.FromRgb(0xE6, 0xED, 0xF3));
        var muted = new SolidColorBrush(Color.FromRgb(0x8B, 0x98, 0xA5));
        var danger = new SolidColorBrush(Color.FromRgb(0xFF, 0x5D, 0x5D));
        var dangerBg = new SolidColorBrush(Color.FromRgb(0x2A, 0x14, 0x14));
        var dangerLine = new SolidColorBrush(Color.FromRgb(0x7A, 0x2E, 0x38));

        var root = new Grid();
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(40) });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });

        // Dark custom title bar, consistent with the main window.
        var titleBar = new Border
        {
            Background = card,
            BorderBrush = line,
            BorderThickness = new Thickness(0, 0, 0, 1),
        };
        var titleGrid = new Grid();
        titleGrid.Children.Add(new TextBlock
        {
            Text = "Керування IQ-записами",
            FontSize = 12,
            FontWeight = FontWeights.SemiBold,
            Foreground = text,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(14, 0, 50, 0),
        });
        var titleClose = new Button
        {
            Content = "\uE8BB",
            FontFamily = new FontFamily("Segoe MDL2 Assets"),
            FontSize = 10,
            Width = 30,
            Height = 26,
            Padding = new Thickness(0),
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Top,
            Margin = new Thickness(0, 7, 7, 0),
            Focusable = false,
            ToolTip = "Закрити",
        };
        AutomationProperties.SetAutomationId(titleClose, "IqManageTitleClose");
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

        var topRow = new Grid();
        topRow.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        topRow.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        topRow.Children.Add(new TextBlock
        {
            Text = "Позначте IQ-записи (у дужках — де зараз лежить файл):\n" +
                   $"Сервер: {(string.IsNullOrWhiteSpace(serverDir) ? "—" : serverDir)}\n" +
                   $"Клієнт: {(string.IsNullOrWhiteSpace(clientDir) ? "—" : clientDir)}",
            Foreground = muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center,
        });
        var selectButtons = new StackPanel { Orientation = Orientation.Horizontal };
        var selectAll = new Button
        {
            Content = "Вибрати всі",
            FontSize = 10,
            Padding = new Thickness(7, 2, 7, 2),
            IsEnabled = _items.Count > 0,
        };
        AutomationProperties.SetAutomationId(selectAll, "IqManageSelectAll");
        selectAll.Click += (_, _) => SetAllChecked(true);
        var clearAll = new Button
        {
            Content = "Зняти вибір",
            FontSize = 10,
            Padding = new Thickness(7, 2, 7, 2),
            Margin = new Thickness(5, 0, 0, 0),
            IsEnabled = _items.Count > 0,
        };
        AutomationProperties.SetAutomationId(clearAll, "IqManageClearAll");
        clearAll.Click += (_, _) => SetAllChecked(false);
        selectButtons.Children.Add(selectAll);
        selectButtons.Children.Add(clearAll);
        Grid.SetColumn(selectButtons, 1);
        topRow.Children.Add(selectButtons);
        Grid.SetRow(topRow, 0);
        content.Children.Add(topRow);

        var listBorder = new Border
        {
            Background = card,
            BorderBrush = line,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(8),
            Margin = new Thickness(0, 10, 0, 10),
        };
        _listStack = new StackPanel();
        var listScroll = new ScrollViewer
        {
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
            Content = _listStack,
        };
        listBorder.Child = listScroll;
        Grid.SetRow(listBorder, 1);
        content.Children.Add(listBorder);

        var bottom = new Grid();
        bottom.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        bottom.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        _countText = new TextBlock
        {
            Foreground = muted,
            FontSize = 11,
            VerticalAlignment = VerticalAlignment.Center,
        };
        _statusText = new TextBlock
        {
            Foreground = muted,
            FontSize = 10,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center,
        };
        var countStack = new StackPanel { Orientation = Orientation.Vertical };
        countStack.Children.Add(_countText);
        countStack.Children.Add(_statusText);
        bottom.Children.Add(countStack);
        var actionButtons = new StackPanel { Orientation = Orientation.Horizontal };
        _syncSelected = new Button
        {
            Content = "Синхронізувати вибрані",
            Foreground = text,
            FontSize = 11,
            Height = 30,
            Padding = new Thickness(10, 3, 10, 3),
            IsEnabled = false,
            ToolTip = "Завантажити вибрані IQ-записи на цей комп'ютер для локального аналізу",
        };
        AutomationProperties.SetAutomationId(_syncSelected, "IqManageSyncSelected");
        _syncSelected.Click += async (_, _) => await SyncSelectedAsync();
        actionButtons.Children.Add(_syncSelected);
        _deleteServerSelected = new Button
        {
            Content = "Видалити із сервера",
            Foreground = danger,
            BorderBrush = dangerLine,
            Background = dangerBg,
            FontSize = 11,
            Height = 30,
            Padding = new Thickness(10, 3, 10, 3),
            Margin = new Thickness(6, 0, 0, 0),
            IsEnabled = false,
            ToolTip = "Видалити вибрані записи лише з сервера (локальні копії залишаться)",
        };
        AutomationProperties.SetAutomationId(_deleteServerSelected, "IqManageDeleteServerSelected");
        _deleteServerSelected.Click += (_, _) => BeginDelete(IqManageAction.DeleteServerSelected);
        actionButtons.Children.Add(_deleteServerSelected);
        _deleteClientSelected = new Button
        {
            Content = "Видалити з клієнта",
            Foreground = danger,
            BorderBrush = dangerLine,
            Background = dangerBg,
            FontSize = 11,
            Height = 30,
            Padding = new Thickness(10, 3, 10, 3),
            Margin = new Thickness(6, 0, 0, 0),
            IsEnabled = false,
            ToolTip = "Видалити вибрані локальні копії на цьому комп'ютері (серверні записи залишаться)",
        };
        AutomationProperties.SetAutomationId(_deleteClientSelected, "IqManageDeleteClientSelected");
        _deleteClientSelected.Click += (_, _) => BeginDelete(IqManageAction.DeleteClientSelected);
        actionButtons.Children.Add(_deleteClientSelected);
        var close = new Button
        {
            Content = "Закрити",
            FontSize = 11,
            Height = 30,
            Padding = new Thickness(10, 3, 10, 3),
            Margin = new Thickness(6, 0, 0, 0),
        };
        AutomationProperties.SetAutomationId(close, "IqManageClose");
        close.Click += (_, _) => Close();
        actionButtons.Children.Add(close);
        Grid.SetColumn(actionButtons, 1);
        bottom.Children.Add(actionButtons);
        Grid.SetRow(bottom, 2);
        content.Children.Add(bottom);

        Grid.SetRow(content, 1);
        root.Children.Add(content);

        // Inline dark confirmation overlay (avoids a white system MessageBox).
        _confirmOverlay = new Border
        {
            Background = new SolidColorBrush(Color.FromArgb(0xCC, 0x0B, 0x10, 0x16)),
            Visibility = Visibility.Collapsed,
        };
        var confirmBox = new Border
        {
            Background = card,
            BorderBrush = line,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(12),
            Padding = new Thickness(18),
            Width = 420,
            HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center,
        };
        var confirmPanel = new StackPanel();
        _confirmTitle = new TextBlock
        {
            Foreground = text,
            FontSize = 15,
            FontWeight = FontWeights.SemiBold,
            TextWrapping = TextWrapping.Wrap,
        };
        confirmPanel.Children.Add(_confirmTitle);
        _confirmMessage = new TextBlock
        {
            Text = "",
            Foreground = muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 6, 0, 14),
        };
        confirmPanel.Children.Add(_confirmMessage);
        var confirmButtons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
        };
        var confirmCancel = new Button
        {
            Content = "Скасувати",
            FontSize = 11,
            Padding = new Thickness(10, 4, 10, 4),
        };
        AutomationProperties.SetAutomationId(confirmCancel, "IqManageConfirmCancel");
        confirmCancel.Click += (_, _) =>
        {
            _confirmOverlay.Visibility = Visibility.Collapsed;
            _pendingIds.Clear();
            _pendingAction = IqManageAction.Cancel;
        };
        var confirmDelete = new Button
        {
            Content = "Так, видалити",
            Foreground = danger,
            BorderBrush = dangerLine,
            Background = dangerBg,
            FontSize = 11,
            Padding = new Thickness(10, 4, 10, 4),
            Margin = new Thickness(8, 0, 0, 0),
        };
        AutomationProperties.SetAutomationId(confirmDelete, "IqManageConfirmDelete");
        confirmDelete.Click += (_, _) =>
        {
            SelectedIds.Clear();
            SelectedIds.AddRange(_pendingIds);
            Action = _pendingAction;
            DialogResult = true;
        };
        confirmButtons.Children.Add(confirmCancel);
        confirmButtons.Children.Add(confirmDelete);
        confirmPanel.Children.Add(confirmButtons);
        confirmBox.Child = confirmPanel;
        _confirmOverlay.Child = confirmBox;
        Grid.SetRow(_confirmOverlay, 1);
        root.Children.Add(_confirmOverlay);

        Content = root;
        PreviewKeyDown += (_, e) =>
        {
            if (e.Key != System.Windows.Input.Key.Escape) return;
            if (_confirmOverlay.Visibility == Visibility.Visible)
            {
                _confirmOverlay.Visibility = Visibility.Collapsed;
                _pendingIds.Clear();
                _pendingAction = IqManageAction.Cancel;
            }
            else
            {
                Close();
            }
            e.Handled = true;
        };

        RenderRows();
        UpdateSelectionState();
    }

    private void RenderRows()
    {
        _listStack.Children.Clear();
        _checks.Clear();
        if (_items.Count == 0)
        {
            _listStack.Children.Add(new TextBlock
            {
                Text = "Збережених IQ-записів немає.",
                Foreground = new SolidColorBrush(Color.FromRgb(0x8B, 0x98, 0xA5)),
                FontSize = 12,
                Margin = new Thickness(10, 18, 10, 18),
                HorizontalAlignment = HorizontalAlignment.Center,
            });
            return;
        }
        var card2 = new SolidColorBrush(Color.FromRgb(0x1B, 0x25, 0x32));
        var text = new SolidColorBrush(Color.FromRgb(0xE6, 0xED, 0xF3));
        for (var i = 0; i < _items.Count; i++)
        {
            var rec = _items[i];
            var rowBorder = new Border
            {
                Background = card2,
                CornerRadius = new CornerRadius(7),
                Padding = new Thickness(8, 6, 8, 6),
                Margin = new Thickness(0, 0, 0, 4),
            };
            var cb = new CheckBox
            {
                Content = rec.Display,
                Foreground = text,
                Tag = rec.Rec.Id,
                ToolTip = rec.LocationDetails,
                VerticalAlignment = VerticalAlignment.Center,
            };
            AutomationProperties.SetAutomationId(cb, $"IqManageItem_{i}");
            cb.Checked += (_, _) => UpdateSelectionState();
            cb.Unchecked += (_, _) => UpdateSelectionState();
            _checks.Add(cb);
            rowBorder.Child = cb;
            _listStack.Children.Add(rowBorder);
        }
    }

    private async Task SyncSelectedAsync()
    {
        if (_busy || _syncAction == null) return;
        var rows = SelectedRows();
        var ids = rows.Select(r => r.Rec.Id).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        if (ids.Count == 0) return;
        _busy = true;
        UpdateSelectionState();
        _statusText.Text = $"Синхронізація {ids.Count} запис(ів)…";
        try
        {
            var updated = await _syncAction(rows, ids, msg => _statusText.Text = msg);
            if (updated != null) _items = updated;
            RenderRows();
            _statusText.Text = "Синхронізацію завершено.";
        }
        catch (Exception ex)
        {
            _statusText.Text = "Помилка синхронізації: " + ex.Message;
        }
        finally
        {
            _busy = false;
            UpdateSelectionState();
        }
    }

    private void SetAllChecked(bool value)
    {
        _syncingChecks = true;
        try
        {
            foreach (var cb in _checks) cb.IsChecked = value;
        }
        finally
        {
            _syncingChecks = false;
        }
        UpdateSelectionState();
    }

    private List<IqRecordingRow> SelectedRows()
    {
        var ids = _checks
            .Where(cb => cb.IsChecked == true)
            .Select(cb => (string)cb.Tag)
            .ToHashSet(StringComparer.OrdinalIgnoreCase);
        return _items.Where(r => ids.Contains(r.Rec.Id)).ToList();
    }

    private void UpdateSelectionState()
    {
        if (_syncingChecks) return;
        var rows = SelectedRows();
        var count = rows.Count;
        var serverCount = rows.Count(r => r.OnServer);
        var clientCount = rows.Count(r => r.OnClient);
        if (_countText != null)
            _countText.Text = $"Вибрано: {count} з {_items.Count} (сервер: {serverCount}, клієнт: {clientCount})";
        if (_syncSelected != null)
        {
            _syncSelected.IsEnabled = !_busy && count > 0;
            _syncSelected.Content = count > 0
                ? $"Синхронізувати вибрані ({count})"
                : "Синхронізувати вибрані";
        }
        if (_deleteServerSelected != null)
        {
            _deleteServerSelected.IsEnabled = !_busy && serverCount > 0;
            _deleteServerSelected.Content = serverCount > 0
                ? $"Видалити із сервера ({serverCount})"
                : "Видалити із сервера";
        }
        if (_deleteClientSelected != null)
        {
            _deleteClientSelected.IsEnabled = !_busy && clientCount > 0;
            _deleteClientSelected.Content = clientCount > 0
                ? $"Видалити з клієнта ({clientCount})"
                : "Видалити з клієнта";
        }
    }

    private void BeginAction(IqManageAction action)
    {
        var ids = _checks
            .Where(cb => cb.IsChecked == true)
            .Select(cb => (string)cb.Tag)
            .ToList();
        if (ids.Count == 0) return;
        SelectedIds.Clear();
        SelectedIds.AddRange(ids);
        Action = action;
        DialogResult = true;
    }

    private void BeginDelete(IqManageAction action)
    {
        var rows = SelectedRows();
        if (action == IqManageAction.DeleteServerSelected)
            rows = rows.Where(r => r.OnServer).ToList();
        else if (action == IqManageAction.DeleteClientSelected)
            rows = rows.Where(r => r.OnClient).ToList();
        _pendingAction = action;
        _pendingIds = rows.Select(r => r.Rec.Id).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        if (_pendingIds.Count == 0) return;
        var n = _pendingIds.Count;
        if (action == IqManageAction.DeleteServerSelected)
        {
            _confirmTitle.Text = $"Видалення файлів із СЕРВЕРА ({n})";
            _confirmMessage.Text =
                $"Ви видаляєте {n} IQ-запис(ів) із сервера.\n" +
                "Файли буде стерто з диска сервера без можливості відновлення.\n" +
                "Ви точно впевнені, що це потрібно?";
        }
        else
        {
            _confirmTitle.Text = $"Видалення файлів з клієнта ({n})";
            _confirmMessage.Text =
                $"Ви видаляєте {n} локальних IQ-запис(ів) з цього комп'ютера.\n" +
                "Локальні файли буде стерто без можливості відновлення.\n" +
                "Ви точно впевнені, що це потрібно?";
        }
        _confirmOverlay.Visibility = Visibility.Visible;
    }
}
