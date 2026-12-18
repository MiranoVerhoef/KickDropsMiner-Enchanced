using System.Collections.ObjectModel;
using System.Globalization;
using System.Text.Json;
using KickDropsMiner_WinUI.Models;
using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace KickDropsMiner_WinUI.Pages;

/// <summary>Gift subs you received by being in a channel, on Twitch and Kick; active ones and the history.</summary>
public sealed partial class SubscriptionsPage : Page
{
    private const string AllPlatforms = "All platforms";
    private const string AllAccounts = "All accounts";
    private static string _lastTab = "active";

    private readonly List<SubscriptionEntry> _subs = [];
    private readonly ObservableCollection<SubscriptionEntry> _shown = [];
    private bool _filling;

    public SubscriptionsPage()
    {
        InitializeComponent();
        DropEntry.DarkTheme = ActualTheme == ElementTheme.Dark;
        SubList.ItemsSource = _shown;
        AppServices.State.PageEvent += State_PageEvent;
        Unloaded += (_, _) => AppServices.State.PageEvent -= State_PageEvent;
        // the theme is only known once the page is on screen
        Loaded += (_, _) =>
        {
            if (DropEntry.DarkTheme != (ActualTheme == ElementTheme.Dark))
            {
                DropEntry.DarkTheme = ActualTheme == ElementTheme.Dark;
                _ = LoadAsync();
            }
        };
        ActualThemeChanged += (_, _) =>
        {
            DropEntry.DarkTheme = ActualTheme == ElementTheme.Dark;
            _ = LoadAsync();
        };
        ShowTab(_lastTab);
        _ = LoadAsync();
    }

    private void State_PageEvent(string type, JsonElement data)
    {
        if (type is "subscriptions" or "twitch_import")
        {
            _ = LoadAsync();
        }
    }

    private void Refresh_Click(object sender, RoutedEventArgs e) => _ = LoadAsync();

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
        ApplyFilter();
    }

    private static string Str(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";

    private static DateTimeOffset? Time(JsonElement e, string name) =>
        DateTimeOffset.TryParse(Str(e, name), CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var t) ? t : null;

    private async Task LoadAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("subscriptions");
        if (result is not { } data || !data.TryGetProperty("subscriptions", out var list))
        {
            return;
        }
        _subs.Clear();
        foreach (var row in list.EnumerateArray())
        {
            _subs.Add(new SubscriptionEntry
            {
                Channel = Str(row, "channel"),
                Account = Str(row, "account"),
                Platform = Str(row, "platform") is { Length: > 0 } p ? p : "twitch",
                Kind = Str(row, "kind") is { Length: > 0 } k ? k : "gift",
                Tier = Str(row, "tier"),
                Gifter = Str(row, "gifter"),
                ReceivedAt = Time(row, "received_at"),
                EndsAt = Time(row, "ends_at"),
                Renews = row.TryGetProperty("renews", out var renews) && renews.ValueKind == System.Text.Json.JsonValueKind.True,
            });
        }
        var culture = CultureInfo.CurrentCulture;
        var gifts = _subs.Where(s => s.Kind == "gift").ToList();
        var monthStart = new DateTimeOffset(DateTime.Today.Year, DateTime.Today.Month, 1, 0, 0, 0, DateTimeOffset.Now.Offset);
        ActiveText.Text = gifts.Count(s => s.Active).ToString(culture);
        MonthText.Text = gifts.Count(s => s.ReceivedAt >= monthStart).ToString(culture);
        TotalText.Text = gifts.Count.ToString(culture);
        EndingText.Text = gifts.Count(s => s.EndingSoon).ToString(culture);

        _filling = true;
        SetOptions(PlatformFilter, AllPlatforms, ["Twitch", "Kick"]);
        SetOptions(AccountFilter, AllAccounts, _subs.Select(s => s.Account));
        _filling = false;
        ApplyFilter();
    }

    private static void SetOptions(ComboBox box, string all, IEnumerable<string> values)
    {
        var current = box.SelectedItem as string;
        var options = new List<string> { all };
        options.AddRange(values.Where(v => v.Length > 0).Distinct(StringComparer.OrdinalIgnoreCase)
            .OrderBy(v => v, StringComparer.CurrentCultureIgnoreCase));
        box.ItemsSource = options;
        box.SelectedItem = current is not null && options.Contains(current) ? current : all;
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
        if (PlatformFilter is null)
        {
            return;
        }
        var platform = PlatformFilter.SelectedItem is string p && p != AllPlatforms ? p.ToLowerInvariant() : "";
        var account = AccountFilter.SelectedItem is string a && a != AllAccounts ? a : "";
        var search = SubSearch.Text ?? "";
        var active = _lastTab == "active";
        _shown.Clear();
        var rows = _subs.Where(s => s.Active == active && s.Matches(platform, account, search));
        rows = active ? rows.OrderBy(s => s.EndsAt) : rows.OrderByDescending(s => s.EndsAt);
        foreach (var sub in rows)
        {
            _shown.Add(sub);
        }
        SubsEmpty.Visibility = _shown.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        if (_subs.Count == 0)
        {
            SubsEmptyTitle.Text = "No gift subs yet";
            SubsEmptyText.Text = "Gift subs you get while the miner sits in a channel show up here. Import your old Twitch miner on the Points page to bring in the ones from its logs.";
        }
        else
        {
            SubsEmptyTitle.Text = active ? "No active subs" : "Nothing here";
            SubsEmptyText.Text = active ? "Ended ones are on the History tab." : "Try another platform or account, or clear the search.";
        }
    }
}
