using System.Collections.ObjectModel;
using System.Text.Json;
using KickDropsMiner_WinUI.Models;
using KickDropsMiner_WinUI.Services;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;

namespace KickDropsMiner_WinUI.Pages;

public sealed partial class AboutPage : Page
{
    private readonly ObservableCollection<CampaignItem> _campaigns = [];
    private readonly ObservableCollection<CampaignItem> _expiredCampaigns = [];
    private readonly ObservableCollection<CampaignItem> _upcomingCampaigns = [];
    private readonly ObservableCollection<UpcomingGroup> _upcomingGroups = [];
    private readonly ObservableCollection<string> _series = [];
    private readonly DispatcherQueue _dispatcherQueue;

    public AboutPage()
    {
        InitializeComponent();
        _dispatcherQueue = DispatcherQueue.GetForCurrentThread();
        CampaignList.ItemsSource = _campaigns;
        ExpiredCampaignList.ItemsSource = _expiredCampaigns;
        UpcomingCampaignList.ItemsSource = _upcomingGroups;
        SeriesPicker.ItemsSource = _series;
        AccountPicker.ItemsSource = AppServices.State.Accounts;
        if (AppServices.State.Accounts.Count > 0)
        {
            AccountPicker.SelectedIndex = 0;
        }
        AppServices.Bridge.EventReceived += Bridge_EventReceived;
        Unloaded += (_, _) => AppServices.Bridge.EventReceived -= Bridge_EventReceived;
        AppServices.State.PageEvent += State_PageEvent;
        Unloaded += (_, _) => AppServices.State.PageEvent -= State_PageEvent;
        _ = AutoRefreshAsync();
    }

    // Opening Browse drops shows the saved list at once and fetches the latest from Kick
    // (a direct API call), unless that was done less than a minute ago.
    private static DateTime _lastFetch = DateTime.MinValue;
    private static bool _fetching;

    private async Task AutoRefreshAsync()
    {
        await LoadCachedDropsAsync();
        if (!_fetching && DateTime.UtcNow - _lastFetch > TimeSpan.FromMinutes(1))
        {
            Refresh_Click(this, new Microsoft.UI.Xaml.RoutedEventArgs());
        }
    }

