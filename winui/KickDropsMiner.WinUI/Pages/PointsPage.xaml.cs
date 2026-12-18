using System.Collections.ObjectModel;
using System.Globalization;
using System.Text.Json;
using KickDropsMiner_WinUI.Controls;
using KickDropsMiner_WinUI.Models;
using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Shapes;
using Windows.Storage.Pickers;
using Windows.UI;
using WinRT.Interop;

namespace KickDropsMiner_WinUI.Pages;

/// <summary>Twitch channel points: every channel's balance, its history, predictions and the import.</summary>
public sealed partial class PointsPage : Page
{
    private const string AllAccounts = "All accounts";
    private static readonly string[] RangeLabels = ["7 days", "30 days", "90 days", "1 year", "All time"];
    private static readonly int[] RangeDaysList = [7, 30, 90, 365, 0];
    private static readonly string[] StrategyValues = ["SMART", "MOST_VOTED", "HIGH_ODDS", "PERCENTAGE", "SMART_MONEY", "NUMBER_1", "NUMBER_2"];
    private static readonly string[] StrategyLabels = ["Smart", "Most voted", "High odds", "Best odds %", "Smart money", "Always side 1", "Always side 2"];
    private static readonly string[] StrategyHelps =
    [
        "Bets on the side most people pick, unless the gap is small: then on the side with the most points.",
        "Bets on the side most people picked.",
        "Bets on the side that pays out the most.",
        "Bets on the side with the best chance by odds.",
        "Follows the side with the biggest single bet.",
        "Always bets on the first side.",
        "Always bets on the second side.",
    ];
    private static string _lastTab = "channels";

    private readonly LineChart TotalChart = new();
    private readonly LineChart HistoryChart = new();
    private readonly List<PointsChannel> _channels = [];
    private readonly ObservableCollection<PointsChannel> _shown = [];
    private bool _filling;
    private bool _loadingBet;

    public PointsPage()
    {
        InitializeComponent();
        TotalChartHost.Children.Add(TotalChart);
        HistoryChartHost.Children.Add(HistoryChart);
        DropEntry.DarkTheme = ActualTheme == ElementTheme.Dark;
        ChannelList.ItemsSource = _shown;
        _filling = true;
        RangeBox.ItemsSource = RangeLabels.ToList();
        RangeBox.SelectedIndex = 1;
        HistoryRange.ItemsSource = RangeLabels.ToList();
        HistoryRange.SelectedIndex = 1;
        StrategyBox.ItemsSource = StrategyLabels.ToList();
        _filling = false;
        AppServices.State.PageEvent += State_PageEvent;
        Unloaded += (_, _) => AppServices.State.PageEvent -= State_PageEvent;
        // the theme is only known once the page is on screen
        Loaded += (_, _) =>
        {
            if (DropEntry.DarkTheme != (ActualTheme == ElementTheme.Dark))
            {
                DropEntry.DarkTheme = ActualTheme == ElementTheme.Dark;
                _ = LoadOverviewAsync();
                _ = LoadPredictionsAsync();
            }
        };
        ActualThemeChanged += (_, _) =>
        {
            DropEntry.DarkTheme = ActualTheme == ElementTheme.Dark;
            _ = LoadOverviewAsync();
        };
        ShowTab(_lastTab);
        _ = LoadOverviewAsync();
        _ = LoadPredictionsAsync();
    }

    private void State_PageEvent(string type, JsonElement data)
    {
        if (type == "points")
        {
            _ = LoadOverviewAsync();
            _ = LoadPredictionsAsync();
        }
        else if (type == "twitch_import")
        {
            ShowImportResult(data);
        }
    }

    private void Refresh_Click(object sender, RoutedEventArgs e)
    {
        _ = LoadOverviewAsync();
        _ = LoadPredictionsAsync();
        if (_lastTab == "history")
        {
            _ = LoadHistoryAsync();
        }
    }

    // ---- tabs -----------------------------------------------------------------------------

    private void Tabs_SelectionChanged(SelectorBar sender, SelectorBarSelectionChangedEventArgs args)
    {
        if (sender.SelectedItem?.Tag is string tab)
        {
            ShowTab(tab);
        }
    }

