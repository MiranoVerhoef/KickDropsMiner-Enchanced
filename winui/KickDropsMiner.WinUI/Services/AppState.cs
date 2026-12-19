using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Text.Json;
using KickDropsMiner_WinUI.Models;
using Microsoft.UI.Dispatching;

namespace KickDropsMiner_WinUI.Services;

public sealed class AppState : INotifyPropertyChanged
{
    public ObservableCollection<DropItem> Drops { get; } = [];
    public ObservableCollection<AccountItem> Accounts { get; } = [];

    /// <summary>Kick and Twitch accounts together, for the Accounts page.</summary>
    public ObservableCollection<AccountItem> AllAccounts { get; } = [];
    private readonly List<AccountItem> _twitchAccounts = [];
    /// <summary>The signed-in Twitch accounts' logins (for Add link's account picker).</summary>
    public IReadOnlyList<string> TwitchLogins => _twitchAccounts.Select(a => a.Login).Where(l => l.Length > 0).ToList();
    public ObservableCollection<LogEntry> Logs { get; } = [];

    /// <summary>Rows being watched right now (drops and reward case streams), for the "Now watching" cards.</summary>
    public ObservableCollection<DropItem> ActiveStreams { get; } = [];
    private bool _hasActiveStreams;
    private bool _showWaiting;
    public bool HasActiveStreams { get => _hasActiveStreams; private set => SetField(ref _hasActiveStreams, value); }

    /// <summary>The queue runs but nothing is being watched (checking cases, waiting for a live creator).</summary>
    public bool ShowWaiting { get => _showWaiting; private set => SetField(ref _showWaiting, value); }

    // ---- Twitch on the Main menu and Browse drops ----
    public ObservableCollection<TwitchDropRow> TwitchDropRows { get; } = [];
    public ObservableCollection<EarningCard> EarningCards { get; } = [];
    private bool _hasEarning;
    public bool HasEarning { get => _hasEarning; private set => SetField(ref _hasEarning, value); }
    private bool _hasTwitchDropRows;
    public bool HasTwitchDropRows { get => _hasTwitchDropRows; private set => SetField(ref _hasTwitchDropRows, value); }
    private string _twitchWaitingText = "";
    public string TwitchWaitingText { get => _twitchWaitingText; private set => SetField(ref _twitchWaitingText, value); }
    private bool _hasTwitchWaiting;
    public bool HasTwitchWaiting { get => _hasTwitchWaiting; private set => SetField(ref _hasTwitchWaiting, value); }
    // The Main menu as on the Docker page: Kick and Twitch status, "Now watching" for both, two queue columns.
    public ObservableCollection<object> WatchCards { get; } = [];
    private bool _hasWatchCards;
    public bool HasWatchCards { get => _hasWatchCards; private set => SetField(ref _hasWatchCards, value); }
    public ObservableCollection<TwitchQueueRow> TwitchQueueRows { get; } = [];
    private bool _hasTwitch;
    /// <summary>A Twitch account is signed in: the Twitch column and status show.</summary>
    public bool HasTwitch { get => _hasTwitch; private set => SetField(ref _hasTwitch, value); }
    private bool _twitchQueueEmpty;
    public bool TwitchQueueEmpty { get => _twitchQueueEmpty; private set => SetField(ref _twitchQueueEmpty, value); }
    private bool _kickQueueEmpty = true;
    public bool KickQueueEmpty { get => _kickQueueEmpty; private set => SetField(ref _kickQueueEmpty, value); }
    private string _kickStatusText = "Ready";
    public string KickStatusText { get => _kickStatusText; private set => SetField(ref _kickStatusText, value); }
    private string _twitchStatusText = "";
    public string TwitchStatusText { get => _twitchStatusText; private set => SetField(ref _twitchStatusText, value); }
    private bool _hasTwitchStatus;
    public bool HasTwitchStatus { get => _hasTwitchStatus; private set => SetField(ref _hasTwitchStatus, value); }
    public bool ShowAllTwitch { get; set; }
    public bool TwitchDropsPaused { get; private set; }
    public string TwitchDropsMode { get; private set; } = "auto";
    public List<string> TwitchAddedDrops { get; private set; } = [];
    public List<string> TwitchDropOrder { get; private set; } = [];
    private List<JsonElement> _twitchManual = [];
    private readonly HashSet<string> _twitchSearching = [];
    public bool NotifyKick { get; private set; } = true;
    public bool NotifyTwitch { get; private set; } = true;
    public int NotifyBatchSeconds { get; private set; } = 60;

    /// <summary>The backend's twitch_drops answer: accounts with their campaigns (for Browse drops).</summary>
    public JsonElement? TwitchDrops { get; private set; }
    private readonly Dictionary<string, (string State, List<string> Watching, int Online)> _twitchLive = [];
    private DateTimeOffset _twitchDropsLoaded = DateTimeOffset.MinValue;
    private bool _twitchDropsLoading;
    private const int MaxLogEntries = 2000;

    /// <summary>Reward cases still being filled, for every account.</summary>
    public ObservableCollection<RewardCaseProgress> RewardCases { get; } = [];
    private bool _hasRewardCases;
    public bool HasRewardCases { get => _hasRewardCases; private set => SetField(ref _hasRewardCases, value); }