    private async void Refresh_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (_fetching)
        {
            return;
        }
        _fetching = true;
        try
        {
            await RefreshAsync();
        }
        finally
        {
            _fetching = false;
        }
    }

    private async Task RefreshAsync()
    {
        await LoadCachedDropsAsync();
        StatusText.Text = _campaigns.Count + _expiredCampaigns.Count > 0
            ? $"Showing {_campaigns.Count} active and {_expiredCampaigns.Count} expired cached drop(s). Updating..."
            : "Loading Kick drops...";
        LoadProgress.IsActive = true;
        LoadProgress.Visibility = Visibility.Visible;
        LoadBar.Value = 0;
        LoadBar.Visibility = Visibility.Visible;

        var result = await AppServices.Bridge.SendCommandAsync("fetch_drops");
        _lastFetch = DateTime.UtcNow;
        LoadProgress.IsActive = false;
        LoadProgress.Visibility = Visibility.Collapsed;
        LoadBar.Visibility = Visibility.Collapsed;
        if (!result.HasValue)
        {
            StatusText.Text = "Could not load drops.";
            return;
        }

        if (result.Value.TryGetProperty("error", out var error) && error.ValueKind == JsonValueKind.String)
        {
            StatusText.Text = error.GetString() ?? "Could not load drops.";
            return;
        }

        if (!result.Value.TryGetProperty("campaigns", out var campaigns) || campaigns.ValueKind != JsonValueKind.Array)
        {
            StatusText.Text = "No campaigns found.";
            return;
        }

        var currentIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var campaign in campaigns.EnumerateArray())
        {
            var id = ReadString(campaign, "id");
            if (!string.IsNullOrWhiteSpace(id))
            {
                currentIds.Add(id);
            }
            AddOrUpdateCampaign(campaign);
        }
        MoveMissingActiveCampaignsToExpired(currentIds);

        UpdateCampaignCounts();
    }

    private async Task LoadCachedDropsAsync()
    {
        var cached = await AppServices.Bridge.SendCommandAsync("cached_drops");
        if (!cached.HasValue
            || !cached.Value.TryGetProperty("campaigns", out var campaigns)
            || campaigns.ValueKind != JsonValueKind.Array)
        {
            return;
        }

        _campaigns.Clear();
        _expiredCampaigns.Clear();
        _upcomingCampaigns.Clear();
        foreach (var campaign in campaigns.EnumerateArray())
        {
            AddOrUpdateCampaign(campaign);
        }
    }

    private void Bridge_EventReceived(JsonElement eventElement)
    {
        if (!eventElement.TryGetProperty("type", out var typeElement))
        {
            return;
        }

        var type = typeElement.GetString();
        _dispatcherQueue.TryEnqueue(() =>
        {
            if (type == "drops_begin")
            {
                LoadBar.Value = 0;
                LoadBar.Visibility = Visibility.Visible;
                StatusText.Text = "Loading Kick drops...";
            }
            else if (type == "drops_campaign" && eventElement.TryGetProperty("campaign", out var campaign))
            {
                AddOrUpdateCampaign(campaign);
                var loaded = ReadInt(eventElement, "loaded");
                var total = Math.Max(loaded, ReadInt(eventElement, "total"));
                LoadBar.Value = total > 0 ? Math.Min(100, loaded * 100.0 / total) : 0;
                StatusText.Text = $"Loaded {loaded} of {total} drop(s)...";
            }
            else if (type == "drops_end")
            {
                LoadBar.Value = 100;
                UpdateCampaignCounts();
            }
            else if (type == "drops_error")
            {
                StatusText.Text = ReadString(eventElement, "message");
            }
        });
    }

    private void AddOrUpdateCampaign(JsonElement campaign)
    {
        var item = ToCampaignItem(campaign);
        var active = _campaigns.FirstOrDefault(c => c.Id == item.Id && !string.IsNullOrWhiteSpace(item.Id));
        var expired = _expiredCampaigns.FirstOrDefault(c => c.Id == item.Id && !string.IsNullOrWhiteSpace(item.Id));
        if (active is not null)
        {
            _campaigns.Remove(active);
        }
        if (expired is not null)
        {
            _expiredCampaigns.Remove(expired);
        }
        var upcoming = _upcomingCampaigns.FirstOrDefault(c => c.Id == item.Id && !string.IsNullOrWhiteSpace(item.Id));
        if (upcoming is not null)
        {
            _upcomingCampaigns.Remove(upcoming);
        }

        if (item.IsExpired)
        {
            _expiredCampaigns.Add(item);
        }
        else if (item.IsUpcoming)
        {
            InsertByStart(item);
        }
        else
        {
            _campaigns.Add(item);
        }
        RefreshSeries();
        UpdateCampaignCounts();
    }

    private void CampaignList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        AddSelectedButton.IsEnabled = CampaignList.SelectedItems.OfType<CampaignItem>().Any(c => c.CanAdd);
        AddSeriesButton.IsEnabled = SeriesPicker.SelectedItem is string || CampaignList.SelectedItems.Count > 0;
    }

    private void SeriesPicker_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        AddSeriesButton.IsEnabled = SeriesPicker.SelectedItem is string || CampaignList.SelectedItems.Count > 0;
    }

    private void RefreshSeries()
    {
        var selected = SeriesPicker.SelectedItem as string;
        var games = _campaigns.Concat(_upcomingCampaigns)
            .Select(c => c.Game)
            .Where(game => !string.IsNullOrWhiteSpace(game))
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .OrderBy(game => game)
            .ToArray();

        _series.Clear();
        foreach (var game in games)
        {
            _series.Add(game);
        }

        if (!string.IsNullOrWhiteSpace(selected) && _series.Contains(selected))
        {
            SeriesPicker.SelectedItem = selected;
        }
    }

    private static CampaignItem ToCampaignItem(JsonElement campaign)
    {
        var endsAt = ReadString(campaign, "ends_at");
        var startsAt = ReadString(campaign, "starts_at");
        var expired = ReadBool(campaign, "is_expired", false) || HasEnded(endsAt);
        var upcoming = !expired && HasNotStarted(startsAt, ReadBool(campaign, "has_started", true));
        var rewards = ReadString(campaign, "rewards");
        var item = new CampaignItem
        {
            Id = ReadString(campaign, "id"),
            Name = ReadString(campaign, "name"),
            Game = ReadString(campaign, "game"),
            Creator = ReadString(campaign, "channels"),
            Drop = NormalizeDrop(ReadString(campaign, "rewards"), ReadString(campaign, "name")),
            Time = NormalizeTime(ReadString(campaign, "time"), ReadInt(campaign, "minutes")),
            Status = expired ? "expired" : upcoming ? "upcoming" : ReadString(campaign, "status"),
            Rewards = ReadString(campaign, "rewards"),
            Channels = ReadString(campaign, "channels"),
            GameImage = ReadString(campaign, "game_image"),
            RewardImage = ReadString(campaign, "reward_image"),
            EndsAt = endsAt,
            IsExpired = expired,
            IsUpcoming = upcoming,
            StartsText = upcoming ? StartsLabel(startsAt) : "",
            StartsAtSort = DateTimeOffset.TryParse(startsAt, out var startSort) ? startSort.ToUniversalTime().ToString("O") : "",
            RewardList = string.IsNullOrWhiteSpace(rewards)
                ? [ReadString(campaign, "name")]
                : rewards.Split(", ", StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries),
            RawJson = campaign.TryGetProperty("raw", out var raw) ? raw.GetRawText() : "{}"
        };
        if (item.IsUpcoming)
        {
            item.RewardRows = UpcomingRows(item, campaign);
        }
        return item;
    }

    /// <summary>Each reward of an upcoming campaign as its own row; Kick lists one minute target per reward.</summary>
    private static IReadOnlyList<UpcomingReward> UpcomingRows(CampaignItem item, JsonElement campaign)
    {
        var rows = new List<UpcomingReward>();
        if (campaign.TryGetProperty("raw", out var raw) && raw.ValueKind == JsonValueKind.Object
            && raw.TryGetProperty("rewards", out var rewards) && rewards.ValueKind == JsonValueKind.Array)
        {
            foreach (var reward in rewards.EnumerateArray())
            {
                if (reward.ValueKind != JsonValueKind.Object)
                {
                    continue;
                }
                var name = ReadString(reward, "name");
                var minutes = ReadInt(reward, "required_units");
                rows.Add(Row(item, string.IsNullOrWhiteSpace(name) ? item.Name : name, minutes > 0 ? $"{minutes} Minutes" : item.Time,
                    KickImageUrl(ReadString(reward, "image_url"))));
            }
        }
        if (rows.Count == 0)
        {
            rows.AddRange(item.RewardList.Select(name => Row(item, name, item.Time)));
        }
        return rows;
    }

    /// <summary>Kick gives reward pictures as a path on its image server.</summary>
    private static string KickImageUrl(string url) =>
        string.IsNullOrWhiteSpace(url) || url.StartsWith("http", StringComparison.OrdinalIgnoreCase)
            ? url
            : "https://ext.cdn.kick.com/" + url.TrimStart('/');

    private static UpcomingReward Row(CampaignItem item, string name, string time, string image = "") => new()
    {
        Game = item.Game,
        GameImage = item.GameImage,
        Image = string.IsNullOrWhiteSpace(image) ? (string.IsNullOrWhiteSpace(item.RewardImage) ? item.GameImage : KickImageUrl(item.RewardImage)) : image,
        Creator = item.Creator,
        Name = name,
        Time = time,
        StartsText = string.IsNullOrWhiteSpace(item.Name) ? item.StartsText : $"{item.Name} · {item.StartsText}",
        Campaign = item,
    };

    private static string NormalizeDrop(string rewards, string fallback)
    {
        if (string.IsNullOrWhiteSpace(rewards))
        {
            return fallback;
        }

        return rewards.Replace(", ", " / ");
    }

    private static string NormalizeTime(string time, int minutes)
    {
        if (!string.IsNullOrWhiteSpace(time))
        {
            return time;
        }

        return minutes > 0 ? $"{minutes} Minutes" : "";
    }

    private async void AddCampaign_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is not Button button || button.Tag is not CampaignItem campaign)
        {
            return;
        }
        if (campaign.IsExpired)
        {
            StatusText.Text = "This drop campaign has ended and cannot be added.";
            return;
        }

        await AddCampaignsAsync(new[] { campaign }, campaign.Name);
    }

    private async void AddSelected_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        var selected = CampaignList.SelectedItems.OfType<CampaignItem>().Where(c => c.CanAdd).ToArray();
        if (selected.Length == 0)
        {
            StatusText.Text = "Select one or more drops first.";
            return;
        }

        await AddCampaignsAsync(selected, $"{selected.Length} selected drop(s)");
    }

    private async void AddSeries_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        var game = SeriesPicker.SelectedItem as string;
        if (string.IsNullOrWhiteSpace(game))
        {
            game = CampaignList.SelectedItems.OfType<CampaignItem>().FirstOrDefault()?.Game;
        }

        if (string.IsNullOrWhiteSpace(game))
        {
            StatusText.Text = "Select a series/game or select a drop first.";
            return;
        }

        var series = _campaigns.Concat(_upcomingCampaigns)
            .Where(c => string.Equals(c.Game, game, StringComparison.OrdinalIgnoreCase))
            .ToArray();

        await AddCampaignsAsync(series, game);
    }

    private async Task AddCampaignsAsync(IReadOnlyCollection<CampaignItem> campaigns, string label)
    {
        campaigns = campaigns.Where(c => c.CanAdd).ToArray();
        if (campaigns.Count == 0)
        {
            StatusText.Text = "No drops found to add.";
            return;
        }

        var account = AccountPicker.SelectedItem as AccountItem;
        var documents = new List<JsonDocument>();
        try
        {
            var campaignPayload = new List<JsonElement>();
            foreach (var campaign in campaigns)
            {
                var document = JsonDocument.Parse(campaign.RawJson);
                documents.Add(document);
                campaignPayload.Add(document.RootElement.Clone());
            }

            var result = await AppServices.Bridge.SendCommandAsync("add_campaigns", new
            {
                campaigns = campaignPayload,
                account_id = account?.Id
            });

            if (!result.HasValue)
            {
                StatusText.Text = "Could not add drops.";
                return;
            }

            if (result.Value.TryGetProperty("ok", out var ok) && ok.ValueKind == JsonValueKind.False)
            {
                StatusText.Text = ReadString(result.Value, "error");
                return;
            }

            AppServices.State.ApplyBackendState(result.Value);
            var added = ReadInt(result.Value, "added");
            var skipped = ReadInt(result.Value, "skipped");
            StatusText.Text = skipped > 0
                ? $"Added {added} drop(s) from {label}; skipped {skipped}."
                : $"Added {added} drop(s) from {label}.";
        }
        finally
        {
            foreach (var document in documents)
            {
                document.Dispose();
            }
        }
    }

    private static string ReadString(JsonElement element, string property)
    {
        return element.TryGetProperty(property, out var value) && value.ValueKind == JsonValueKind.String
            ? value.GetString() ?? ""
            : "";
    }

    private static int ReadInt(JsonElement element, string property)
    {
        return element.TryGetProperty(property, out var value) && value.ValueKind == JsonValueKind.Number && value.TryGetInt32(out var result) ? result : 0;
    }

    private static bool ReadBool(JsonElement element, string property, bool defaultValue)
    {
        if (!element.TryGetProperty(property, out var value))
        {
            return defaultValue;
        }

        return value.ValueKind == JsonValueKind.True;
    }

    private void MoveMissingActiveCampaignsToExpired(IReadOnlySet<string> currentIds)
    {
        foreach (var campaign in _campaigns.Concat(_upcomingCampaigns).Where(c => !string.IsNullOrWhiteSpace(c.Id) && !currentIds.Contains(c.Id)).ToArray())
        {
            _campaigns.Remove(campaign);
            _upcomingCampaigns.Remove(campaign);
            campaign.IsUpcoming = false;
            campaign.IsExpired = true;
            campaign.Status = "expired";
            _expiredCampaigns.Add(campaign);
        }
        RefreshSeries();
    }

    /// <summary>Upcoming rewards grouped per game (soonest first), so a whole game can be added at once.</summary>
    private void RebuildUpcomingGroups()
    {
        _upcomingGroups.Clear();
        foreach (var group in _upcomingCampaigns
                     .GroupBy(c => string.IsNullOrWhiteSpace(c.Game) ? c.Name : c.Game, StringComparer.OrdinalIgnoreCase)
                     .OrderBy(g => g.Min(c => c.StartsAtSort), StringComparer.Ordinal))
        {
            var campaigns = group.OrderBy(c => c.StartsAtSort, StringComparer.Ordinal).ToArray();
            var rows = campaigns.SelectMany(c => c.RewardRows).ToArray();
            var count = Math.Max(rows.Length, campaigns.Length);
            var names = string.Join(", ", campaigns.Select(c => c.Name).Where(n => !string.IsNullOrWhiteSpace(n)).Distinct());
            _upcomingGroups.Add(new UpcomingGroup
            {
                Game = group.Key,
                GameImage = campaigns.Select(c => c.GameImage).FirstOrDefault(i => !string.IsNullOrWhiteSpace(i)) ?? "",
                Summary = $"{count} reward{(count == 1 ? "" : "s")} · {names} · {campaigns[0].StartsText}",
                AddText = $"+ Add all {group.Key}",
                Rows = rows,
                Campaigns = campaigns,
            });
        }
    }

    private async void AddUpcomingGroup_Click(object sender, Microsoft.UI.Xaml.RoutedEventArgs e)
    {
        if (sender is not Button button || button.Tag is not UpcomingGroup group || group.Campaigns.Count == 0)
        {
            return;
        }
        await AddCampaignsAsync(group.Campaigns.ToArray(), $"all {group.Game} drops");
    }

    private void UpdateCampaignCounts()
    {
        RebuildUpcomingGroups();
        UpcomingHeaderText.Text = $"Upcoming drops ({_upcomingCampaigns.Sum(c => Math.Max(1, c.RewardRows.Count))})";
        UpcomingExpander.Visibility = _upcomingCampaigns.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
        ExpiredHeaderText.Text = $"Expired drops ({_expiredCampaigns.Count})";
        ExpiredExpander.Visibility = _expiredCampaigns.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
        StatusText.Text = $"{_campaigns.Count} active, {_upcomingCampaigns.Count} upcoming, {_expiredCampaigns.Count} expired campaign(s).";
    }

    private void InsertByStart(CampaignItem item)
    {
        var index = 0;
        while (index < _upcomingCampaigns.Count && string.CompareOrdinal(_upcomingCampaigns[index].StartsAtSort, item.StartsAtSort) <= 0)
        {
            index++;
        }
        _upcomingCampaigns.Insert(index, item);
    }

    private static bool HasNotStarted(string startsAt, bool hasStarted)
    {
        if (DateTimeOffset.TryParse(startsAt, out var start))
        {
            return start.ToUniversalTime() > DateTimeOffset.UtcNow;
        }
        return !hasStarted;
    }

    private static string StartsLabel(string startsAt)
    {
        return DateTimeOffset.TryParse(startsAt, out var start)
            ? $"Starts {start.ToLocalTime():ddd d MMM, HH:mm}"
            : "Starts soon";
    }

    private static bool HasEnded(string endsAt)
    {
        return DateTimeOffset.TryParse(endsAt, out var end) && end.ToUniversalTime() <= DateTimeOffset.UtcNow;
    }

    // ---- Twitch tab ------------------------------------------------------------------------

    private void PlatformBar_SelectionChanged(SelectorBar sender, SelectorBarSelectionChangedEventArgs args)
    {
        var twitch = (sender.SelectedItem?.Tag as string) == "twitch";
        KickPanel.Visibility = twitch ? Visibility.Collapsed : Visibility.Visible;
        TwitchPanel.Visibility = twitch ? Visibility.Visible : Visibility.Collapsed;
        foreach (var button in new UIElement[] { AddSelectedButton, AddSeriesButton, LoadDropsButton, LoadProgress })
        {
            button.Visibility = twitch ? Visibility.Collapsed : Visibility.Visible;
        }
        LoadProgress.Visibility = !twitch && LoadProgress.IsActive ? Visibility.Visible : Visibility.Collapsed;
        TwitchRefreshButton.Visibility = twitch ? Visibility.Visible : Visibility.Collapsed;
        if (twitch)
        {
            RenderTwitch();
            _ = AppServices.State.LoadTwitchDropsAsync();
        }
    }

    private void TwitchRefresh_Click(object sender, RoutedEventArgs e) => _ = AppServices.State.LoadTwitchDropsAsync(refresh: true);

    private void State_PageEvent(string type, System.Text.Json.JsonElement data)
    {
        if (type == "twitch_drops")
        {
            _dispatcherQueue.TryEnqueue(RenderTwitch);
        }
    }

    private static string Str(System.Text.Json.JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == System.Text.Json.JsonValueKind.String ? v.GetString() ?? "" : "";

    private static int Num(System.Text.Json.JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == System.Text.Json.JsonValueKind.Number && v.TryGetInt32(out var n) ? n : 0;

    private static bool Flag(System.Text.Json.JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == System.Text.Json.JsonValueKind.True;

    /// <summary>What a Twitch campaign is doing, as (text, kind): active, warn, claimed or "".</summary>
    private static (string Text, string Kind) TwitchStatus(System.Text.Json.JsonElement c, List<System.Text.Json.JsonElement> drops)
    {
        if (Flag(c, "upcoming")) return ("Starts " + (DateTimeOffset.TryParse(Str(c, "starts_at"), out var at) ? at.ToLocalTime().ToString("d MMM") : "soon"), "");
        if (drops.Count == 0) return ("Twitch shares no details yet", "");
        if (drops.All(d => Flag(d, "claimed"))) return ("Done", "claimed");
        if (!Flag(c, "connected")) return ("Link your account", "warn");
        if (Str(c, "watching") is { Length: > 0 } who) return ($"Watching {who}", "active");
        if (!drops.Any(d => !Flag(d, "claimed") && Num(d, "subs") == 0 && Num(d, "required") > 0)) return ("Needs a sub", "");
        if (drops.Any(d => Num(d, "current") > 0 && !Flag(d, "claimed"))) return ("In progress", "active");
        return ("Waiting for a channel", "");
    }

    private void RenderTwitch()
    {
        var signedIn = AppServices.State.AllAccounts.Any(a => a.IsTwitch);
        TwitchNote.Text = !signedIn
            ? "Add a Twitch account on the Accounts page to see its drops."
            : "Drops are farmed by themselves: on channels you follow that stream the game, and on any channel for games on your auto-add list (Settings, Queue). Finished drops are claimed for you.";
        var cards = new List<(int Rank, string Ends, UIElement Card)>();
        if (AppServices.State.TwitchDrops is { } accounts)
        {
            var several = accounts.GetArrayLength() > 1;
            foreach (var account in accounts.EnumerateArray())
            {
                if (!account.TryGetProperty("campaigns", out var campaigns) || campaigns.ValueKind != System.Text.Json.JsonValueKind.Array)
                {
                    continue;
                }
                foreach (var c in campaigns.EnumerateArray())
                {
                    var drops = c.TryGetProperty("drops", out var ds) && ds.ValueKind == System.Text.Json.JsonValueKind.Array
                        ? ds.EnumerateArray().ToList() : [];
                    var (status, kind) = TwitchStatus(c, drops);
                    var rank = kind switch { "active" => 0, "warn" => 1, "claimed" => 3, _ => 2 };
                    cards.Add((rank, Str(c, "ends_at"), TwitchCard(c, drops, status, kind, several ? Str(account, "login") : "")));
                }
            }
        }
        var ordered = cards.OrderBy(x => x.Rank).ThenBy(x => x.Ends, StringComparer.Ordinal).Select(x => x.Card).ToList();
        if (ordered.Count == 0 && signedIn)
        {
            TwitchNote.Text += " No Twitch drop campaigns right now, or they're still loading.";
        }
        TwitchCampaigns.ItemsSource = ordered;
    }

    private UIElement TwitchCard(System.Text.Json.JsonElement c, List<System.Text.Json.JsonElement> drops, string status, string kind, string account)
    {
        var twitch = DropEntry.BrushFor("twitch");
        var muted = (Brush)Application.Current.Resources["TextFillColorSecondaryBrush"];
        var body = new StackPanel { Spacing = 4 };
        body.Children.Add(new TextBlock { Text = Str(c, "name"), FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, TextWrapping = TextWrapping.WrapWholeWords });
        var ends = DateTimeOffset.TryParse(Str(c, "ends_at"), out var end) ? "ends " + end.ToLocalTime().ToString("d MMM") : "";
        body.Children.Add(new TextBlock
        {
            Text = string.Join(" · ", new[] { Str(c, "game"), ends, account }.Where(x => x.Length > 0)),
            FontSize = 12, Foreground = muted, TextTrimming = TextTrimming.CharacterEllipsis,
        });
        var allowed = c.TryGetProperty("allowed", out var al) && al.ValueKind == System.Text.Json.JsonValueKind.Array
            ? al.EnumerateArray().Select(a => Str(a, "name")).ToList() : null;
        body.Children.Add(new TextBlock
        {
            Text = "Channels: " + (allowed is null ? "any channel with drops" : string.Join(", ", allowed.Take(6)) + (allowed.Count > 6 ? $" +{allowed.Count - 6}" : "")),
            FontSize = 12, Foreground = muted, TextWrapping = TextWrapping.WrapWholeWords,
        });
        foreach (var d in drops)
        {
            var required = Num(d, "required");
            var current = Num(d, "current");
            var claimed = Flag(d, "claimed");
            var subs = Num(d, "subs");
            var line = new StackPanel { Margin = new Thickness(0, 6, 0, 0), Spacing = 2 };
            line.Children.Add(new TextBlock
            {
                Text = $"{Str(d, "name")}   " + (claimed ? "Claimed" : subs > 0 ? $"needs {subs} sub(s)" : $"{current} / {required} min"),
                FontSize = 13, TextTrimming = TextTrimming.CharacterEllipsis,
            });
            if (subs == 0)
            {
                line.Children.Add(new ProgressBar { Maximum = 100, Value = required > 0 ? Math.Min(100, current * 100.0 / required) : 0, Foreground = twitch });
            }
            body.Children.Add(line);
        }
        var footer = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, Margin = new Thickness(0, 10, 0, 0) };
        footer.Children.Add(new Border
        {
            Padding = new Thickness(8, 2, 8, 2), CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1),
            BorderBrush = kind is "active" ? twitch : muted, VerticalAlignment = VerticalAlignment.Center,
            Child = new TextBlock { Text = status, FontSize = 12, Foreground = kind is "active" ? twitch : muted },
        });
        if (!Flag(c, "connected") && Str(c, "link_url") is { Length: > 0 } link && Uri.TryCreate(link, UriKind.Absolute, out var uri))
        {
            footer.Children.Add(new HyperlinkButton { Content = "Link account", NavigateUri = uri });
        }
        body.Children.Add(footer);

        var grid = new Grid { ColumnSpacing = 12 };
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(60) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        var art = TwitchImages.BoxArt(Str(c, "game_image"));
        if (art.Length > 0 && Uri.TryCreate(art, UriKind.Absolute, out var artUri))
        {
            grid.Children.Add(new Image
            {
                Source = new Microsoft.UI.Xaml.Media.Imaging.BitmapImage(artUri), Width = 60, Height = 80,
                Stretch = Stretch.UniformToFill, VerticalAlignment = VerticalAlignment.Top,
            });
        }
        Grid.SetColumn(body, 1);
        grid.Children.Add(body);
        return new Border
        {
            Padding = new Thickness(14, 12, 14, 12), CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(1),
            Background = (Brush)Application.Current.Resources["CardBackgroundFillColorDefaultBrush"],
            BorderBrush = (Brush)Application.Current.Resources["CardStrokeColorDefaultBrush"],
            Child = grid,
        };
    }
}