    private void ShowTab(string tab)
    {
        _lastTab = tab;
        foreach (var item in TabsBar.Items)
        {
            if ((item.Tag as string) == tab && !item.IsSelected)
            {
                item.IsSelected = true;
            }
        }
        ChannelsPanel.Visibility = tab == "channels" ? Visibility.Visible : Visibility.Collapsed;
        HistoryPanel.Visibility = tab == "history" ? Visibility.Visible : Visibility.Collapsed;
        PredictionsPanel.Visibility = tab == "predictions" ? Visibility.Visible : Visibility.Collapsed;
        ImportPanel.Visibility = tab == "import" ? Visibility.Visible : Visibility.Collapsed;
        if (tab == "history")
        {
            _ = LoadHistoryAsync();
        }
        else if (tab == "predictions")
        {
            _ = LoadBetSettingsAsync();
        }
    }

    // ---- channels -------------------------------------------------------------------------

    private static string Str(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";

    private static long Num(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetInt64() : 0;

    private static int RangeDays(ComboBox box) => box.SelectedIndex >= 0 && box.SelectedIndex < RangeDaysList.Length ? RangeDaysList[box.SelectedIndex] : 30;

    private async Task LoadOverviewAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("points_overview", new { days = RangeDays(RangeBox) });
        if (result is not { } data || !data.TryGetProperty("channels", out var channels))
        {
            return;
        }
        _channels.Clear();
        foreach (var row in channels.EnumerateArray())
        {
            _channels.Add(new PointsChannel
            {
                Channel = Str(row, "channel"),
                Account = Str(row, "account"),
                Platform = Str(row, "platform"),
                Points = Num(row, "points"),
                Today = Num(row, "today"),
                Streak = row.TryGetProperty("streak", out var s) && s.ValueKind == JsonValueKind.True,
                LastSeen = DateTimeOffset.FromUnixTimeMilliseconds(Num(row, "last_seen")),
            });
        }
        var culture = CultureInfo.CurrentCulture;
        var total = Num(data, "total");
        TotalText.Text = PointsChannel.Short(total);
        ToolTipService.SetToolTip(TotalText, total.ToString("N0", culture) + " points");
        TotalLabel.Text = $"Points on {_channels.Count} channel{(_channels.Count == 1 ? "" : "s")}";
        var today = Num(data, "today");
        TodayText.Text = (today >= 0 ? "+" : "") + today.ToString("N0", culture);
        StreaksText.Text = Num(data, "streaks_month").ToString("N0", culture);
        var accounts = _channels.Select(c => c.Account).Where(a => a.Length > 0).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        AccountsText.Text = accounts.Count.ToString(culture);

        var chart = new List<ChartPoint>();
        if (data.TryGetProperty("chart", out var points))
        {
            foreach (var p in points.EnumerateArray())
            {
                chart.Add(new ChartPoint(p[0].GetInt64(), p[1].GetDouble()));
            }
        }
        TotalChart.SetData(chart);

        _filling = true;
        var current = AccountFilter.SelectedItem as string;
        var options = new List<string> { AllAccounts };
        options.AddRange(accounts.OrderBy(a => a, StringComparer.CurrentCultureIgnoreCase));
        AccountFilter.ItemsSource = options;
        AccountFilter.SelectedItem = current is not null && options.Contains(current) ? current : AllAccounts;
        var picked = HistoryChannel.SelectedItem as string;
        var names = _channels.Select(Key).ToList();
        HistoryChannel.ItemsSource = names;
        HistoryChannel.SelectedItem = picked is not null && names.Contains(picked) ? picked : names.FirstOrDefault();
        _filling = false;
        ApplyFilter();
    }

    private string Key(PointsChannel c) =>
        _channels.Select(x => x.Account).Distinct(StringComparer.OrdinalIgnoreCase).Count() > 1 ? $"{c.Channel} ({c.Account})" : c.Channel;

    private void Range_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_filling)
        {
            _ = LoadOverviewAsync();
        }
    }

    private void Filter_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_filling)
        {
            ApplyFilter();
        }
    }

    private void Search_Changed(object sender, TextChangedEventArgs e) => ApplyFilter();

    private void ApplyFilter()
    {
        var account = AccountFilter.SelectedItem is string a && a != AllAccounts ? a : "";
        var search = ChannelSearch.Text ?? "";
        _shown.Clear();
        foreach (var channel in _channels.Where(c => c.Matches(account, search)))
        {
            _shown.Add(channel);
        }
        ChannelsEmpty.Visibility = _shown.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        ChannelsEmptyText.Text = _channels.Count == 0
            ? "Import your old Twitch miner on the Import tab, or sign in to Twitch on the Accounts page."
            : "No channel matches. Try another account or clear the search.";
    }

    private void Channel_Click(object sender, ItemClickEventArgs e)
    {
        if (e.ClickedItem is PointsChannel channel)
        {
            _filling = true;
            HistoryChannel.SelectedItem = Key(channel);
            _filling = false;
            ShowTab("history");
        }
    }

    // ---- history --------------------------------------------------------------------------

    private void HistoryChannel_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_filling)
        {
            _ = LoadHistoryAsync();
        }
    }

    private static Color MarkerColor(string kind) => kind switch
    {
        "streak" => Color.FromArgb(255, 0x45, 0xC1, 0xFF),
        "prediction" => Color.FromArgb(255, 0xFF, 0xE0, 0x45),
        "win" => Color.FromArgb(255, 0x36, 0xB5, 0x35),
        "lose" => Color.FromArgb(255, 0xFF, 0x45, 0x45),
        _ => Color.FromArgb(255, 0x9A, 0x9A, 0x9A),
    };

    private async Task LoadHistoryAsync()
    {
        var channel = _channels.FirstOrDefault(c => Key(c) == HistoryChannel.SelectedItem as string);
        if (channel is null)
        {
            HistoryChart.SetData([]);
            HistorySummary.Text = "";
            return;
        }
        var result = await AppServices.Bridge.SendCommandAsync("points_channel",
            new { account = channel.Account, channel = channel.Channel, days = RangeDays(HistoryRange) });
        if (result is not { } data || !data.TryGetProperty("series", out var series))
        {
            return;
        }
        var points = series.EnumerateArray().Select(p => new ChartPoint(p[0].GetInt64(), p[1].GetDouble())).ToList();
        var markers = new List<ChartMarker>();
        if (data.TryGetProperty("events", out var events))
        {
            foreach (var ev in events.EnumerateArray())
            {
                markers.Add(new ChartMarker(ev[0].GetInt64(), MarkerColor(ev[1].GetString() ?? ""), ev[2].GetString() ?? ""));
            }
        }
        HistoryChart.SetData(points, markers);
        var gained = points.Count > 1 ? points[^1].Y - points[0].Y : 0;
        HistorySummary.Text = points.Count == 0 ? "Nothing in this period"
            : $"{(gained >= 0 ? "+" : "")}{gained.ToString("N0", CultureInfo.CurrentCulture)} points in this period";
    }

    // ---- predictions ----------------------------------------------------------------------

    private async Task LoadPredictionsAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("points_predictions");
        if (result is not { } data || !data.TryGetProperty("predictions", out var list))
        {
            return;
        }
        var culture = CultureInfo.CurrentCulture;
        MadeText.Text = Num(data, "made").ToString("N0", culture);
        WonText.Text = Num(data, "won").ToString("N0", culture);
        LostText.Text = Num(data, "lost").ToString("N0", culture);
        var rows = new List<UIElement>();
        foreach (var p in list.EnumerateArray().Take(100))
        {
            var row = new Grid { Padding = new Thickness(8, 6, 8, 6), ColumnSpacing = 12 };
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(140) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            row.Children.Add(new Ellipse { Width = 10, Height = 10, Fill = new SolidColorBrush(MarkerColor(Str(p, "kind"))) });
            var channel = new TextBlock { Text = Str(p, "channel"), FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
            Grid.SetColumn(channel, 1);
            row.Children.Add(channel);
            var text = new TextBlock { Text = Str(p, "text"), TextTrimming = TextTrimming.CharacterEllipsis };
            Grid.SetColumn(text, 2);
            row.Children.Add(text);
            var when = new TextBlock
            {
                Text = DateTimeOffset.FromUnixTimeMilliseconds(Num(p, "x")).ToLocalTime().ToString("d MMM yyyy, HH:mm", culture),
                Foreground = DropEntry.MutedBrush,
            };
            Grid.SetColumn(when, 3);
            row.Children.Add(when);
            rows.Add(row);
        }
        if (rows.Count == 0)
        {
            rows.Add(new TextBlock
            {
                Text = "No predictions yet. They show up here once one is made, and from your old miner after an import.",
                Margin = new Thickness(8),
                TextWrapping = TextWrapping.Wrap,
                Foreground = DropEntry.MutedBrush,
            });
        }
        PredictionList.ItemsSource = rows;
    }

    private async Task LoadBetSettingsAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("state");
        if (result is not { } state || !state.TryGetProperty("settings", out var settings))
        {
            return;
        }
        _loadingBet = true;
        PredictionsSwitch.IsOn = !settings.TryGetProperty("twitch_predictions", out var on) || on.ValueKind != JsonValueKind.False;
        if (settings.TryGetProperty("twitch_bet", out var bet))
        {
            var strategy = Str(bet, "strategy");
            StrategyBox.SelectedIndex = Math.Max(0, Array.IndexOf(StrategyValues, strategy));
            PercentageBox.Value = Num(bet, "percentage");
            MaxPointsBox.Value = Num(bet, "max_points");
            GapBox.Value = Num(bet, "percentage_gap");
            DelayBox.Value = Num(bet, "delay");
            StealthSwitch.IsOn = bet.TryGetProperty("stealth_mode", out var stealth) && stealth.ValueKind == JsonValueKind.True;
        }
        UpdateBetControls();
        _loadingBet = false;
    }

    private void UpdateBetControls()
    {
        var index = Math.Max(0, StrategyBox.SelectedIndex);
        StrategyHelp.Text = StrategyHelps[index];
        GapBox.IsEnabled = StrategyValues[index] == "SMART";
        foreach (var control in new Control[] { StrategyBox, PercentageBox, MaxPointsBox, DelayBox, StealthSwitch })
        {
            control.IsEnabled = PredictionsSwitch.IsOn;
        }
        GapBox.IsEnabled &= PredictionsSwitch.IsOn;
    }

    private void BetSetting_Changed(object sender, RoutedEventArgs e) => SaveBet();

    private void Strategy_Changed(object sender, SelectionChangedEventArgs e) => SaveBet();

    private void BetNumber_Changed(NumberBox sender, NumberBoxValueChangedEventArgs args) => SaveBet();

    private void SaveBet()
    {
        if (_loadingBet || _filling)
        {
            return;
        }
        UpdateBetControls();
        static int Whole(NumberBox box) => double.IsNaN(box.Value) ? 0 : (int)Math.Round(box.Value);
        var bet = new Dictionary<string, object>
        {
            ["strategy"] = StrategyValues[Math.Max(0, StrategyBox.SelectedIndex)],
            ["percentage"] = Whole(PercentageBox),
            ["max_points"] = Whole(MaxPointsBox),
            ["percentage_gap"] = Whole(GapBox),
            ["delay"] = Whole(DelayBox),
            ["stealth_mode"] = StealthSwitch.IsOn,
        };
        _ = AppServices.Bridge.SendCommandAsync("update_settings",
            new Dictionary<string, object> { ["twitch_predictions"] = PredictionsSwitch.IsOn, ["twitch_bet"] = bet });
    }

    // ---- import ---------------------------------------------------------------------------

    private async void Import_Click(object sender, RoutedEventArgs e)
    {
        var picker = new FileOpenPicker { SuggestedStartLocation = PickerLocationId.Downloads, ViewMode = PickerViewMode.List };
        picker.FileTypeFilter.Add(".zip");
        InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(App.MainWindow));
        var file = await picker.PickSingleFileAsync();
        if (file is null)
        {
            return;
        }
        ImportButton.IsEnabled = false;
        ImportRing.IsActive = true;
        ImportResult.IsOpen = false;
        var result = await AppServices.Bridge.SendCommandAsync("twitch_import", new { path = file.Path });
        if (result is not { } data || !data.TryGetProperty("ok", out var ok) || ok.ValueKind != JsonValueKind.True)
        {
            ShowImportResult(result ?? default);
        }
        // otherwise the backend sends a twitch_import event when it's done
    }

    private void ShowImportResult(JsonElement data)
    {
        ImportButton.IsEnabled = true;
        ImportRing.IsActive = false;
        var ok = data.ValueKind == JsonValueKind.Object && data.TryGetProperty("ok", out var flag) && flag.ValueKind == JsonValueKind.True;
        ImportResult.Severity = ok ? InfoBarSeverity.Success : InfoBarSeverity.Error;
        ImportResult.Title = ok ? "Imported" : "Import failed";
        ImportResult.Message = data.ValueKind == JsonValueKind.Object
            ? (ok ? Str(data, "text") + " You can stop the old miner now." : Str(data, "error"))
            : "The backend didn't answer.";
        ImportResult.IsOpen = true;
        if (ok)
        {
            _ = LoadOverviewAsync();
            _ = LoadPredictionsAsync();
            _ = AppServices.State.LoadDropHistoryAsync();
        }
    }
}