    /// <summary>Opened reward cases, newest first.</summary>
    public ObservableCollection<RewardEntry> RewardHistory { get; } = [];
    private string _casesOpened = "0";
    private string _newItems = "0";
    private string _duplicates = "0";
    private string _bestRarity = "-";
    private bool _hasRewards;
    public string CasesOpened { get => _casesOpened; private set => SetField(ref _casesOpened, value); }
    public string NewItems { get => _newItems; private set => SetField(ref _newItems, value); }
    public string Duplicates { get => _duplicates; private set => SetField(ref _duplicates, value); }
    public string BestRarity { get => _bestRarity; private set => SetField(ref _bestRarity, value); }
    public bool HasRewards { get => _hasRewards; private set { if (SetField(ref _hasRewards, value)) PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(NoRewards))); } }
    public bool NoRewards => !HasRewards;

    public async Task LoadRewardHistoryAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("reward_history");
        if (result.HasValue && result.Value.TryGetProperty("history", out var history))
        {
            ApplyRewardHistory(history);
        }
    }

    private void ApplyRewardHistory(JsonElement history)
    {
        if (history.ValueKind != JsonValueKind.Array)
        {
            return;
        }
        RewardHistory.Clear();
        foreach (var entry in history.EnumerateArray())
        {
            DateTimeOffset.TryParse(ReadString(entry, "claimed_at"), System.Globalization.CultureInfo.InvariantCulture,
                System.Globalization.DateTimeStyles.AssumeUniversal, out var claimedAt);
            RewardHistory.Add(new RewardEntry
            {
                Item = ReadString(entry, "item"),
                Case = ReadString(entry, "case"),
                Rarity = ReadString(entry, "rarity").ToLowerInvariant(),
                Type = ReadString(entry, "type"),
                Image = ReadString(entry, "image"),
                Duplicate = ReadBool(entry, "duplicate"),
                WatchMinutes = ReadInt(entry, "watch_minutes"),
                Account = ReadString(entry, "account"),
                ClaimedAt = claimedAt,
            });
        }
        var duplicates = RewardHistory.Where(r => r.Duplicate).ToList();
        var minutes = duplicates.Sum(r => r.WatchMinutes);
        CasesOpened = RewardHistory.Count.ToString(System.Globalization.CultureInfo.CurrentCulture);
        NewItems = (RewardHistory.Count - duplicates.Count).ToString(System.Globalization.CultureInfo.CurrentCulture);
        Duplicates = minutes > 0 ? $"{duplicates.Count} · +{minutes} min" : duplicates.Count.ToString(System.Globalization.CultureInfo.CurrentCulture);
        var best = RewardHistory.Where(r => !r.Duplicate).OrderByDescending(r => RewardEntry.RarityRank(r.Rarity)).FirstOrDefault();
        BestRarity = best is null ? "-" : best.RarityText;
        HasRewards = RewardHistory.Count > 0;
    }

    /// <summary>Claimed drops, newest first (Rewards, Drops tab).</summary>
    public ObservableCollection<DropEntry> DropHistory { get; } = [];
    private string _dropsClaimed = "0";
    private string _dropsThisWeek = "0";
    private string _dropGames = "0";
    private string _dropAccounts = "0";
    public string DropsClaimed { get => _dropsClaimed; private set => SetField(ref _dropsClaimed, value); }
    public string DropsThisWeek { get => _dropsThisWeek; private set => SetField(ref _dropsThisWeek, value); }
    public string DropGames { get => _dropGames; private set => SetField(ref _dropGames, value); }
    public string DropAccounts { get => _dropAccounts; private set => SetField(ref _dropAccounts, value); }

    public async Task LoadDropHistoryAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("drop_history");
        if (result.HasValue && result.Value.TryGetProperty("history", out var history))
        {
            ApplyDropHistory(history);
        }
    }

    private void ApplyDropHistory(JsonElement history)
    {
        if (history.ValueKind != JsonValueKind.Array)
        {
            return;
        }
        DropHistory.Clear();
        foreach (var entry in history.EnumerateArray())
        {
            DateTimeOffset? Date(string property) => DateTimeOffset.TryParse(ReadString(entry, property), System.Globalization.CultureInfo.InvariantCulture,
                System.Globalization.DateTimeStyles.AssumeUniversal, out var parsed) ? parsed : null;
            var claimedAt = Date("claimed_at");
            DropHistory.Add(new DropEntry
            {
                Reward = ReadString(entry, "reward"),
                Campaign = ReadString(entry, "campaign"),
                Game = ReadString(entry, "game"),
                Account = ReadString(entry, "account"),
                Platform = string.IsNullOrEmpty(ReadString(entry, "platform")) ? "kick" : ReadString(entry, "platform"),
                Image = ReadString(entry, "image"),
                GameImage = ReadString(entry, "game_image"),
                ClaimedAt = claimedAt,
                CampaignStart = Date("campaign_starts_at"),
                CampaignEnd = Date("campaign_ends_at"),
            });
        }
        // newest first: by claim date, or the campaign's dates when Kick didn't keep it
        var sorted = DropHistory.OrderByDescending(d => d.ClaimedAt ?? d.CampaignStart ?? d.CampaignEnd ?? DateTimeOffset.MinValue).ToList();
        DropHistory.Clear();
        foreach (var d in sorted)
        {
            DropHistory.Add(d);
        }
        var culture = System.Globalization.CultureInfo.CurrentCulture;
        var weekAgo = DateTimeOffset.Now.AddDays(-7);
        DropsClaimed = DropHistory.Count.ToString(culture);
        DropsThisWeek = DropHistory.Count(d => d.ClaimedAt is { } at && at >= weekAgo).ToString(culture);
        DropGames = DropHistory.Select(d => d.Game).Where(g => g.Length > 0).Distinct().Count().ToString(culture);
        DropAccounts = DropHistory.Select(d => d.Account).Where(a => a.Length > 0).Distinct().Count().ToString(culture);
    }

    private bool _queueRunning;
    private bool _mute = true;
    private bool _lightMode = true;
    private bool _hidePlayer;
    private bool _miniPlayer;
    private bool _force160p;
    private string _streamQuality = "160";
    private bool _autoStart;
    private bool _darkMode = true;
    private string _themeMode = "dark";
    private string _statusText = "Ready";
    private string _language = "en";
    private string _chromedriverPath = "";
    private string _extensionPath = "";
    private bool _parallelAccounts = true;
    private bool _notifications = true;
    private bool _closeToTray = true;
    private bool _autoClaimRewards = true;
    private bool _farmRewardCases = true;
    private string _farmChannel = "";
    private string _profileAccount = "";
    private bool _discordSet;
    private bool _pushoverSet;
    private AccountItem? _profile;

    public bool QueueRunning
    {
        get => _queueRunning;
        private set => SetField(ref _queueRunning, value);
    }

    public string StatusText
    {
        get => _statusText;
        private set => SetField(ref _statusText, value);
    }

    public bool Mute { get => _mute; private set => SetField(ref _mute, value); }
    public bool LightMode { get => _lightMode; private set => SetField(ref _lightMode, value); }
    public bool HidePlayer { get => _hidePlayer; private set => SetField(ref _hidePlayer, value); }
    public bool MiniPlayer { get => _miniPlayer; private set => SetField(ref _miniPlayer, value); }
    public bool Force160p { get => _force160p; private set => SetField(ref _force160p, value); }
    public string StreamQuality { get => _streamQuality; private set => SetField(ref _streamQuality, value); }
    public bool AutoStart { get => _autoStart; private set => SetField(ref _autoStart, value); }
    public bool DarkMode { get => _darkMode; private set => SetField(ref _darkMode, value); }
    public string ThemeMode { get => _themeMode; private set => SetField(ref _themeMode, value); }
    public string Language { get => _language; private set => SetField(ref _language, value); }
    public string ChromedriverPath { get => _chromedriverPath; private set => SetField(ref _chromedriverPath, value); }
    public string ExtensionPath { get => _extensionPath; private set => SetField(ref _extensionPath, value); }
    public bool ParallelAccounts { get => _parallelAccounts; private set => SetField(ref _parallelAccounts, value); }
    public bool Notifications { get => _notifications; private set => SetField(ref _notifications, value); }
    public bool CloseToTray { get => _closeToTray; private set => SetField(ref _closeToTray, value); }
    public bool AutoClaimRewards { get => _autoClaimRewards; private set => SetField(ref _autoClaimRewards, value); }
    public bool FarmRewardCases { get => _farmRewardCases; private set => SetField(ref _farmRewardCases, value); }
    public string FarmChannel { get => _farmChannel; private set => SetField(ref _farmChannel, value); }
    /// <summary>Account whose level and streak the menu shows (setting); empty = the first with a profile.</summary>
    public string ProfileAccount { get => _profileAccount; private set => SetField(ref _profileAccount, value); }
    public bool DiscordSet { get => _discordSet; private set => SetField(ref _discordSet, value); }
    public bool PushoverSet { get => _pushoverSet; private set => SetField(ref _pushoverSet, value); }

    /// <summary>First three characters of each saved key ("uQi***"); the keys themselves never reach the app.</summary>
    public string DiscordHint { get; private set; } = "";
    public string PushoverUserHint { get; private set; } = "";
    public string PushoverTokenHint { get; private set; } = "";

    /// <summary>Notification events in display order (key, label), and per event which channels get it.</summary>
    public IReadOnlyList<KeyValuePair<string, string>> NotifyEventNames { get; private set; } = [];
    public IReadOnlyDictionary<string, IReadOnlyDictionary<string, bool>> NotifyRoutes { get; private set; } =
        new Dictionary<string, IReadOnlyDictionary<string, bool>>();

    /// <summary>Games whose new drops are queued automatically, and for which account (empty = first).</summary>
    public IReadOnlyList<string> AutoAddGames { get; private set; } = [];
    public string AutoAddAccount { get; private set; } = "";

    public bool NotifyWanted(string eventKey, string channel) =>
        !NotifyRoutes.TryGetValue(eventKey, out var channels) || !channels.TryGetValue(channel, out var on) || on;

    private void ReadNotifySettings(JsonElement settings)
    {
        if (settings.TryGetProperty("notify_event_names", out var names) && names.ValueKind == JsonValueKind.Object)
        {
            NotifyEventNames = names.EnumerateObject()
                .Select(p => new KeyValuePair<string, string>(p.Name, p.Value.ValueKind == JsonValueKind.String ? p.Value.GetString() ?? p.Name : p.Name))
                .ToList();
        }
        var routes = new Dictionary<string, IReadOnlyDictionary<string, bool>>();
        if (settings.TryGetProperty("notify_events", out var table) && table.ValueKind == JsonValueKind.Object)
        {
            foreach (var row in table.EnumerateObject().Where(r => r.Value.ValueKind == JsonValueKind.Object))
            {
                routes[row.Name] = row.Value.EnumerateObject()
                    .Where(c => c.Value.ValueKind is JsonValueKind.True or JsonValueKind.False)
                    .ToDictionary(c => c.Name, c => c.Value.GetBoolean());
            }
        }
        NotifyRoutes = routes;
    }

    /// <summary>Accounts that have a level or streak from Kick, for the menu's picker.</summary>
    public ObservableCollection<AccountItem> ProfileAccounts { get; } = new();

    public AccountItem? Profile { get => _profile; private set => SetField(ref _profile, value); }
    public Microsoft.UI.Xaml.Visibility ProfileVisibility =>
        Profile is null ? Microsoft.UI.Xaml.Visibility.Collapsed : Microsoft.UI.Xaml.Visibility.Visible;
    public Microsoft.UI.Xaml.Visibility ProfilePickerVisibility =>
        ProfileAccounts.Count > 1 ? Microsoft.UI.Xaml.Visibility.Visible : Microsoft.UI.Xaml.Visibility.Collapsed;
    public Microsoft.UI.Xaml.Visibility ProfileNameVisibility =>
        ProfileAccounts.Count > 1 ? Microsoft.UI.Xaml.Visibility.Collapsed : Microsoft.UI.Xaml.Visibility.Visible;

    private void SyncProfile()
    {
        var withProfile = Accounts.Where(a => a.Streak is not null || a.Level is not null).ToList();
        if (!withProfile.SequenceEqual(ProfileAccounts))
        {
            ProfileAccounts.Clear();
            foreach (var account in withProfile)
            {
                ProfileAccounts.Add(account);
            }
        }
        Profile = withProfile.FirstOrDefault(a => a.Id == ProfileAccount) ?? withProfile.FirstOrDefault();
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(ProfileVisibility)));
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(ProfilePickerVisibility)));
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(ProfileNameVisibility)));
    }
    private readonly DispatcherQueue? _dispatcherQueue;

    public event PropertyChangedEventHandler? PropertyChanged;

    public AppState()
    {
        _dispatcherQueue = DispatcherQueue.GetForCurrentThread();
        LoadConfig();
    }

    public async Task RefreshFromBridgeAsync()
    {
        var result = await AppServices.Bridge.SendCommandAsync("state");
        if (result.HasValue)
        {
            ApplyBackendState(result.Value);
        }
    }

    /// <summary>Backend events a page handles itself: points, subscriptions, twitch_import.</summary>
    public event Action<string, JsonElement>? PageEvent;

    public void ApplyBridgeEvent(JsonElement eventElement)
    {
        void Apply()
        {
            if (eventElement.TryGetProperty("type", out var type))
            {
                var typeValue = type.GetString();
                if (typeValue == "log" && eventElement.TryGetProperty("log", out var log))
                {
                    AddLog(ReadString(log, "drop"), ReadString(log, "creator"), ReadString(log, "message"), ReadString(log, "platform"));
                }
                else if (typeValue == "reward_history" && eventElement.TryGetProperty("history", out var history))
                {
                    ApplyRewardHistory(history);
                }
                else if (typeValue == "drop_history" && eventElement.TryGetProperty("history", out var drops))
                {
                    ApplyDropHistory(drops);
                }
                else if (typeValue == "twitch_drops")
                {
                    _ = LoadTwitchDropsAsync();
                }
                else if (typeValue is "points" or "subscriptions" or "twitch_import" or "twitch_login")
                {
                    PageEvent?.Invoke(typeValue, eventElement.Clone());
                }
                else if (typeValue == "notify")
                {
                    Notifier.Show(ReadString(eventElement, "title"), ReadString(eventElement, "message"));
                }
                else if ((typeValue == "state" || typeValue == "progress") && eventElement.TryGetProperty("state", out var state))
                {
                    ApplyBackendState(state);
                }
            }
        }

        if (_dispatcherQueue is not null && !_dispatcherQueue.HasThreadAccess)
        {
            _dispatcherQueue.TryEnqueue(Apply);
        }
        else
        {
            Apply();
        }
    }

    public void ApplyBackendState(JsonElement root)
    {
        if (root.TryGetProperty("queue_running", out var queueRunning) && queueRunning.ValueKind is JsonValueKind.True or JsonValueKind.False)
        {
            QueueRunning = queueRunning.GetBoolean();
            ShowWaiting = QueueRunning && !HasActiveStreams;
        }

        if (root.TryGetProperty("status", out var status) && status.ValueKind == JsonValueKind.String)
        {
            StatusText = status.GetString() ?? "Ready";
        }

        if (root.TryGetProperty("settings", out var settings) && settings.ValueKind == JsonValueKind.Object)
        {
            Mute = ReadBool(settings, "mute");
            LightMode = ReadBool(settings, "light_mode", true);
            HidePlayer = ReadBool(settings, "hide_player");
            MiniPlayer = ReadBool(settings, "mini_player");
            Force160p = ReadBool(settings, "force_160p");
            var streamQuality = ReadString(settings, "stream_quality");
            StreamQuality = string.IsNullOrWhiteSpace(streamQuality) ? "160" : streamQuality;
            AutoStart = ReadBool(settings, "auto_start");
            DarkMode = ReadBool(settings, "dark_mode");
            var themeMode = ReadString(settings, "theme_mode");
            ThemeMode = string.IsNullOrWhiteSpace(themeMode) ? (DarkMode ? "dark" : "light") : themeMode;
            Language = ReadString(settings, "language");
            ChromedriverPath = ReadString(settings, "chromedriver_path");
            ExtensionPath = ReadString(settings, "extension_path");
            ParallelAccounts = ReadBool(settings, "parallel_accounts", true);
            Notifications = ReadBool(settings, "notifications", true);
            CloseToTray = ReadBool(settings, "close_to_tray", true);
            AutoClaimRewards = ReadBool(settings, "auto_claim_rewards", true);
            FarmRewardCases = ReadBool(settings, "farm_reward_cases", true);
            FarmChannel = ReadString(settings, "farm_channel");
            ProfileAccount = ReadString(settings, "profile_account");
            DiscordSet = ReadBool(settings, "discord_set", false);
            PushoverSet = ReadBool(settings, "pushover_set", false);
            DiscordHint = ReadString(settings, "discord_hint") ?? "";
            PushoverUserHint = ReadString(settings, "pushover_user_hint") ?? "";
            PushoverTokenHint = ReadString(settings, "pushover_token_hint") ?? "";
            ReadNotifySettings(settings);
            AutoAddGames = settings.TryGetProperty("auto_add_games", out var games) && games.ValueKind == JsonValueKind.Array
                ? games.EnumerateArray().Where(g => g.ValueKind == JsonValueKind.String).Select(g => g.GetString() ?? "").Where(g => g.Length > 0).ToList()
                : [];
            AutoAddAccount = ReadString(settings, "auto_add_account");
            TwitchDropsPaused = ReadBool(settings, "twitch_drops_paused", false);
            var mode = ReadString(settings, "twitch_drops_mode");
            TwitchDropsMode = string.IsNullOrEmpty(mode) ? "auto" : mode;
            TwitchAddedDrops = ReadStrings(settings, "twitch_added_drops");
            TwitchDropOrder = ReadStrings(settings, "twitch_drop_order");
            _twitchManual = settings.TryGetProperty("twitch_manual", out var manual) && manual.ValueKind == JsonValueKind.Array
                ? manual.EnumerateArray().Where(e => e.ValueKind == JsonValueKind.Object).Select(e => e.Clone()).ToList()
                : [];
            NotifyKick = ReadBool(settings, "notify_kick", true);
            NotifyTwitch = ReadBool(settings, "notify_twitch", true);
            NotifyBatchSeconds = ReadNullableInt(settings, "notify_batch_seconds") ?? 60;
        }

        if (root.TryGetProperty("accounts", out var accounts) && accounts.ValueKind == JsonValueKind.Array)
        {
            SyncAccounts(accounts);
        }
        if (root.TryGetProperty("twitch_accounts", out var twitchAccounts) && twitchAccounts.ValueKind == JsonValueKind.Array)
        {
            SyncTwitchAccounts(twitchAccounts);
            RebuildTwitchHome();
            if (DateTimeOffset.Now - _twitchDropsLoaded > TimeSpan.FromSeconds(60))
            {
                _ = LoadTwitchDropsAsync();
            }
        }
        SyncAllAccounts();
        SyncProfile();

        if (root.TryGetProperty("items", out var items) && items.ValueKind == JsonValueKind.Array)
        {
            SyncDrops(items);
        }

        if (root.TryGetProperty("reward_cases", out var rewardCases) && rewardCases.ValueKind == JsonValueKind.Array)
        {
            RewardCaseProgress.Sync(RewardCases, rewardCases);
            HasRewardCases = RewardCases.Count > 0;
        }
        RebuildTwitchHome();
    }

    private static List<string> ReadStrings(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Array
            ? v.EnumerateArray().Where(x => x.ValueKind == JsonValueKind.String).Select(x => x.GetString() ?? "").Where(x => x.Length > 0).ToList()
            : [];

    /// <summary>Start/Stop queue: Twitch shows it at once, like Kick; the backend's answer follows.</summary>
    public void TwitchQueueNow(bool running)
    {
        if (!HasTwitch)
        {
            return;
        }
        TwitchDropsPaused = !running;
        _twitchSearching.Clear();
        _twitchStopped = !running;
        if (running && TwitchDrops is { } accounts)
        {
            foreach (var account in accounts.EnumerateArray())
            {
                if (account.TryGetProperty("campaigns", out var c) && c.ValueKind == JsonValueKind.Array && c.GetArrayLength() > 0)
                {
                    _twitchSearching.Add(ReadString(account, "login"));
                }
            }
        }
        RebuildTwitchHome();
    }
    private bool _twitchStopped;

    // Progress arrives every second. Updating rows in place (instead of Clear + Add)
    // keeps the selection, scroll position and open dialogs intact.
    private void SyncDrops(JsonElement items)
    {
        var incoming = new List<JsonElement>();
        foreach (var item in items.EnumerateArray())
        {
            incoming.Add(item);
        }

        var wanted = new HashSet<string>(incoming.Select(item => ReadString(item, "id")));
        for (var i = Drops.Count - 1; i >= 0; i--)
        {
            if (string.IsNullOrEmpty(Drops[i].Id) || !wanted.Contains(Drops[i].Id))
            {
                Drops.RemoveAt(i);
            }
        }

        var order = 0;
        for (var position = 0; position < incoming.Count; position++)
        {
            var data = incoming[position];
            var id = ReadString(data, "id");
            var existingIndex = -1;
            for (var i = position; i < Drops.Count; i++)
            {
                if (Drops[i].Id == id)
                {
                    existingIndex = i;
                    break;
                }
            }

            DropItem drop;
            if (existingIndex < 0)
            {
                drop = new DropItem { Id = id };
                Drops.Insert(position, drop);
            }
            else
            {
                if (existingIndex != position)
                {
                    Drops.Move(existingIndex, position);
                }
                drop = Drops[position];
            }

            drop.Index = ReadInt(data, "index");
            drop.Drop = ReadString(data, "drop");
            drop.Creator = ReadString(data, "creator");
            drop.Url = ReadString(data, "url");
            drop.Title = ReadString(data, "title");
            drop.Subtitle = ReadString(data, "subtitle");
            var lines = new List<RewardLine>();
            if (data.TryGetProperty("rewards", out var rewardLines) && rewardLines.ValueKind == JsonValueKind.Array)
            {
                foreach (var line in rewardLines.EnumerateArray())
                {
                    if (line.ValueKind != JsonValueKind.Object)
                    {
                        continue;
                    }
                    var done = ReadBool(line, "done");
                    var watched = ReadInt(line, "watched_seconds");
                    var target = ReadInt(line, "target_seconds");
                    var text = done ? "Done" : $"{watched / 60}m / {target / 60}m";
                    var percent = done ? 100 : target > 0 ? Math.Min(100, watched * 100.0 / target) : 0;
                    lines.Add(new RewardLine(ReadString(line, "name"), text, done, ReadString(line, "image"), percent));
                }
            }
            drop.SetRewardLines(lines);
            drop.Game = ReadString(data, "game");
            drop.GameImage = ReadString(data, "game_image");
            drop.WontFinish = ReadBool(data, "wont_finish");
            drop.FinishNote = ReadString(data, "finish_note");
            drop.StartsNote = ReadString(data, "starts_note");
            drop.KickCountedMinutes = ReadString(data, "status") == "Watching" ? ReadNullableInt(data, "kick_counted_minutes") : null;
            drop.AccountId = ReadString(data, "account_id");
            drop.Account = ReadString(data, "account");
            drop.TargetSeconds = ReadInt(data, "target_seconds");
            drop.WatchedSeconds = ReadInt(data, "watched_seconds");
            drop.Status = ReadString(data, "status");
            drop.IsManualLink = ReadBool(data, "is_manual_link");
            drop.IsLive = ReadBool(data, "live");
            drop.IsRewardCase = ReadBool(data, "is_reward_case");
            drop.Order = drop.IsRewardCase || id.StartsWith("farm:", StringComparison.Ordinal) ? 0 : ++order;
            var hadCases = drop.Cases.Count;
            RewardCaseProgress.Sync(drop.Cases, data.TryGetProperty("cases", out var cases) ? cases : default);
            if (hadCases != drop.Cases.Count)
            {
                drop.CasesChanged();
            }
        }

        SyncActiveStreams();
    }

    private void SyncActiveStreams()
    {
        var active = Drops.Where(drop => drop.Status == "Watching").ToList();
        for (var i = ActiveStreams.Count - 1; i >= 0; i--)
        {
            if (!active.Contains(ActiveStreams[i]))
            {
                ActiveStreams.RemoveAt(i);
            }
        }

        for (var position = 0; position < active.Count; position++)
        {
            var current = ActiveStreams.IndexOf(active[position]);
            if (current < 0)
            {
                ActiveStreams.Insert(position, active[position]);
            }
            else if (current != position)
            {
                ActiveStreams.Move(current, position);
            }
        }

        HasActiveStreams = ActiveStreams.Count > 0;
        ShowWaiting = QueueRunning && !HasActiveStreams;
        KickQueueEmpty = Drops.Count == 0;
        RebuildWatchCards();
    }

    private void SyncTwitchAccounts(JsonElement accounts)
    {
        var incoming = accounts.EnumerateArray().ToList();
        _twitchAccounts.RemoveAll(a => incoming.All(d => ReadString(d, "id") != a.Id));
        _twitchLive.Clear();
        foreach (var data in incoming)
        {
            var id = ReadString(data, "id");
            var item = _twitchAccounts.FirstOrDefault(a => a.Id == id);
            if (item is null)
            {
                item = new AccountItem { Id = id, Platform = "twitch", Login = ReadString(data, "login") };
                _twitchAccounts.Add(item);
            }
            item.Name = ReadString(data, "name");
            item.TwitchState = ReadString(data, "state");
            var watching = data.TryGetProperty("watching", out var w) && w.ValueKind == JsonValueKind.Array
                ? w.EnumerateArray().Select(x => x.GetString() ?? "").Where(x => x.Length > 0).ToList()
                : [];
            var online = ReadNullableInt(data, "online") ?? 0;
            var channels = ReadNullableInt(data, "channels") ?? 0;
            _twitchLive[item.Login] = (item.TwitchState, watching, online);
            item.TwitchDetail = item.TwitchState == "running"
                ? $"{online} of {channels} channels live" + (watching.Count > 0 ? $" · watching {string.Join(", ", watching)}" : "")
                : ReadString(data, "error");
        }
    }

    public async Task LoadTwitchDropsAsync(bool refresh = false)
    {
        if (_twitchDropsLoading)
        {
            return;
        }
        _twitchDropsLoading = true;
        try
        {
            var result = refresh
                ? await AppServices.Bridge.SendCommandAsync("twitch_drops", new Dictionary<string, object> { ["refresh"] = true })
                : await AppServices.Bridge.SendCommandAsync("twitch_drops");
            if (result is { } data && data.TryGetProperty("accounts", out var accounts) && accounts.ValueKind == JsonValueKind.Array)
            {
                _twitchDropsLoaded = DateTimeOffset.Now;
                void Apply()
                {
                    TwitchDrops = accounts.Clone();
                    _twitchSearching.Clear();
                    _twitchStopped = false;
                    RebuildTwitchHome();
                    PageEvent?.Invoke("twitch_drops", data.Clone());
                }
                if (_dispatcherQueue is not null && !_dispatcherQueue.HasThreadAccess)
                {
                    _dispatcherQueue.TryEnqueue(Apply);
                }
                else
                {
                    Apply();
                }
            }
        }
        finally
        {
            _twitchDropsLoading = false;
        }
    }

    private static bool OpenDrop(JsonElement d) =>
        !ReadBool(d, "claimed") && (ReadNullableInt(d, "subs") ?? 0) == 0 && (ReadNullableInt(d, "required") ?? 0) > 0;

    private static bool ReadBool(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.True;

    /// <summary>The Main menu's Twitch parts, as on the Docker page: the status line, the "Now watching" cards,
    /// the "Earning points now" strip and the Twitch queue column (Add link channels, campaigns in order,
    /// campaigns that need a linked account). Rows only change where something changed.</summary>
    private void RebuildTwitchHome()
    {
        HasTwitch = _twitchAccounts.Count > 0;
        var paused = TwitchDropsPaused;
        var targets = new Dictionary<string, string>();
        var searching = new HashSet<string>(_twitchSearching);
        var ranked = new List<(JsonElement C, string Login, int Priority)>();
        var linking = new List<(JsonElement C, string Login)>();
        var cards = new List<TwitchWatchCard>();
        var logins = new HashSet<string>();
        string Watching(JsonElement c) => _twitchStopped ? "" : ReadString(c, "watching");
        (string Name, int Current, int Required) DropOf(JsonElement c)
        {
            var drops = c.TryGetProperty("drops", out var ds) && ds.ValueKind == JsonValueKind.Array ? ds.EnumerateArray().ToList() : [];
            var open = drops.Where(OpenDrop).ToList();
            var d = open.FirstOrDefault(x => (ReadNullableInt(x, "current") ?? 0) < (ReadNullableInt(x, "required") ?? 0));
            if (d.ValueKind == JsonValueKind.Undefined)
            {
                d = open.Count > 0 ? open[0] : drops.Count > 0 ? drops[0] : default;
            }
            return d.ValueKind == JsonValueKind.Undefined
                ? (ReadString(c, "name"), 0, 0)
                : (ReadString(d, "name"), ReadNullableInt(d, "current") ?? 0, ReadNullableInt(d, "required") ?? 0);
        }
        bool HasOpen(JsonElement c) =>
            c.TryGetProperty("drops", out var ds) && ds.ValueKind == JsonValueKind.Array && ds.EnumerateArray().Any(OpenDrop);

        if (TwitchDrops is { } accounts)
        {
            foreach (var account in accounts.EnumerateArray())
            {
                var login = ReadString(account, "login");
                targets[login] = _twitchStopped ? "" : ReadString(account, "target");
                if (ReadBool(account, "searching"))
                {
                    searching.Add(login);
                }
                if (!account.TryGetProperty("campaigns", out var campaigns) || campaigns.ValueKind != JsonValueKind.Array)
                {
                    continue;
                }
                foreach (var c in campaigns.EnumerateArray())
                {
                    var priority = ReadNullableInt(c, "priority") ?? 0;
                    if (priority > 0)
                    {
                        ranked.Add((c, login, priority));
                        logins.Add(login);
                    }
                    else if (!ReadBool(c, "connected") && ReadBool(c, "cares") && HasOpen(c) && !ReadBool(c, "upcoming"))
                    {
                        linking.Add((c, login));
                    }
                }
            }
            var manyAccounts = accounts.EnumerateArray().Select(a => ReadString(a, "login")).Distinct().Count() > 1;
            foreach (var account in accounts.EnumerateArray())
            {
                if (!account.TryGetProperty("campaigns", out var campaigns) || campaigns.ValueKind != JsonValueKind.Array)
                {
                    continue;
                }
                foreach (var c in campaigns.EnumerateArray())
                {
                    var channel = Watching(c);
                    if (channel.Length == 0)
                    {
                        continue;
                    }
                    var (name, current, required) = DropOf(c);
                    cards.Add(new TwitchWatchCard
                    {
                        Channel = channel,
                        Subtitle = $"{name} | {ReadString(c, "game")}" + (manyAccounts ? $" | {ReadString(account, "login")}" : ""),
                        Current = current,
                        Required = required,
                        IsAuto = (ReadNullableInt(c, "priority") ?? 0) > 0 && !ReadBool(c, "added"),
                        AutoTip = "Farmed without adding it: it can run on a channel you follow" + (ReadBool(c, "anywhere") ? ", or the top stream" : "") + ". Add it to put it first.",
                    });
                }
            }
        }

        // Start queue pressed (or the app just started): "Starting…" until the drop channel is chosen
        var busy = TwitchDrops is { } all
            ? all.EnumerateArray().Where(a => a.TryGetProperty("campaigns", out var cs) && cs.ValueKind == JsonValueKind.Array
                && cs.EnumerateArray().Any(c => Watching(c).Length > 0)).Select(a => ReadString(a, "login")).ToHashSet()
            : [];
        var finding = paused ? [] : searching.Where(l => !busy.Contains(l)).ToList();
        foreach (var login in finding)
        {
            cards.Add(new TwitchWatchCard
            {
                Starting = true,
                Channel = login,
                Subtitle = "Finding the best channel for your drops" + (_twitchAccounts.Count > 1 ? $" · {login}" : ""),
            });
        }
        _twitchCards = cards;

        TwitchStatusText = cards.Any(c => !c.Starting)
            ? string.Join(" · ", cards.Where(c => !c.Starting).Select(c =>
                $"Watching {c.Channel}" + (c.Required > 0 ? $" · {DropItem.FormatClock(Math.Max(0, c.Required - c.Current) * 60)} left" : "")))
            : !HasTwitch ? ""
            : paused ? "Stopped (Start queue starts drops)"
            : finding.Count > 0 ? "Finding a drop channel…" : "No drop to watch";
        HasTwitchStatus = TwitchStatusText.Length > 0;

        // ---- the Twitch queue column ----
        ranked.Sort((a, b) => a.Priority.CompareTo(b.Priority));
        var ids = ranked.Select(r => ReadString(r.C, "id")).Distinct().ToList();
        var many = logins.Count > 1;
        bool Started(JsonElement c) => c.TryGetProperty("drops", out var ds) && ds.ValueKind == JsonValueKind.Array
            && ds.EnumerateArray().Any(d => (ReadNullableInt(d, "current") ?? 0) > 0 && !ReadBool(d, "claimed"));
        bool Important(JsonElement c) => Watching(c).Length > 0 || ReadBool(c, "cares") || ReadBool(c, "added") || Started(c);
        var foldable = ranked.Count(r => !Important(r.C));
        var shown = ranked.Where(r => ShowAllTwitch || Important(r.C)).ToList();
        var fallback = TwitchDropsMode == "auto";
        var rows = new List<TwitchQueueRow>();

        var live = _twitchLive.SelectMany(a => a.Value.Watching.Select(n => $"{a.Key}|{n.ToLowerInvariant()}")).ToHashSet();
        foreach (var e in _twitchManual)
        {
            var channel = ReadString(e, "channel");
            var account = ReadString(e, "account");
            var on = live.Contains($"{account}|{channel.ToLowerInvariant()}");
            var watched = ReadNullableInt(e, "watched") ?? 0;
            var target = (ReadNullableInt(e, "minutes") ?? 0) * 60;
            rows.Add(new TwitchQueueRow
            {
                Kind = "manual",
                Id = ReadString(e, "id"),
                Title = channel,
                Subtitle = $"twitch.tv/{channel}",
                Letter = channel.Length > 0 ? channel[..1].ToUpperInvariant() : "?",
                Current = watched / 60,
                Required = target / 60,
                ShowBar = target > 0,
                Meta = string.Join(" · ", new[] { target > 0 ? $"{DropItem.FormatClock(watched)} / {DropItem.FormatClock(target)}" : $"watched {DropItem.FormatClock(watched)}", many ? account : "" }.Where(x => x.Length > 0)),
                Status = on ? "Watching" : "Waiting for live",
                Active = on && !paused,
                CanRemove = true,
            });
        }
        foreach (var (c, login, _) in shown)
        {
            var (name, current, required) = DropOf(c);
            var watching = Watching(c);
            var anywhere = ReadBool(c, "anywhere");
            var connected = ReadBool(c, "connected");
            var game = ReadString(c, "game");
            var claiming = required > 0 && current >= required;
            rows.Add(new TwitchQueueRow
            {
                Kind = "campaign",
                Id = ReadString(c, "id"),
                Position = ids.IndexOf(ReadString(c, "id")),
                Count = ids.Count,
                Title = name,
                Subtitle = $"{game} · {ReadString(c, "name")}",
                GameImage = TwitchImages.BoxArt(ReadString(c, "game_image")),
                Letter = game.Length > 0 ? game[..1].ToUpperInvariant() : "?",
                Current = current,
                Required = required,
                ShowBar = true,
                Meta = string.Join(" · ", new[]
                {
                    watching,
                    required > 0 ? $"{DropItem.FormatClock(current * 60)} / {DropItem.FormatClock(required * 60)}" : "",
                    many ? login : "",
                    connected ? "" : "link your account to claim",
                }.Where(x => x.Length > 0)),
                Status = paused ? "Stopped" : claiming ? "Claiming…" : watching.Length > 0 ? "Watching" : finding.Contains(login) ? "Starting…"
                    : anywhere ? "No channel live" : fallback ? "In line" : "Waiting for a channel you follow",
                StatusTip = claiming ? "Fully watched. Twitch hands it out shortly and it gets claimed then." : watching.Length > 0 ? "" : anywhere ? "No live stream with drops for this game right now."
                    : fallback ? "Runs on a channel you follow when one streams the game, or on the top stream when nothing above it can run."
                    : "Waits until a channel you follow streams this game. Add it to let it use the top stream.",
                Active = watching.Length > 0 && !paused,
                CanRemove = ReadBool(c, "added"),
                IsAuto = (ReadNullableInt(c, "priority") ?? 0) > 0 && !ReadBool(c, "added"),
                AutoTip = "Farmed without adding it: it can run on a channel you follow" + (anywhere ? ", or the top stream" : "") + ". Add it to put it first.",
            });
        }
        if (foldable > 0)
        {
            var hidden = ranked.Count - shown.Count;
            rows.Add(new TwitchQueueRow
            {
                Kind = "note",
                Subtitle = ShowAllTwitch
                    ? "Showing every campaign that can run on a channel you follow."
                    : $"{hidden} more campaign{(hidden == 1 ? "" : "s")} can run on channels you follow.",
                NoteButton = ShowAllTwitch ? "Show fewer" : "Show them",
            });
        }
        foreach (var (c, login) in linking)
        {
            var game = ReadString(c, "game");
            rows.Add(new TwitchQueueRow
            {
                Kind = "link",
                Id = ReadString(c, "id"),
                Title = ReadString(c, "name"),
                Subtitle = game + (many ? $" · {login}" : ""),
                GameImage = TwitchImages.BoxArt(ReadString(c, "game_image")),
                Letter = game.Length > 0 ? game[..1].ToUpperInvariant() : "?",
                Meta = "Link your game account to Twitch, or this campaign won't count.",
                LinkUrl = ReadString(c, "link_url"),
                Status = "Not linked",
            });
        }
        SyncList(TwitchQueueRows, rows);
        TwitchQueueEmpty = HasTwitch && rows.Count == 0;

        // ---- earning points: the channels watched for points (the drop channel is on "Now watching") ----
        var earning = new List<EarningCard>();
        var running = _twitchLive.Where(a => a.Value.State == "running").ToList();
        foreach (var (login, state) in running)
        {
            foreach (var name in state.Watching)
            {
                if (targets.TryGetValue(login, out var target) && string.Equals(target, name, StringComparison.OrdinalIgnoreCase))
                {
                    continue;
                }
                earning.Add(new EarningCard { Name = name, Subtitle = "Earning points" + (running.Count > 1 ? $" · {login}" : "") });
            }
            var rest = state.Online - state.Watching.Count;
            if (rest > 0)
            {
                earning.Add(new EarningCard { Name = $"{rest} more live", Subtitle = "In chat; chests, raids and predictions on", IsChannel = false });
            }
        }
        SyncList(EarningCards, earning);
        HasEarning = EarningCards.Count > 0;
        RebuildWatchCards();
    }

    private List<TwitchWatchCard> _twitchCards = [];

    public void RebuildTwitch() => RebuildTwitchHome();

    /// <summary>"Now watching": Kick drops first, then Twitch; and the status line for both sites.</summary>
    private void RebuildWatchCards()
    {
        var wanted = new List<object>(ActiveStreams);
        wanted.AddRange(_twitchCards);
        SyncList(WatchCards, wanted);
        HasWatchCards = WatchCards.Count > 0;

        var kick = ActiveStreams.Where(d => d.Status == "Watching" && !d.IsRewardCase && d.Creator.Length > 0).ToList();
        KickStatusText = kick.Count > 0
            ? string.Join(" · ", kick.Select(d => $"Watching {d.Creator}" + (d.TargetSeconds > 0 ? $" · {DropItem.FormatClock(Math.Max(0, d.TargetSeconds - d.WatchedSeconds))} left" : "")))
            : string.IsNullOrEmpty(StatusText) ? "Ready" : StatusText;
    }

    /// <summary>Make a list show these items, touching only the places that differ (no flicker every second).</summary>
    private static void SyncList<T>(ObservableCollection<T> target, IReadOnlyList<T> wanted)
    {
        for (var i = 0; i < wanted.Count; i++)
        {
            if (i < target.Count && Equals(target[i], wanted[i]))
            {
                continue;
            }
            if (i < target.Count)
            {
                target[i] = wanted[i];
            }
            else
            {
                target.Add(wanted[i]);
            }
        }
        while (target.Count > wanted.Count)
        {
            target.RemoveAt(target.Count - 1);
        }
    }

    private void SyncAllAccounts()
    {
        var wanted = Accounts.Concat(_twitchAccounts).ToList();
        if (wanted.SequenceEqual(AllAccounts))
        {
            return;
        }
        AllAccounts.Clear();
        foreach (var account in wanted)
        {
            AllAccounts.Add(account);
        }
    }

    private void SyncAccounts(JsonElement accounts)
    {
        var incoming = accounts.EnumerateArray().ToList();
        var wanted = new HashSet<string>(incoming.Select(account => ReadString(account, "id")));
        for (var i = Accounts.Count - 1; i >= 0; i--)
        {
            if (!wanted.Contains(Accounts[i].Id))
            {
                Accounts.RemoveAt(i);
            }
        }

        for (var position = 0; position < incoming.Count; position++)
        {
            var data = incoming[position];
            var id = ReadString(data, "id");
            var existing = Accounts.FirstOrDefault(account => account.Id == id);
            if (existing is null)
            {
                existing = new AccountItem { Id = id };
                Accounts.Insert(Math.Min(position, Accounts.Count), existing);
            }
            else
            {
                var current = Accounts.IndexOf(existing);
                if (current != position && position < Accounts.Count)
                {
                    Accounts.Move(current, position);
                }
            }

            existing.Name = ReadString(data, "name");
            existing.KickUsername = ReadString(data, "kick_username");
            existing.CookiesValid = ReadBool(data, "cookies_valid");
            existing.LoginStatus = ReadString(data, "login_status") is { Length: > 0 } login ? login : "unknown";
            existing.Streak = ReadNullableInt(data, "streak");
            existing.Level = ReadNullableInt(data, "level");
            existing.LevelProgress = data.TryGetProperty("level_progress", out var progress) && progress.ValueKind == JsonValueKind.Number
                ? progress.GetDouble()
                : null;
            existing.LevelBadge = ReadString(data, "level_badge");
        }
    }

    public void LoadConfig()
    {
        Drops.Clear();
        ActiveStreams.Clear();
        Accounts.Clear();

        var configPath = AppPaths.ExistingConfigFile();
        if (configPath is null)
        {
            AddLog("Application", "", "No config.json found. Add a manual link to start.");
            return;
        }

        try
        {
            using var document = JsonDocument.Parse(File.ReadAllText(configPath));
            var root = document.RootElement;
            Mute = ReadBool(root, "mute");
            LightMode = ReadBool(root, "light_mode", true);
            HidePlayer = ReadBool(root, "hide_player");
            MiniPlayer = ReadBool(root, "mini_player");
            Force160p = ReadBool(root, "force_160p");
            var streamQuality = ReadString(root, "stream_quality");
            StreamQuality = string.IsNullOrWhiteSpace(streamQuality) ? (Force160p ? "160" : "160") : streamQuality;
            AutoStart = ReadBool(root, "auto_start");
            DarkMode = ReadBool(root, "dark_mode");
            var themeMode = ReadString(root, "theme_mode");
            ThemeMode = string.IsNullOrWhiteSpace(themeMode) ? (DarkMode ? "dark" : "light") : themeMode;
            Language = ReadString(root, "language");
            ChromedriverPath = ReadString(root, "chromedriver_path");
            ExtensionPath = ReadString(root, "extension_path");
            ParallelAccounts = ReadBool(root, "parallel_accounts", true);
            Notifications = ReadBool(root, "notifications", true);
            CloseToTray = ReadBool(root, "close_to_tray", true);
            AutoClaimRewards = ReadBool(root, "auto_claim_rewards", true);
            FarmRewardCases = ReadBool(root, "farm_reward_cases", true);
            FarmChannel = ReadString(root, "farm_channel");

            if (root.TryGetProperty("accounts", out var accounts) && accounts.ValueKind == JsonValueKind.Array)
            {
                foreach (var account in accounts.EnumerateArray())
                {
                    Accounts.Add(new AccountItem
                    {
                        Id = ReadString(account, "id"),
                        Name = ReadString(account, "name"),
                        CookiesValid = true
                    });
                }
            }

            if (root.TryGetProperty("items", out var items) && items.ValueKind == JsonValueKind.Array)
            {
                foreach (var item in items.EnumerateArray())
                {
                    var url = ReadString(item, "url");
                    var creator = CreatorFromUrl(url);
                    var drop = ReadString(item, "campaign_name");
                    if (string.IsNullOrWhiteSpace(drop))
                    {
                        drop = ReadString(item, "drop_name");
                    }
                    if (string.IsNullOrWhiteSpace(drop))
                    {
                        drop = "Manual link";
                    }

                    var minutes = ReadInt(item, "minutes");
                    var watchedSeconds = ReadInt(item, "watched_seconds");
                    if (watchedSeconds == 0)
                    {
                        watchedSeconds = ReadInt(item, "cumulative_time");
                    }

                    Drops.Add(new DropItem
                    {
                        Id = ReadString(item, "id"),
                        Index = Drops.Count,
                        Drop = drop,
                        Creator = creator,
                        Url = url,
                        AccountId = ReadString(item, "account_id"),
                        Account = AccountName(ReadString(item, "account_id")),
                        TargetSeconds = Math.Max(0, minutes * 60),
                        WatchedSeconds = Math.Max(0, watchedSeconds),
                        Status = ReadBool(item, "finished") ? "Finished" : "Queued",
                        IsManualLink = ReadBool(item, "is_manual_link")
                    });
                }
            }

            AddLog("Application", "", $"Loaded {Drops.Count} drop(s) from config.");
        }
        catch (Exception ex)
        {
            AddLog("Application", "", $"Could not read config.json: {ex.Message}");
        }
    }

    public void AddManualLink(string url, int targetMinutes, string accountName)
    {
        var item = new DropItem
        {
            Drop = "Manual link",
            Creator = CreatorFromUrl(url),
            Url = url,
            Account = accountName,
            AccountId = Accounts.FirstOrDefault(a => a.Name == accountName)?.Id ?? "",
            TargetSeconds = Math.Max(0, targetMinutes * 60),
            WatchedSeconds = 0,
            Status = "Queued",
            IsManualLink = true
        };
        Drops.Add(item);
        AddLog(item.Drop, item.Creator, $"Added manual link for {item.Creator}.");
    }

    public void Remove(DropItem? item)
    {
        if (item is null)
        {
            return;
        }

        Drops.Remove(item);
        AddLog(item.Drop, item.Creator, $"Removed {item.Creator}.");
    }

    public void StartQueue()
    {
        QueueRunning = true;
        StatusText = "Running";
        AddLog("Queue", "", "Queue started.");
    }

    public void StopQueue()
    {
        QueueRunning = false;
        StatusText = "Ready";
        AddLog("Queue", "", "Queue stopped.");
    }

    public void SkipCreator()
    {
        var current = Drops.FirstOrDefault(d => d.Status == "Watching") ?? Drops.FirstOrDefault();
        if (current is null)
        {
            return;
        }

        AddLog(current.Drop, current.Creator, $"Skipped creator: {current.Creator}.");
    }

    public void AddLog(string drop, string creator, string message, string platform = "")
    {
        void Add()
        {
            Logs.Add(new LogEntry
            {
                Drop = drop,
                Creator = creator,
                Message = message,
                Platform = platform ?? ""
            });
            while (Logs.Count > MaxLogEntries)
            {
                Logs.RemoveAt(0);
            }
        }

        if (_dispatcherQueue is not null && !_dispatcherQueue.HasThreadAccess)
        {
            _dispatcherQueue.TryEnqueue(Add);
        }
        else
        {
            Add();
        }
    }

    public string[] DropFilterValues()
    {
        return new[] { "All drops" }.Concat(Logs.Select(l => l.Drop).Where(v => !string.IsNullOrWhiteSpace(v)).Distinct().Order()).ToArray();
    }

    public string[] CreatorFilterValues()
    {
        return new[] { "All creators" }.Concat(Logs.Select(l => l.Creator).Where(v => !string.IsNullOrWhiteSpace(v)).Distinct().Order()).ToArray();
    }

    private string AccountName(string id)
    {
        if (string.IsNullOrWhiteSpace(id))
        {
            return Accounts.FirstOrDefault()?.Name ?? "No account";
        }

        return Accounts.FirstOrDefault(a => a.Id == id)?.Name ?? id;
    }

    private static string CreatorFromUrl(string url)
    {
        if (!Uri.TryCreate(url, UriKind.Absolute, out var uri))
        {
            return url;
        }

        return uri.AbsolutePath.Trim('/').Split('/', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? url;
    }

    private static string ReadString(JsonElement element, string property)
    {
        return element.TryGetProperty(property, out var value) && value.ValueKind == JsonValueKind.String
            ? value.GetString() ?? ""
            : "";
    }

    private static int? ReadNullableInt(JsonElement element, string property)
    {
        return element.TryGetProperty(property, out var value) && value.ValueKind == JsonValueKind.Number && value.TryGetInt32(out var result) ? result : null;
    }

    private static int ReadInt(JsonElement element, string property)
    {
        return element.TryGetProperty(property, out var value) && value.ValueKind == JsonValueKind.Number && value.TryGetInt32(out var result) ? result : 0;
    }

    private static bool ReadBool(JsonElement element, string property, bool fallback = false)
    {
        return element.TryGetProperty(property, out var value) && value.ValueKind is JsonValueKind.True or JsonValueKind.False
            ? value.GetBoolean()
            : fallback;
    }

    private bool SetField<T>(ref T field, T value, [CallerMemberName] string? propertyName = null)
    {
        if (EqualityComparer<T>.Default.Equals(field, value))
        {
            return false;
        }

        field = value;
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        return true;
    }
}
