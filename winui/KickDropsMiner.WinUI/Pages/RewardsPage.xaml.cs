using System.Collections.ObjectModel;
using System.Collections.Specialized;
using KickDropsMiner_WinUI.Models;
using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace KickDropsMiner_WinUI.Pages;

public sealed partial class RewardsPage : Page
{
    private const string AllPlatforms = "All platforms";
    private const string AllGames = "All games";
    private const string AllAccounts = "All accounts";
    private static string _lastTab = "drops";

    private readonly ObservableCollection<DropEntry> _shownDrops = [];
    private bool _fillingFilters;

    public AppState State => AppServices.State;

    public RewardsPage()
    {
        InitializeComponent();
        RewardEntry.DarkTheme = ActualTheme == ElementTheme.Dark;
        DropEntry.DarkTheme = RewardEntry.DarkTheme;
        DataContext = State;
        DropList.ItemsSource = _shownDrops;
        State.DropHistory.CollectionChanged += DropHistory_Changed;
        Unloaded += (_, _) => State.DropHistory.CollectionChanged -= DropHistory_Changed;
        Loaded += (_, _) => ApplyTheme();
        ActualThemeChanged += (_, _) => ApplyTheme();
        FillFilters();
        ShowTab(_lastTab);
        _ = State.LoadDropHistoryAsync();
        _ = State.LoadRewardHistoryAsync();
        _ = State.RefreshFromBridgeAsync();
    }

    private void ApplyTheme()
    {
        var dark = ActualTheme == ElementTheme.Dark;
        if (RewardEntry.DarkTheme != dark)
        {
            RewardEntry.DarkTheme = dark;
            DropEntry.DarkTheme = dark;
            DropItem.DarkTheme = dark;
            _ = State.LoadRewardHistoryAsync();  // rebuild rows so the rarity colours follow the theme
            _ = State.LoadDropHistoryAsync();
        }
    }

    private void Refresh_Click(object sender, RoutedEventArgs e)
    {
        _ = State.LoadDropHistoryAsync();
        _ = State.LoadRewardHistoryAsync();
    }

    // ---- tabs ---------------------------------------------------------------------------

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
        DropsPanel.Visibility = tab == "drops" ? Visibility.Visible : Visibility.Collapsed;
        CasesPanel.Visibility = tab == "cases" ? Visibility.Visible : Visibility.Collapsed;
        Subtitle.Text = tab == "drops"
            ? "Drops the miner claimed for you, newest first."
            : "What your reward cases gave, newest first.";
    }

    // ---- drops: filters ---------------------------------------------------------------

    private void DropHistory_Changed(object? sender, NotifyCollectionChangedEventArgs e)
    {
        // ApplyDropHistory clears and refills the list; rebuild once the batch is in.
        DispatcherQueue.TryEnqueue(Microsoft.UI.Dispatching.DispatcherQueuePriority.Low, FillFilters);
    }

    private static void SetOptions(ComboBox box, string all, IEnumerable<string> values)
    {
        var current = box.SelectedItem as string;
        var options = new List<string> { all };
        options.AddRange(values.Where(v => v.Length > 0).Distinct().OrderBy(v => v, StringComparer.CurrentCultureIgnoreCase));
        box.ItemsSource = options;
        box.SelectedItem = current is not null && options.Contains(current) ? current : all;
    }

    private void FillFilters()
    {
        _fillingFilters = true;
        var drops = State.DropHistory;
        SetOptions(PlatformFilter, AllPlatforms, ["Kick", "Twitch"]);
        SetOptions(GameFilter, AllGames, drops.Select(d => d.Game));
        SetOptions(AccountFilter, AllAccounts, drops.Select(d => d.Account));
        _fillingFilters = false;
        ApplyFilter();
    }

    private void Filter_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_fillingFilters)
        {
            ApplyFilter();
        }
    }

    private void Search_Changed(object sender, TextChangedEventArgs e) => ApplyFilter();

    private static string Choice(ComboBox box, string all) =>
        box.SelectedItem is string value && value != all ? value : "";

    private void ApplyFilter()
    {
        var platform = Choice(PlatformFilter, AllPlatforms).ToLowerInvariant();
        var game = Choice(GameFilter, AllGames);
        var account = Choice(AccountFilter, AllAccounts);
        var search = DropSearch.Text ?? "";
        _shownDrops.Clear();
        foreach (var drop in State.DropHistory.Where(d => d.Matches(platform, game, account, search)))
        {
            _shownDrops.Add(drop);
        }
        var none = State.DropHistory.Count == 0;
        DropsEmpty.Visibility = _shownDrops.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        DropsEmptyTitle.Text = none ? "No drops claimed yet" : "No drops match";
        DropsEmptyText.Text = none
            ? "Drops are claimed automatically when they finish and show up here, together with the ones your accounts already had."
            : "Try another platform, game or account, or clear the search.";
    }
}
